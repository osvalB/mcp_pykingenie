"""Translate PyKinGenie classifications and submission outcomes to MCP records."""

import math
import warnings
from copy import copy
from typing import Any

import numpy as np
import pandas as pd
from mcp.server.mcpserver.exceptions import ToolError
from pykingenie.utils.observations import observed_mask

from ._fit_state import family_view, record_submission, refresh_kinetic_table, stage_settings, verdict
from ._kd_grids import check_dose_bounds
from ._uncertainty import posterror, record_calculation, uncertainty_message

KINDS = ("kinetics", "steady_state")


def json_value(value):
    """Preserve numerical precision, table labels and missing evidence in strict JSON."""
    if isinstance(value, pd.DataFrame):
        value = value.to_dict(orient="records")
    if isinstance(value, np.ndarray):
        value = value.tolist()
    if isinstance(value, np.generic):
        value = value.item()
    if isinstance(value, dict):
        return {str(k): json_value(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [json_value(v) for v in value]
    if value is pd.NA or (isinstance(value, float) and not math.isfinite(value)):
        return None
    return value


def select_datasets(analysis, datasets):
    """Validate all requested names before any work, retaining selection order."""
    if datasets is None:
        return list(analysis.fittings_names)
    unknown = set(datasets) - analysis.fittings.keys()
    if unknown:
        raise ToolError(f"Unknown datasets: {', '.join(sorted(unknown))}")
    return list(dict.fromkeys(datasets))


def _selected_view(analysis, names):
    """Share only the selected fitters, keeping batch-level updates local."""
    view = copy(analysis)
    view.fittings = {name: analysis.fittings[name] for name in names}
    view.fittings_names = names
    return view


def _prefit_check(analysis, name, model, fit_sigma, detail):
    """Evaluate both fit types together, as PyKinGenie does for each dataset."""
    if analysis.prefit_qc is False:
        return dict.fromkeys(KINDS, "disabled")
    view = _selected_view(analysis, [name])
    checks = view.classify_fittings(steady_state_model=model, fit_sigma=fit_sigma)
    data = checks.get(name, {})
    flags = data.get("flags", [])
    record = {}
    for kind in KINDS:
        record[kind] = next(
            (flag.removeprefix(kind + "_") for flag in flags if flag.startswith(kind + "_")), "not_evaluated"
        )
    for key in ("reasons", "excluded_curves"):
        if key in data:
            record[key] = data[key]
    if detail in ("curves", "full"):
        record.update({k: v for k, v in data.items() if k != "flags"})
    return json_value(record)


def prefit(analysis, names, model, fit_sigma, detail="summary", *, isolate_errors=False):
    """Abort preparation and submission on errors. Only read-only reports can be partial."""
    results = {}
    for name in names:
        try:
            record = _prefit_check(analysis, name, model, fit_sigma, detail)
        except Exception as exc:
            reason = f"Pre-fit QC could not be evaluated ({str(exc) or type(exc).__name__})."
            if not isolate_errors:
                raise ToolError(f"{name}: {reason}") from exc
            # Both fit types depend on the same native eligibility calculation.
            record = dict.fromkeys(KINDS, "not_evaluated")
            record["reasons"] = dict.fromkeys(KINDS, reason)
        results[name] = {"steady_state_model": model, "fit_sigma": fit_sigma, **record}
    return results


def _fit_settings(options):
    """Keep the MCP names for options used by the requested model and region."""
    model = options["fitting_model"]
    settings = {"fit_sigma": options["fit_sigma"]} if model == "two_to_one" else {}
    if "fitting_region" not in options:
        return settings  # Steady-state fit.
    region = options["fitting_region"]
    settings["fitting_region"] = region
    if region != "dissociation":
        settings["linked_smax"] = options["shared_smax"]
        if model == "one_to_one":
            settings["compute_k_obs"] = options["compute_k_obs"]
    if model == "one_to_one_if":
        settings["fit_signal_ratio"] = options["fit_signal_ratio"]
    if model == "two_to_one_heterogeneous_ligand":
        settings.update(Kd1_values=options["Kd1_values"], Kd2_values=options["Kd2_values"])
    return json_value(settings)


def _curve_exclusions(fit, region):
    """Yield one-based traces with no contribution to a completed fit."""
    if region == "steady_state":
        # Only the equilibrium exclusions are recorded in steady_state_excluded.
        # Even forced fits omit curves without a measured association response.
        excluded = set(fit.steady_state_excluded)
        for i, (time, signal) in enumerate(zip(fit.time_assoc_lst, fit.assoc_lst, strict=True)):
            if i + 1 in excluded:
                yield i + 1, "Association did not reach equilibrium"
            elif not observed_mask(time, signal).any():
                yield i + 1, "No finite association observations"
        return

    if region == "dissociation":
        # PyKinGenie leaves S0 missing at each skipped wash's original index.
        # Low signal or unscored nRMSE alone does not imply an exclusion.
        for i in np.flatnonzero(fit.fit_params_kinetics["S0"].isna()):
            time, signal = fit.time_disso_lst_subset[i], fit.disso_lst_subset[i]
            if observed_mask(time, signal, fit.trim_time).any():
                yield i + 1, "All retained dissociation responses are zero"
            elif observed_mask(time, signal).any():
                yield i + 1, "No finite dissociation observations remain after trimming"
            else:
                yield i + 1, "No finite dissociation observations in the fit window"
        return

    for i, (time, signal) in enumerate(zip(fit.time_assoc_lst, fit.assoc_lst, strict=True)):
        if observed_mask(time, signal, fit.trim_time).any():
            continue
        if region == "association":
            if observed_mask(time, signal).any():
                yield i + 1, "No finite association observations remain after trimming"
            else:
                yield i + 1, "No finite association observations in the fit window"
        elif not observed_mask(fit.time_disso_lst[i], fit.disso_lst[i], fit.trim_time).any():
            yield i + 1, "No finite observations in either phase of the fit window"


def _dataset_warnings(names, caught):
    """Match PyKinGenie's name prefix once, even when a name contains ': '."""
    reasons = {name: [] for name in names}
    prefixes = sorted(((f"{name}: ", name) for name in reasons), key=lambda pair: len(pair[0]), reverse=True)
    for warning in caught:
        message = str(warning.message)
        for prefix, name in prefixes:
            if message.startswith(prefix):
                reasons[name].append(message.removeprefix(prefix))
                break
    return reasons


def submit(analysis, kind, force, datasets=None, **options) -> tuple[list[dict], str | None]:
    """Return the selected fit reports and any warning from the shared table refresh."""
    if not analysis.fittings_names:
        raise ToolError("No fitting datasets are available. Run initiate_fitting_datasets before fitting.")
    if datasets is None:
        return _submit_batch(analysis, kind, force, options), None
    names = select_datasets(analysis, datasets)
    if not names:
        raise ToolError("No datasets selected. Specify at least one dataset or omit datasets to fit all.")
    view = _selected_view(analysis, names)
    reports = _submit_batch(view, kind, force, options)
    # PyKinGenie resets its batch verdicts on each submission. A skipped or
    # failed fit must also clear the previous verdict for that name alone.
    for name in names:
        analysis.postfit_qc_results.pop(name, None)
    analysis.postfit_qc_results.update(view.postfit_qc_results)
    return reports, refresh_kinetic_table(analysis)


def _submit_batch(analysis, kind, force, options):
    """Record the actual batch outcome, independently of post-fit quality."""
    qc_config = {stage: stage_settings(analysis, stage) for stage in ("prefit", "postfit", "posterror")}
    settings = _fit_settings(options)
    steady = kind == "steady_state"
    model = options["fitting_model"] if steady else "one_to_one"
    preview = prefit(analysis, analysis.fittings_names, model, steady and options["fit_sigma"])
    if not steady and options["fitting_model"] == "two_to_one_heterogeneous_ligand":
        check_dose_bounds(
            analysis.fittings,
            preview,
            force,
            options["Kd1_values"],
            options["Kd2_values"],
            shared_smax=options["shared_smax"],
        )
    run = analysis.submit_steady_state_fitting if steady else analysis.submit_kinetics_fitting
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always", UserWarning)
        run(force=force, **options)
    record_submission(analysis, kind, qc_config)
    warnings_by_dataset = _dataset_warnings(analysis.fittings, caught)
    reports = []
    for name, fit in analysis.fittings.items():
        current = fit._mcp_submissions[kind]
        eligibility = preview[name]
        blocked = eligibility[kind] == "blocked" and not force
        reasons = warnings_by_dataset[name]
        if steady and fit.is_single_cycle:
            blocked = True
            reasons.append("Single-cycle data support kinetics only.")
        if blocked and not reasons:
            reasons.append(eligibility["reasons"][kind])
        status = "converged" if current.key else "blocked" if blocked else "failed"
        selected = len(fit.lig_conc_lst)
        region = "steady_state" if steady else options["fitting_region"]
        omissions = list(_curve_exclusions(fit, region)) if current.key else []
        current.native_postfit = json_value(analysis.postfit_qc_results.get(name))
        postfit = (
            _postfit_verdict(current.native_postfit, kind)
            if current.key and analysis.postfit_qc
            else verdict(analysis.postfit_qc, None)
        )
        current.report = json_value(
            {
                "model": options["fitting_model"],
                "settings": settings if steady else {**settings, "trim_time": fit.trim_time},
                "force": force,
                "fit_status": status,
                "reasons": reasons,
                "prefit": eligibility,
                "selected_curves": selected,
                "fitted_curves": selected - len(omissions) if current.key else None,
                "excluded_curves": [trace for trace, _ in omissions],
                "exclusion_details": [{"trace": trace, "reason": reason} for trace, reason in omissions],
                "postfit": postfit,
            }
        )
        reports.append({"Dataset": name, "kind": kind, **current.report})
    # Only steady-state fits compute intervals during submission.
    evidence = {}
    if steady:
        saved = family_view(analysis, kind, fitted_only=True)
        evidence = posterror(saved, kind)
        for name, fit in saved.fittings.items():
            if getattr(fit, "df_fit_ci95_details", None) is not None:
                record_calculation(
                    fit._mcp_submissions[kind],
                    "rss",
                    {"status": "recorded_during_fit"},
                    evidence[name],
                    qc_config["posterror"],
                )
    for row in reports:
        row["posterror"] = json_value(evidence.get(row["Dataset"], verdict(analysis.posterror_qc, None)))
    for warning in caught:
        warnings.warn(warning.message, stacklevel=2)
    return reports


def response(message, reports, structured, *, table_warning=None):
    """Show fit status and the separate PyKinGenie verdict for every dataset."""
    lines = [message]
    for row in reports:
        status = row["fit_status"] + (" (force=True)" if row["force"] else "")
        qc = row["postfit"]
        line = f"{row['Dataset']} — Fit {status}. Post-fit QC = {qc['flag']}"
        if qc["reasons"]:
            line += f" ({', '.join(qc['reasons'])})"
        line += ". " + uncertainty_message(row["posterror"])
        if row["force"] or row["fit_status"] != "converged":
            for reason in row["reasons"]:
                line += f" {reason}"
        if row["exclusion_details"]:
            line += f" Used {row['fitted_curves']} of {row['selected_curves']} curves."
            for entry in row["exclusion_details"]:
                line += f" Excluded trace {entry['trace']} ({entry['reason']})."
        lines.append(line)
    if table_warning:
        lines.append(f"Warning — {table_warning}")
    message = "\n".join(lines)
    if not structured:
        return message
    result = {"message": message, "datasets": json_value(reports)}
    if table_warning:
        result["warnings"] = [table_warning]
    return result


def _unavailable(label, reason):
    return {"flag": "not_evaluated", "reasons": [f"{label} could not be evaluated ({reason})."]}


def _postfit_verdict(result, kind):
    """Translate only PyKinGenie 1.1's two fallback warnings for a converged fit."""
    # The classifier omits fits without bounds. During submission PyKinGenie
    # converts that omission and classifier exceptions into single-reason
    # warnings. Use the recorded result without retrying a transient failure.
    model = "kinetic" if kind == "kinetics" else "steady-state"
    missing_bounds = f"post-fit QC could not be evaluated without {model} bounds"
    if not result or result == {"flag": "warn", "reasons": [missing_bounds]}:
        return _unavailable("Post-fit QC", f"missing {model} bounds")
    reasons = result.get("reasons", [])
    prefix = "post-fit QC could not be evaluated: "
    if result["flag"] == "warn" and len(reasons) == 1 and reasons[0].startswith(prefix):
        return _unavailable("Post-fit QC", reasons[0].removeprefix(prefix) or "no error message supplied")
    return result


def _postfit_check(name, label, check, **options):
    """Keep errors local to one dataset and one requested assessment."""
    try:
        return check(**options).get(name)
    except Exception as exc:  # noqa: BLE001 - a PyKinGenie diagnostic can fail independently
        return _unavailable(label, str(exc) or type(exc).__name__)


def _postfit(view, kind, detail):
    """Read each validated fit independently, without changing its submission verdict."""
    if not view.postfit_qc or not view.fittings:
        return {}
    kinetic = kind == "kinetics"
    checks = {}
    for name in view.fittings:
        single = _selected_view(view, [name])
        classify = single.classify_kinetics_fits if kinetic else single.classify_steady_state_fits
        result = _postfit_verdict(_postfit_check(name, "Post-fit QC", classify), kind)
        diagnostics = {}
        if detail in ("parameters", "full"):
            diagnostics["bounds"] = _postfit_check(name, "Parameter bounds", single.check_parameter_bounds, kind=kind)
        if detail in ("curves", "full"):
            rmse = single.check_kinetics_fit_rmse if kinetic else single.check_steady_state_fit_rmse
            diagnostics["nrmse"] = _postfit_check(name, "nRMSE", rmse)
            if kinetic:
                diagnostics["dissociation"] = _postfit_check(
                    name, "Dissociation fraction", single.check_dissociation_fraction
                )
        checks[name] = {**result, **{key: value for key, value in diagnostics.items() if value is not None}}
    return checks


def reports(
    analysis,
    *,
    stage="all",
    datasets=None,
    detail="summary",
    kind="all",
    steady_state_model="one_to_one",
    fit_sigma=False,
) -> list[dict[str, Any]]:
    """Reclassify selected fits without changing submission history."""
    if stage not in ("all", "prefit", "postfit", "posterror") or kind not in (*KINDS, "all"):
        raise ToolError("Unknown QC stage or fit kind.")
    if detail not in ("summary", "parameters", "curves", "full"):
        raise ToolError("Unknown QC detail level.")
    names = select_datasets(analysis, datasets)
    show_pre = stage in ("all", "prefit")
    show_post = stage in ("all", "postfit")
    show_error = stage in ("all", "posterror")
    if show_pre:
        preview = prefit(analysis, names, steady_state_model, fit_sigma, detail, isolate_errors=True)
    rows = []
    for family in KINDS if kind == "all" else [kind]:
        if show_post or show_error:
            view = family_view(analysis, family, fitted_only=True, names=names)
        if show_post:
            checks = _postfit(view, family, detail)
        if show_error:
            uncertainty = posterror(view, family, detail)
        for name in names:
            submission = getattr(analysis.fittings[name], "_mcp_submissions", {}).get(family)
            original = submission.report if submission else {}
            row = {"Dataset": name, "kind": family, "fit_status": original.get("fit_status", "not_submitted")}
            if show_pre:
                row["prefit"] = preview[name]
            if show_post:
                row["postfit"] = verdict(analysis.postfit_qc, checks.get(name))
                if original:
                    original = {**original, "native_postfit": submission.native_postfit}
                    row["submission"] = (
                        {**original, "qc_config": submission.qc_config}
                        if detail == "full"
                        else {key: value for key, value in original.items() if key not in ("prefit", "fit_status")}
                    )
            if show_error:
                row["posterror"] = uncertainty.get(name, verdict(analysis.posterror_qc, None))
            rows.append(row)
    return json_value(rows)
