"""Calculate uncertainty explicitly and read saved PyKinGenie evidence separately."""

import warnings
from copy import copy, deepcopy
from math import isfinite

from mcp.server.mcpserver.exceptions import ToolError
from pykingenie.utils.quality_checks import _loo_applicable

from ._fit_state import family_view, stage_settings, verdict


def _evidence(fit, method):
    if method == "rss":
        return getattr(fit, "df_fit_ci95_details", None)
    return getattr(fit, "df_fit_loo_details", None)


def _format_regions(regions):
    """Use extra digits when rounding would hide a narrow gap."""
    pairs = [(float(lo), float(hi)) for lo, hi in regions]
    if any(not (isfinite(lo) and isfinite(hi) and lo <= hi) for lo, hi in pairs):
        raise ValueError("Invalid region boundaries")
    labels = {value: f"{value:.8g}" for pair in pairs for value in pair}
    if len(set(labels.values())) < len(labels):
        labels = {value: str(value) for value in labels}
    return " or ".join(f"[{labels[lo]}, {labels[hi]}]" for lo, hi in pairs)


def _rss_region_notes(table, reasons=()):
    """Explain the saved support separately from the classifier's verdict."""
    if table is None or ("95% CI regions" not in table and "Region error" not in table):
        return {}
    notes = []
    for row in table.to_dict(orient="records"):
        parameter = row.get("Parameter", "RSS profile")
        error = row.get("Region error")
        regions = row.get("95% CI regions")
        if isinstance(error, str) and error:
            if not any(error in reason for reason in reasons):
                notes.append(f"{parameter} — 95% RSS regions unresolved. {error}")
        elif isinstance(regions, (tuple, list)) and len(regions) > 1:
            try:
                ranges = _format_regions(regions)
            except (TypeError, ValueError, OverflowError):
                notes.append(f"{parameter} — 95% RSS regions unresolved. Check the saved boundaries.")
            else:
                notes.append(f"{parameter} — 95% RSS regions {ranges}. Values in the gaps are unsupported.")
    return {"rss_region_notes": notes} if notes else {}


def _contributing_methods(qc):
    checks = qc.get("checks", {})
    methods = []
    if any(key.startswith("loo_") for key in checks):
        methods.append("loo")
    if "rss_precision" in checks:
        methods.append("rss")
    return methods


def uncertainty_message(qc):
    """Explain the combined verdict separately from the latest calculation's status."""
    parts = [f"Uncertainty QC = {qc['flag']}."]
    methods = [method.upper() for method in qc.get("methods", [])]
    if methods:
        parts.append(f"The verdict uses {' and '.join(methods)}.")
    return " ".join([*parts, *qc["reasons"], *qc.get("rss_region_notes", [])])


def _compact(attempt):
    """Keep per-omission data in the latest full report only."""
    return {key: value for key, value in attempt.items() if key != "retry_omissions"}


def record_calculation(submission, method, outcome, quality, config):
    """Save the assessment once, separately from later reclassification of the same evidence."""
    if outcome["status"] != "not_applicable":
        outcome["snapshot_id"] = len(submission.uncertainty_snapshots) + 1
        if outcome.get("previous_evidence_retained"):
            previous = submission.calculations.get(method, {})
            outcome["retained_snapshot_id"] = previous.get("retained_snapshot_id", previous.get("snapshot_id"))
        # Only capture the verdict itself. Including calculations or history
        # here would recursively copy older reports on every retry.
        assessment = {key: quality[key] for key in ("flag", "reasons", "checks", "methods")}
        snapshot = {"method": method, **_compact(outcome), "qc_config": config, "posterror": assessment}
        submission.uncertainty_snapshots.append(deepcopy(snapshot))
    submission.calculations[method] = outcome
    quality["calculations"][method] = _compact(outcome)


def _classify_one(view, name, fit, detail):
    """Limit the analyzer's batch classifier to one already validated fit."""
    single = copy(view)
    single.fittings = {name: fit}
    single.fittings_names = [name]
    data = single.classify_posterror_qc().get(name, {})
    checks = data.get("checks", {})
    result = {
        "flag": data.get("flag", "not_evaluated"),
        "reasons": data.get("reasons", []),
        "checks": {key: check["flag"] for key, check in checks.items()},
    }
    if detail != "summary":
        result["diagnostics"] = {}
    if detail in ("parameters", "full"):
        result["parameters"] = data.get("parameters", [])
        for key, check in checks.items():
            result["diagnostics"][key] = {"parameters": check["parameters"], "reasons": check["reasons"]}
    if detail in ("curves", "full"):
        for key, check in checks.items():
            if "omissions" in check:
                result["diagnostics"].setdefault(key, {})["omissions"] = check["omissions"]
        if "loo_influence" in checks:
            result["most_influential"] = checks["loo_influence"]["parameters"]
    return result


