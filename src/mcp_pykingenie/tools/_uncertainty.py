"""Calculate uncertainty explicitly and read saved PyKinGenie evidence separately."""

from mcp.server.mcpserver.exceptions import ToolError
from pykingenie.utils.quality_checks import _loo_applicable

from ._fit_state import family_view, verdict


def _evidence(fit, method):
    if method == "rss":
        return getattr(fit, "df_fit_ci95_details", None)
    return getattr(fit, "df_fit_loo_details", None)


def uncertainty_message(qc):
    """Explain the combined verdict separately from the latest calculation's status."""
    parts = [f"Uncertainty QC = {qc['flag']}."]
    checks = qc.get("checks", {})
    methods = []
    if any(key.startswith("loo_") for key in checks):
        methods.append("LOO")
    if "rss_precision" in checks:
        methods.append("RSS")
    if methods:
        parts.append(f"The verdict uses {' and '.join(methods)}.")
    return " ".join([*parts, *qc["reasons"]])


def posterror(view, kind, detail="summary"):
    """Use only recorded methods. Preserve upstream parameter roles and individual flags."""
    checks = view.classify_posterror_qc()
    results = {}
    for name, fit in view.fittings.items():
        data = checks.get(name, {})
        individual = data.get("checks", {})
        calculations = fit._mcp_submissions[kind].calculations
        if detail != "full" and "retry_omissions" in calculations.get("loo", {}):
            attempt = {k: v for k, v in calculations["loo"].items() if k != "retry_omissions"}
            calculations = {**calculations, "loo": attempt}
        result = {
            "flag": data.get("flag", "not_evaluated" if view.posterror_qc else "disabled"),
            "reasons": data.get("reasons", []),
            "checks": {key: check["flag"] for key, check in individual.items()},
            "calculations": calculations,
        }
        if kind == "kinetics":
            # The 1.1.0 helper used by all three LOO checks accounts for masked
            # injections, trimming and dissociation-only amplitudes.
            result["loo_applicable"] = _loo_applicable(fit)
        if view.posterror_qc and detail != "summary":
            result["diagnostics"] = {}
            if detail in ("parameters", "full"):
                result["parameters"] = data.get("parameters", [])
                for key, check in individual.items():
                    result["diagnostics"][key] = {"parameters": check["parameters"], "reasons": check["reasons"]}
            if detail in ("curves", "full"):
                for key, check in individual.items():
                    if "omissions" in check:
                        result["diagnostics"].setdefault(key, {})["omissions"] = check["omissions"]
                if "loo_influence" in individual:
                    result["most_influential"] = individual["loo_influence"]["parameters"]
                for method, label in (("loo", "omissions"), ("rss", "endpoints")):
                    table = _evidence(fit, method)
                    if table is not None:
                        result[label] = table
        results[name] = result
    return results


def _usable_loo(summary):
    """PyKinGenie populates a parameter only after two usable refits."""
    return summary is not None and summary.notna().any(axis=None)


def _calculate_loo(fit):
    """Replace the current LOO evidence only when the retry yields estimates."""
    if not _loo_applicable(fit):
        return {"status": "not_applicable", "reason": "LOO needs two fitted curves. Use calc_rss_errors."}

    # The native LOO method replaces the snapshot at this key even when
    # every omission fails. Keep the independent pre-retry snapshot itself.
    key = fit.save_fit_result()
    previous = fit.fit_results[key]
    retain = bool(_usable_loo(previous.get("df_fit_loo")))
    failure = {"status": "failed", "previous_evidence_retained": retain}
    try:
        fit.calc_leave_one_out_errors()
    except Exception as exc:  # noqa: BLE001 - the optimizer may abort before producing any rows
        failure["reason"] = str(exc)
    else:
        if _usable_loo(getattr(fit, "df_fit_loo", None)):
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
    """Profile the original model for just this dataset."""
    saved = fit.save_fit_result()
    try:
        # Omitted overrides tell PyKinGenie to use the saved fit settings.
        view.calculate_asymmetric_error()
        table = _evidence(fit, "rss")
        if table is None or table.empty:
            return {"status": "failed", "reason": "No RSS profile endpoints were returned."}
        if not table[["Lower status", "Upper status"]].eq("resolved").all(axis=None):
            return {"status": "incomplete", "reason": "Inspect endpoint statuses in get_rss_results."}
    except Exception as exc:  # noqa: BLE001 - isolate optimizer failures to this dataset
        fit.restore_fit_result(saved)
        return {
            "status": "failed",
            "reason": str(exc),
            "previous_evidence_retained": _evidence(fit, "rss") is not None,
        }
    return {"status": "completed"}


def calculate(analysis, names, method):
    """Report every requested dataset, including those without a current kinetic fit."""
    rows = []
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
        outcome = _calculate_loo(fit) if method == "loo" else _calculate_rss(view, fit)
        fit.save_fit_result()
        fit._mcp_submissions["kinetics"].calculations[method] = outcome
        row.update(outcome)
        row["posterror"] = posterror(view, "kinetics")[name]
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
            attempt = fit._mcp_submissions[family].calculations.get("rss")
            if table is None and not attempt:
                continue
            rows.append(
                {
                    "Dataset": name,
                    "kind": family,
                    "calculation": attempt or {"status": "recorded_during_fit"},
                    "intervals": table if table is not None else [],
                }
            )
    return rows
