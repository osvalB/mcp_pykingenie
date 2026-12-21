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
        result = {
            "flag": data.get("flag", "not_evaluated" if view.posterror_qc else "disabled"),
            "reasons": data.get("reasons", []),
            "checks": {key: check["flag"] for key, check in individual.items()},
            "calculations": fit._mcp_submissions[kind].calculations,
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


def _calculate_one(view, fit, method):
    """Profile the original model or refit omissions for just this dataset."""
    if method == "loo" and not _loo_applicable(fit):
        return {"status": "not_applicable", "reason": "LOO needs two fitted curves. Use calc_rss_errors."}

    saved = fit.save_fit_result()
    try:
        if method == "rss":
            # Omitted overrides tell PyKinGenie to use the saved fit settings.
            view.calculate_asymmetric_error()
            table = _evidence(fit, method)
            if table is None or table.empty:
                return {"status": "failed", "reason": "No RSS profile endpoints were returned."}
            if not table[["Lower status", "Upper status"]].eq("resolved").all(axis=None):
                return {"status": "incomplete", "reason": "Inspect endpoint statuses in get_rss_results."}
        else:
            # Calling the fitter directly preserves exceptions which the batch
            # method replaces with a failed-fitter list.
            fit.calc_leave_one_out_errors()
            if fit.df_fit_loo is None or fit.df_fit_loo.isna().all(axis=None):
                return {"status": "failed", "reason": "No parameter has two usable leave-one-out estimates."}
    except Exception as exc:  # noqa: BLE001 - isolate optimizer failures to this dataset
        fit.restore_fit_result(saved)
        return {
            "status": "failed",
            "reason": str(exc),
            "previous_evidence_retained": _evidence(fit, method) is not None,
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
        outcome = _calculate_one(view, fit, method)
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