def posterror(view, kind, detail="summary"):
    """Keep raw evidence and calculation status available even if classification fails."""
    results = {}
    for name, fit in view.fittings.items():
        submission = fit._mcp_submissions[kind]
        result = {**verdict(view.posterror_qc, None), "checks": {}}
        if detail == "full":
            result["calculations"] = submission.calculations
            result["snapshots"] = submission.uncertainty_snapshots
        else:
            result["calculations"] = {key: _compact(value) for key, value in submission.calculations.items()}
        try:
            if kind == "kinetics":
                result["loo_applicable"] = _loo_applicable(fit)
            if view.posterror_qc:
                result.update(_classify_one(view, name, fit, detail))
        except Exception as exc:  # noqa: BLE001 - a QC error belongs to this dataset alone
            if view.posterror_qc:
                result["reasons"] = [f"Uncertainty QC could not be evaluated ({str(exc) or type(exc).__name__})."]
                if detail != "summary":
                    result["diagnostics"] = {}
                if detail in ("parameters", "full"):
                    result["parameters"] = []
        if view.posterror_qc and detail in ("curves", "full"):
            for method, label in (("loo", "omissions"), ("rss", "endpoints")):
                table = _evidence(fit, method)
                if table is not None:
                    result[label] = table
        result["methods"] = _contributing_methods(result)
        result.update(_rss_region_notes(_evidence(fit, "rss"), result["reasons"]))
        results[name] = result
    return results


def _usable_loo(summary):
    """PyKinGenie populates a parameter only after two usable refits."""
    return summary is not None and summary.notna().any(axis=None)


def _calculate_loo(fit):
    """Replace the current LOO evidence only when the retry yields estimates."""
    # The native LOO method replaces the snapshot at this key even when
    # every omission fails. Keep the independent pre-retry snapshot itself.
    key = fit.save_fit_result()
    previous = fit.fit_results[key]
    retain = bool(_usable_loo(previous.get("df_fit_loo")))
    failure = {"status": "failed", "previous_evidence_retained": retain}
    # PyKinGenie writes results in place. Clear the two LOO tables and
    # model-specific outputs (e.g. k_off_loo_mean) only on the active fit.
    # A successful rerun can legitimately reproduce every previous value.
    for name in previous:
        if "loo" in name.split("_"):
            setattr(fit, name, None)
    try:
        fit.calc_leave_one_out_errors()
    except Exception as exc:  # noqa: BLE001 - the optimizer may abort before producing any rows
        failure["reason"] = str(exc) or type(exc).__name__
    else:
        summary = getattr(fit, "df_fit_loo", None)
        if _usable_loo(summary):
            return {"status": "completed"}
        failure["reason"] = "No parameter has two usable leave-one-out estimates."
        omissions = _evidence(fit, "loo")
        if omissions is not None and not omissions.empty:
            counts = omissions["Status"].value_counts().to_dict()
            failure["omission_counts"] = counts
            if counts.get("failed"):
                failure["reason"] = f"{counts['failed']} of {len(omissions)} refits failed. " + failure["reason"]
            if retain:
                failure["retry_omissions"] = omissions
        elif summary is None or summary.empty:
            failure["reason"] = "No leave-one-out estimates or omission records were returned."
            fit.df_fit_loo = fit.df_fit_loo_details = None
        if not retain:
            # With no usable prior summary the new omissions are the only
            # evidence for coverage and should stay available in the fitter.
            return failure

    # Restore all model-specific LOO outputs, including individual rates.
    # calculate() saves this state back into the configuration history.
    fit.fit_results[key] = previous
    fit.restore_fit_result(key)
    return failure


