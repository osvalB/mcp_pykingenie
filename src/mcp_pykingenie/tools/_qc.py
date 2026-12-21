"""Translate PyKinGenie classifications and submission outcomes to MCP records."""

import math
import warnings
from copy import copy
from typing import Any

import numpy as np
import pandas as pd
from mcp.server.mcpserver.exceptions import ToolError

from ._fit_state import family_view, record_submission
from ._uncertainty import posterror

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


def prefit(analysis, names, model, fit_sigma, detail="summary"):
    """Preview eligibility under current settings, independently of archived fits."""
    view = copy(analysis)
    view.fittings = {name: analysis.fittings[name] for name in names}
    view.fittings_names = names
    try:
        checks = view.classify_fittings(steady_state_model=model, fit_sigma=fit_sigma)
    except ValueError as exc:
        raise ToolError(str(exc)) from exc
    results = {}
    for name in names:
        data = checks.get(name, {})
        flags = data.get("flags", [])
        missing = "disabled" if analysis.prefit_qc is False else "not_evaluated"
        record = {"steady_state_model": model, "fit_sigma": fit_sigma}
        for kind in KINDS:
            record[kind] = next(
                (flag.removeprefix(kind + "_") for flag in flags if flag.startswith(kind + "_")), missing
            )
        for key in ("reasons", "excluded_curves"):
            if key in data:
                record[key] = data[key]
        if detail in ("curves", "full"):
            record.update({k: v for k, v in data.items() if k != "flags"})
        results[name] = record
    return json_value(results)


def verdict(config, result):
    """Never translate missing evidence into a pass."""
    if config is False:
        return {"flag": "disabled", "reasons": []}
    return result or {"flag": "not_evaluated", "reasons": []}


def submit(analysis, kind, force, **options):
    """Record the actual batch outcome, independently of post-fit quality."""
    steady = kind == "steady_state"
    model = options["fitting_model"] if steady else "one_to_one"
    preview = prefit(analysis, analysis.fittings_names, model, steady and options["fit_sigma"])
    run = analysis.submit_steady_state_fitting if steady else analysis.submit_kinetics_fitting
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always", UserWarning)
        run(force=force, **options)
    record_submission(analysis, kind)
    reports = []
    for name, fit in analysis.fittings.items():
        current = fit._mcp_submissions[kind]
        eligibility = preview[name]
        blocked = eligibility[kind] == "blocked" and not force
        reasons = [str(w.message).removeprefix(f"{name}: ") for w in caught if str(w.message).startswith(f"{name}: ")]
        if steady and fit.is_single_cycle:
            blocked = True
            reasons.append("Single-cycle data support kinetics only.")
        if blocked and not reasons:
            reasons.append(eligibility["reasons"][kind])
        status = "converged" if current.key else "blocked" if blocked else "failed"
        current.report = json_value(
            {
                "model": options["fitting_model"],
                "force": force,
                "fit_status": status,
                "reasons": reasons,
                "prefit": eligibility,
                "excluded_curves": list(fit.steady_state_excluded) if steady and current.key else [],
                "postfit": verdict(analysis.postfit_qc, analysis.postfit_qc_results.get(name)),
            }
        )
        reports.append({"Dataset": name, "kind": kind, **current.report})
    if steady:
        saved = family_view(analysis, kind, fitted_only=True)
        evidence = posterror(saved, kind)
        for row in reports:
            row["posterror"] = json_value(evidence.get(row["Dataset"], verdict(analysis.posterror_qc, None)))
    for warning in caught:
        warnings.warn(warning.message, stacklevel=2)
    return reports


def response(message, reports, structured):
    """Keep legacy success text and make incomplete batches and overrides visible."""
    if structured:
        return {"message": message, "datasets": reports}
    for row in reports:
        if row["force"] or row["fit_status"] != "converged":
            status = row["fit_status"] + (" (force=True)" if row["force"] else "")
            message += f"\n{row['Dataset']}: {status}. " + " ".join(row["reasons"])
    return message.rstrip()


def _postfit(view, kind, detail):
    if not view.postfit_qc or not view.fittings:
        return {}
    kinetic = kind == "kinetics"
    checks = view.classify_kinetics_fits() if kinetic else view.classify_steady_state_fits()
    diagnostics = {}
    if detail in ("parameters", "full"):
        diagnostics["bounds"] = view.check_parameter_bounds(kind=kind)
    if detail in ("curves", "full"):
        diagnostics["nrmse"] = view.check_kinetics_fit_rmse() if kinetic else view.check_steady_state_fit_rmse()
        if kinetic:
            diagnostics["dissociation"] = view.check_dissociation_fraction()
    for name, check in checks.items():
        for label, data in diagnostics.items():
            if name in data:
                check[label] = data[name]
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
        preview = prefit(analysis, names, steady_state_model, fit_sigma, detail)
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
                    row["submission"] = (
                        original
                        if detail == "full"
                        else {key: original[key] for key in ("model", "force", "reasons", "excluded_curves", "postfit")}
                    )
            if show_error:
                row["posterror"] = uncertainty.get(name, verdict(analysis.posterror_qc, None))
            rows.append(row)
    return json_value(rows)
