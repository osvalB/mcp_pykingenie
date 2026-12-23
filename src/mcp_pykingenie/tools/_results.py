"""Read native surface results and convert their tables to MCP values."""

import math

import numpy as np
import pandas as pd
from mcp.server.mcpserver.exceptions import ToolError


def family_view(analysis, kind, *, fitted_only=False, names=None):
    """Expose PyKinGenie's detached result view and translate stale-fit errors."""
    try:
        return analysis.surface_results(kind, fitted_only=fitted_only, datasets=names)
    except (KeyError, ValueError) as exc:
        raise ToolError(str(exc)) from exc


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


def parameter_records(table, fit, *, include_midpoints):
    """Return one record per fitted row without changing the saved table."""
    if include_midpoints:
        # PyKinGenie stores one C50 per fit and one surface midpoint per Rmax.
        # assign broadcasts scalar values and aligns the array in fitted row order.
        table = table.assign(**{"C50 (derived) [µM]": fit.C50, "C50_surface (derived) [µM]": fit.C50_surface})
    return json_value(table)