def _calculate_rss(view, fit):
    """Keep the previous profile if this attempt produces no endpoint records."""
    key = fit.save_fit_result()
    previous = fit.fit_results[key]
    # A profiler that returns without writing results must not appear to
    # have produced the previous attempt's endpoints.
    fit.df_fit_ci95_details = None
    fit.fit_params_kinetics_ci95 = None
    try:
        # Omitted overrides tell PyKinGenie to use the saved fit settings.
        view.calculate_asymmetric_error()
        table = _evidence(fit, "rss")
        if table is not None and not table.empty:
            if table[["Lower status", "Upper status"]].eq("resolved").all(axis=None):
                return {"status": "completed"}
            return {"status": "incomplete", "reason": "Inspect endpoint statuses in get_rss_results."}
        reason = "No RSS profile endpoints were returned."
    except Exception as exc:  # noqa: BLE001 - isolate optimizer failures to this dataset
        reason = str(exc) or type(exc).__name__

    # The attempt may have overwritten the archive entry at the same key.
    # Restore the independent snapshot before calculating QC and saving again.
    fit.fit_results[key] = previous
    fit.restore_fit_result(key)
    retained = _evidence(fit, "rss")
    return {
        "status": "failed",
        "reason": reason,
        "previous_evidence_retained": retained is not None and not retained.empty,
    }


def calculate(analysis, names, method):
    """Report every requested dataset, including those without a current kinetic fit."""
    if not names:
        if analysis.fittings_names:
            raise ToolError("No datasets selected. Specify at least one dataset or omit datasets to use all.")
        raise ToolError(
            "No fitting datasets are available. Run initiate_fitting_datasets followed by "
            "run_kinetics_fitting before calculating uncertainty."
        )
    rows = []
    config = stage_settings(analysis, "posterror")
    for name in names:
        row = {
            "Dataset": name,
            "kind": "kinetics",
            "method": method,
            "posterror": verdict(analysis.posterror_qc, None),
        }
        rows.append(row)
        try:
            view = family_view(analysis, "kinetics", fitted_only=True, activate=True, names=[name])
        except ToolError as exc:
            row.update(status="failed", reason=str(exc))
            continue
        fit = view.fittings.get(name)
        if fit is None:
            row.update(status="skipped", reason="No current kinetic fit.")
            continue
        if method == "loo":
            try:
                applicable = _loo_applicable(fit)
            except Exception as exc:  # noqa: BLE001 - do not start refits without eligibility
                reason = f"LOO eligibility could not be evaluated ({str(exc) or type(exc).__name__})."
                row.update(status="skipped", reason=reason)
                if analysis.posterror_qc:
                    row["posterror"]["reasons"] = [reason]
                continue
            if applicable:
                outcome = _calculate_loo(fit)
            else:
                outcome = {"status": "not_applicable", "reason": "LOO needs two fitted curves. Use calc_rss_errors."}
        else:
            outcome = _calculate_rss(view, fit)
        fit.save_fit_result()
        quality = posterror(view, "kinetics")[name]
        record_calculation(fit._mcp_submissions["kinetics"], method, outcome, quality, config)
        row.update(outcome)
        row["posterror"] = quality

    # Even a skipped or failed attempt can activate a saved kinetic fit.
    # Refresh once on the full analyzer, including datasets outside this batch.
    if hasattr(analysis, "fit_params_kinetics_all"):
        try:
            analysis.get_fitting_results()
        except ValueError as exc:
            # PyKinGenie preserves the old table when it detects a stale fit.
            warnings.warn(f"Could not refresh the combined kinetic table. Previous table retained. {exc}", stacklevel=2)
    return rows


def rss_records(analysis, names, kind):
    """Read per-parameter endpoints, including retry factors and disconnected regions."""
    if kind not in ("all", "steady_state", "kinetics"):
        raise ToolError(f"Unknown fit kind {kind!r}.")
    rows = []
    for family in ("kinetics", "steady_state") if kind == "all" else [kind]:
        view = family_view(analysis, family, fitted_only=True, names=names)
        for name, fit in view.fittings.items():
            table = _evidence(fit, "rss")
            submission = fit._mcp_submissions[family]
            attempt = submission.calculations.get("rss")
            if table is None and not attempt:
                continue
            rows.append(
                {
                    "Dataset": name,
                    "kind": family,
                    "calculation": attempt or {"status": "recorded_during_fit"},
                    "snapshots": submission.snapshots_for("rss"),
                    "intervals": table if table is not None else [],
                    **_rss_region_notes(table),
                }
            )
    return rows
