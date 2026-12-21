"""Validate heterogeneous-ligand grids before PyKinGenie replaces active fits."""

from typing import Annotated

import numpy as np
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import Field, TypeAdapter, ValidationError

# Reject booleans and numeric strings before MCP can coerce them to floats.
_Kd = Annotated[float, Field(strict=True, gt=0, allow_inf_nan=False)]
KdGrid = Annotated[list[_Kd], Field(strict=True, min_length=1)]
_grid = TypeAdapter(KdGrid)


def _parse(name, values):
    """Use the same constraints for callers going directly through Python."""
    if values is None:
        return None
    try:
        return _grid.validate_python(values)
    except ValidationError as exc:
        raise ToolError(f"{name} must be null or a nonempty list of finite, positive numbers.") from exc


def validate_grids(first, second):
    """Automatic grids are generated from a preliminary fit inside PyKinGenie."""
    first = _parse("Kd1_values", first)
    second = _parse("Kd2_values", second)
    if first is not None and second is not None and min(first) >= max(second):
        raise ToolError("Kd1_values and Kd2_values must allow at least one pair with Kd1 < Kd2.")
    return first, second


def check_dose_bounds(fittings, preview, force, first, second):
    """Check the PyKinGenie 1.1 lower bound for every dataset about to be fitted."""
    if first is None or second is None:
        return
    # The smallest Kd1 and largest Kd2 are the easiest pair to satisfy.
    # If they fail, no pair in the Cartesian product can be used.
    kd1, kd2 = min(first), max(second)
    for name, fit in fittings.items():
        if not force and preview[name]["kinetics"] == "blocked":
            continue
        doses = np.asarray(fit.lig_conc_lst, dtype=float)
        positive = doses[np.isfinite(doses) & (doses > 0)]
        if positive.size:
            lower = 10 * min(kd1, positive.min() / 10)
            if kd2 < lower:
                raise ToolError(
                    f"{name}: no Kd pair meets the fitting bound. For this Kd1 grid, "
                    f"Kd2_values must include a value of at least {lower} µM."
                )
