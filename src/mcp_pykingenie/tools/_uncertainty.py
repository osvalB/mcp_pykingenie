"""Format PyKinGenie uncertainty assessments and saved evidence for MCP."""

from math import isfinite

from mcp.server.mcpserver.exceptions import ToolError


def _format_regions(regions):
    """Use extra digits when rounding would hide a narrow gap."""
    pairs = [(float(lo), float(hi)) for lo, hi in regions]
    if any(not (isfinite(lo) and isfinite(hi) and lo <= hi) for lo, hi in pairs):
        raise ValueError("Invalid region boundaries")
    labels = {value: f"{value:.8g}" for pair in pairs for value in pair}
    if len(set(labels.values())) < len(labels):
        labels = {value: str(value) for value in labels}
    return " or ".join(f"[{labels[lo]}, {labels[hi]}]" for lo, hi in pairs)


def region_notes(table, reasons=()):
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


def records(analysis, method, kind, names):
    """Read a native evidence table without changing the active fit."""
    if not names:
        return {}
    try:
        return analysis.get_surface_uncertainty(method, kind=kind, datasets=names)
    except (KeyError, ValueError) as exc:
        raise ToolError(str(exc)) from exc


def verdict(data, detail="summary"):
    """Keep check flags compact and expand diagnostics on request."""
    result = {key: data[key] for key in ("flag", "reasons", "methods", "loo_applicable") if key in data}
    checks = data.get("checks", {})
    result["checks"] = {key: check["flag"] for key, check in checks.items()}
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


def report(analysis, name, family, data, detail):
    """Attach requested evidence to the current verdict, separate from saved snapshots."""
    result = verdict(data, detail)
    if "calculations" not in data:
        return result
    attempts = data["calculations"]
    if detail == "full":
        result.update(calculations=attempts, snapshots=data["snapshots"])
    else:
        result["calculations"] = {method: _compact(attempt) for method, attempt in attempts.items()}
    curves = detail in ("curves", "full") and analysis.posterror_qc
    if curves and "loo" in attempts:
        omissions = records(analysis, "loo", family, [name])[name]["omissions"]
        if omissions is not None:
            result["omissions"] = omissions
    if "rss" in attempts:
        intervals = records(analysis, "rss", family, [name])[name]["intervals"]
        result.update(region_notes(intervals, data["reasons"]))
        if curves and intervals is not None:
            result["endpoints"] = intervals
    return result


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
    batch = analysis.calculate_surface_uncertainty(method, datasets=names)
    for name, outcome in batch["datasets"].items():
        quality = verdict(outcome["posterror"])
        if outcome.get("status") == "not_applicable":
            outcome["reason"] = outcome["reason"].replace("Use RSS.", "Use calc_rss_errors.")
        if "snapshot_id" in outcome or quality.get("methods"):
            evidence = {label: records(analysis, label, "kinetics", [name]).get(name) for label in ("loo", "rss")}
            quality["calculations"] = {
                label: _compact(record["calculation"])
                for label, record in evidence.items()
                if record and record["calculation"]
            }
            if evidence["rss"]:
                quality.update(region_notes(evidence["rss"]["intervals"], quality["reasons"]))
        row = {"Dataset": name, "kind": "kinetics", "method": method, **outcome, "posterror": quality}
        if batch["warnings"]:
            row["warnings"] = batch["warnings"]
        rows.append(row)
    return rows


def rss_records(analysis, names, kind):
    """Read per-parameter endpoints, including retry factors and disconnected regions."""
    if kind not in ("all", "steady_state", "kinetics"):
        raise ToolError(f"Unknown fit kind {kind!r}.")
    rows = []
    for family in ("kinetics", "steady_state") if kind == "all" else [kind]:
        for name, record in records(analysis, "rss", family, names).items():
            table = record["intervals"]
            rows.append(
                {
                    "Dataset": name,
                    "kind": family,
                    **record,
                    "intervals": table if table is not None else [],
                    **region_notes(table),
                }
            )
    return rows
