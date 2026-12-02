"""Check that the measured dissociation is large enough to determine k_off."""

import math
from typing import Any

import numpy as np
from mcp.server.mcpserver.exceptions import ToolError

from mcp_pykingenie.mcp import mcp

from . import _pykingenie as kg

# Points averaged (median) at each end of a dissociation step, so a single
# noisy point does not decide the fraction.
END_POINTS = 5


def _number_or_none(value: float) -> float | None:
    return value if math.isfinite(value) else None


def dissociated_fraction(signal) -> tuple[float, float, float]:
    """
    Signal lost during one dissociation step.

    Returns
    -------
    tuple of float
        Start signal, end signal (medians of the first and last finite
        ``END_POINTS`` points) and the fraction ``(start - end) / start``.
        The fraction is NaN when the trace is too short or the start signal is
        not positive (no bound analyte to lose).
    """
    values = np.asarray(signal if signal is not None else [], dtype=float).ravel()
    values = values[np.isfinite(values)]
    n = min(END_POINTS, len(values) // 2)
    if n == 0:
        return math.nan, math.nan, math.nan
    start, end = float(np.median(values[:n])), float(np.median(values[-n:]))
    fraction = (start - end) / start if start > 0 else math.nan
    return start, end, fraction


@mcp.tool()
def check_dissociation_fraction(threshold: float = 0.05) -> list[dict[str, Any]]:
    """
    Check that each dataset has at least one curve that dissociates measurably.

    Run after ``initiate_fitting_datasets``; no fit is needed. For each curve,
    the dissociated fraction is ``(start - end) / start``, where start and end
    are the medians of the first and last 5 measured points of its
    dissociation step. A dataset is ``'pass'`` when at least one curve loses
    more than ``threshold`` of its signal, and ``'warn'`` when none does: the
    signal barely decays, so k_off (and the Kd derived from it) is only an
    upper limit. Use a longer dissociation step or report k_off as an upper
    limit. Curves with no positive start signal are ``'not_evaluated'``; a
    dataset with no evaluable curve is ``'not_evaluated'`` too.

    Parameters
    ----------
    threshold : float
        Fraction of the start signal that must be lost. Default 0.05 (5%).

    Returns
    -------
    list of dict
        One record per dataset with ``Dataset``, ``Flag`` and ``Curves``. Each
        curve has ``Curve`` (1-based), ``Concentration [µM]``, ``Start signal``,
        ``End signal``, ``Dissociated fraction`` (null when not evaluated) and
        ``Above threshold``.
    """
    if not (isinstance(threshold, (int, float)) and math.isfinite(threshold) and 0 < threshold < 1):
        raise ToolError("threshold must be a fraction between 0 and 1 (0.05 means 5%).")
    if not kg.PY_KINETICS.fittings_names:
        raise ToolError("No fitting datasets are available. Run initiate_fitting_datasets first.")

    results = []
    for dataset in kg.PY_KINETICS.fittings_names:
        fitting = kg.PY_KINETICS.fittings[dataset]
        traces = getattr(fitting, "disso_lst", None)
        traces = [] if traces is None else list(traces)
        concentrations = getattr(fitting, "lig_conc_lst", None)
        concentrations = [] if concentrations is None else list(concentrations)

        curves = []
        for index, signal in enumerate(traces):
            start, end, fraction = dissociated_fraction(signal)
            concentration = float(concentrations[index]) if index < len(concentrations) else math.nan
            curves.append({
                "Curve": index + 1,
                "Concentration [µM]": _number_or_none(concentration),
                "Start signal": _number_or_none(start),
                "End signal": _number_or_none(end),
                "Dissociated fraction": _number_or_none(fraction),
                "Above threshold": bool(math.isfinite(fraction) and fraction > threshold),
            })

        evaluated = [c for c in curves if c["Dissociated fraction"] is not None]
        flag = ("not_evaluated" if not evaluated
                else "pass" if any(c["Above threshold"] for c in evaluated) else "warn")
        results.append({"Dataset": dataset, "Flag": flag, "Curves": curves})

    return results
