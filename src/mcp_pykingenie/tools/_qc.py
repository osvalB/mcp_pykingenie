"""Translate PyKinGenie classifications and submission outcomes to MCP records."""

from typing import Any

from mcp.server.mcpserver.exceptions import ToolError

from . import _uncertainty
from ._results import json_value

KINDS = ("kinetics", "steady_state")


def select_datasets(analysis, datasets):
    """Validate all requested names before any work, retaining selection order."""
    if datasets is None:
        return list(analysis.fittings_names)
    unknown = set(datasets) - analysis.fittings.keys()
    if unknown:
        raise ToolError(f"Unknown datasets: {', '.join(sorted(unknown))}")
    return list(dict.fromkeys(datasets))


def eligibility(data, model, fit_sigma, detail="summary"):
    """Present PyKinGenie eligibility flags under the two MCP fit names."""
    result = {"steady_state_model": model, "fit_sigma": fit_sigma}
    flags = data.get("flags", [])
    for kind in KINDS:
        result[kind] = next(
            (flag.removeprefix(kind + "_") for flag in flags if flag.startswith(kind + "_")),
            data.get("flag", "disabled" if not data else "not_evaluated"),
        )
    for key, value in data.items():
        if key in ("flags", "flag"):
            continue
        if key == "reasons" and isinstance(value, list):
            result[key] = dict.fromkeys(KINDS, " ".join(value))
        elif key == "dose_order_inversion" and detail not in ("curves", "full"):
            result[key] = {"flag": value["flag"], "smax_id": value["smax_id"]}
        elif key in ("reasons", "excluded_curves") or detail in ("curves", "full"):
            result[key] = value
    return json_value(result)


def _submission(data, *, full=False):
    """Map the saved native report to MCP model and argument names."""
    row = dict(data)
    steady = row["kind"] == "steady_state"
    settings = dict(row["settings"])
    if "shared_smax" in settings:
        settings["linked_smax"] = settings.pop("shared_smax")
    settings.pop("fixed_t0", None)
    row["settings"] = settings
    row["prefit"] = eligibility(
        row["prefit"],
        row["model"] if steady else "one_to_one",
        steady and settings.get("fit_sigma", False),
        detail="full",
    )
    for key in ("fit_key", "kind"):
        row.pop(key)
    if not full:
        row.pop("qc_config")
    return row


def submit(analysis, kind, force, datasets=None, **options):
    """Submit the requested family once and keep batch warnings separate."""
    if not isinstance(force, bool):
        raise ToolError("force must be a boolean. Only True bypasses pre-fit QC.")
    if not analysis.fittings_names:
        raise ToolError("No fitting datasets are available. Run initiate_fitting_datasets before fitting.")
    if datasets == []:
        raise ToolError("No datasets selected. Specify at least one dataset or omit datasets to fit all.")
    run = analysis.submit_steady_state_fitting if kind == "steady_state" else analysis.submit_kinetics_fitting
    try:
        batch = run(force=force, return_report=True, datasets=datasets, **options)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ToolError(str(exc)) from exc
    rows = []
    for name, data in batch["datasets"].items():
        row = {"Dataset": name, "kind": kind, **_submission(data)}
        quality = data.get("posterror")
        if quality is None:
            quality = {"flag": "not_evaluated" if analysis.posterror_qc else "disabled", "reasons": []}
        row["posterror"] = _uncertainty.verdict(quality)
        if "posterror" in data:
            evidence = _uncertainty.records(analysis, "rss", kind, [name])[name]
            row["posterror"].update(_uncertainty.region_notes(evidence["intervals"], quality["reasons"]))
        rows.append(row)
    return rows, " ".join(batch["warnings"]) or None


def response(message, reports, structured, *, table_warning=None):
    """Show fit status and the separate PyKinGenie verdict for every dataset."""
    lines = [message]
    for row in reports:
        status = row["fit_status"] + (" (force=True)" if row["force"] else "")
        qc = row["postfit"]
        line = f"{row['Dataset']} — Fit {status}. Post-fit QC = {qc['flag']}"
        if qc["reasons"]:
            line += f" ({', '.join(qc['reasons'])})"
        line += ". " + _uncertainty.uncertainty_message(row["posterror"])
        if row["kind"] == "kinetics":
            for group in row["prefit"].get("dose_order_inversion", {}).get("groups", []):
                if group["flag"] == "warn" or (group["flag"] == "fail" and row["force"]):
                    line += f" Dose-order QC for Smax group {group['smax_id']} = {group['flag']}."
        if row["force"] or row["fit_status"] != "converged":
            for reason in row["reasons"]:
                if reason not in qc["reasons"] and reason not in row["warnings"]:
                    line += f" {reason}"
        if row["exclusion_details"]:
            line += f" Used {row['fitted_curves']} of {row['selected_curves']} curves."
            for entry in row["exclusion_details"]:
                line += f" Excluded trace {entry['trace']} ({entry['reason']})."
        lines.append(line)
        for warning in row["warnings"]:
            # PyKinGenie also summarizes these exclusions in a single text warning.
            if row["exclusion_details"] and warning == (
                "curves left out of the steady-state fit because equilibrium was not confirmed: "
                f"{', '.join(map(str, row['excluded_curves']))}."
            ):
                continue
            lines.append(f"Warning for {row['Dataset']} — {warning}")
    if table_warning:
        lines.append(f"Warning — {table_warning}")
    message = "\n".join(lines)
    if not structured:
        return message
    result = {"message": message, "datasets": json_value(reports)}
    if table_warning:
        result["warnings"] = [table_warning]
    return result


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
    if not select_datasets(analysis, datasets):
        return []
    rows = []
    for family in KINDS if kind == "all" else [kind]:
        reports = analysis.get_surface_qc(
            family,
            stage=stage,
            datasets=datasets,
            diagnostics=detail != "summary",
            steady_state_model=steady_state_model,
            fit_sigma=fit_sigma,
        )
        for name, data in reports.items():
            row = {"Dataset": name, "kind": family, "fit_status": data["fit_status"]}
            if "prefit" in data:
                row["prefit"] = eligibility(data["prefit"], steady_state_model, fit_sigma, detail)
            if "postfit" in data:
                verdict = data["postfit"]
                if detail == "parameters":
                    verdict.pop("nrmse", None)
                    verdict.pop("dissociation", None)
                if detail == "curves":
                    verdict.pop("bounds", None)
                row["postfit"] = verdict
                if data["submission"]:
                    original = _submission(data["submission"], full=detail == "full")
                    if detail != "full":
                        original.pop("fit_status")
                        original.pop("prefit")
                    row["submission"] = original
            if "posterror" in data:
                row["posterror"] = _uncertainty.report(analysis, name, family, data["posterror"], detail)
            rows.append(row)
    return json_value(rows)
