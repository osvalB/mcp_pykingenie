"""Validate heterogeneous-ligand grids before PyKinGenie replaces active fits."""

from copy import deepcopy
from math import isfinite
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


def _automatic_limit(name, fit, shared_smax, *, first):
    """Find the smallest automatic Kd1 or largest automatic Kd2 on a disposable fitter."""
    try:
        probe = deepcopy(fit)
        # Mirror PyKinGenie 1.1's nested initializer. A standalone 1:1 fit
        # applies different trimming and rate-identifiability checks.
        probe._fit_in_progress = True
        probe._clear_active_fit_state()
        probe.fit_model = "two_site_heterogeneous_ligand_association_and_dissociation"
        if probe.Kd_ss is None and not probe.is_single_cycle:
            probe._seed_steady_state_kd()
        if probe.smax_guesses_unq is None or probe.smax_guesses_shared is None:
            probe.get_steady_state()
        probe.fit_one_site_assoc_and_disso(shared_smax=shared_smax, fixed_t0=True, fit_ktr=False)
        limit = float(probe.Kd) * (0.01 if first else 100)
        if not isfinite(limit) or limit <= 0:
            raise ValueError("The preliminary fit did not yield a finite, positive grid limit.")
        return limit
    except Exception as exc:
        raise ToolError(f"{name}: cannot validate the automatic Kd grid ({str(exc) or type(exc).__name__}).") from exc


def check_dose_bounds(fittings, preview, force, first, second, *, shared_smax):
    """Validate all selected datasets before submitting even the first fit."""
    if first is None and second is None:
        return
    # If the smallest Kd1 and largest Kd2 fail, no pair can work.
    minimum = min(first) if first is not None else None
    maximum = max(second) if second is not None else None
    for name, fit in fittings.items():
        if not force and preview[name]["kinetics"] == "blocked":
            continue
        kd1, kd2 = minimum, maximum
        if kd1 is None:
            kd1 = _automatic_limit(name, fit, shared_smax, first=True)
            if kd1 >= kd2:
                raise ToolError(
                    f"{name}: Kd1 < Kd2 requires a Kd2_values entry above the automatic Kd1 minimum of {kd1} µM."
                )
        elif kd2 is None:
            kd2 = _automatic_limit(name, fit, shared_smax, first=False)
            if kd1 >= kd2:
                raise ToolError(
                    f"{name}: Kd1 < Kd2 requires a Kd1_values entry below the automatic Kd2 maximum of {kd2} µM."
                )
        doses = np.asarray(fit.lig_conc_lst, dtype=float)
        positive = doses[np.isfinite(doses) & (doses > 0)]
        if positive.size:
            lower = 10 * min(kd1, positive.min() / 10)
            if kd2 < lower:
                raise ToolError(
                    f"{name}: no Kd pair meets the fitting bound. For this Kd1 grid, "
                    f"Kd2_values must include a value of at least {lower} µM (current maximum {kd2} µM)."
                )
