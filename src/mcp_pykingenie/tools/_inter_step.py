"""Check association-to-dissociation jumps in measured fitting traces."""

import math
from itertools import zip_longest
from typing import Any

import numpy as np
from mcp.server.mcpserver.exceptions import ToolError
from numpy.lib.stride_tricks import sliding_window_view
from scipy.stats import median_abs_deviation

from mcp_pykingenie.mcp import mcp

from . import _pykingenie as kg


def _noise_residuals(times, signal, boundary, window, correction_npoints) -> np.ndarray:
    """Sample fluctuations in one phase, ordered from the transition outward."""
    excluded = correction_npoints if correction_npoints is not None else 2
    offsets = np.asarray(times, dtype=float)[excluded:] - boundary
    signals = np.asarray(signal, dtype=float)[excluded:]
    nearby = np.isfinite(offsets) & (np.abs(offsets) <= window)
    offsets, signals = offsets[nearby], signals[nearby]

    if correction_npoints is None:
        finite = np.isfinite(signals)
        offsets, signals = offsets[finite], signals[finite]
        if len(signals) < 5 or offsets[0] == offsets[-1]:
            return np.array([])
        trend = np.polyval(np.polyfit(offsets, signals, 1), offsets)
        return signals - trend

    if len(signals) < correction_npoints:
        return np.array([])
    windows = sliding_window_view(signals, correction_npoints)
    # After aligning averages, each boundary endpoint contributes its deviation from its window mean.
    residuals = windows[:, 0] - windows.mean(axis=1)
    residuals = residuals[np.isfinite(residuals)]
    return residuals - np.median(residuals) if len(residuals) else residuals


def _local_jump_noise(
    association_time, association, dissociation_time, dissociation, window, correction_npoints
) -> float | None:
    """Estimate jump noise from within-phase residuals outside the correction points."""
    if (
        association_time is None
        or dissociation_time is None
        or len(association_time) != len(association)
        or len(dissociation_time) != len(dissociation)
        or not math.isfinite(dissociation_time[0])
    ):
        return None
    if correction_npoints == 1:
        return 0.0  # A one-point correction matches the two endpoints exactly.

    boundary = dissociation_time[0]
    association_residuals = _noise_residuals(
        association_time[::-1], association[::-1], boundary, window, correction_npoints
    )
    dissociation_residuals = _noise_residuals(dissociation_time, dissociation, boundary, window, correction_npoints)
    if min(len(association_residuals), len(dissociation_residuals)) < 5:
        return None

    # Use representative quantiles to bound memory for densely sampled windows.
    quantiles = np.linspace(0, 1, 256)
    if len(association_residuals) > len(quantiles):
        association_residuals = np.quantile(association_residuals, quantiles)
    if len(dissociation_residuals) > len(quantiles):
        dissociation_residuals = np.quantile(dissociation_residuals, quantiles)
    jumps = dissociation_residuals[:, None] - association_residuals[None, :]
    noise = float(median_abs_deviation(jumps, axis=None, scale="normal"))
    return noise if math.isfinite(noise) else None


@mcp.tool()
def check_inter_step_correction(
    threshold: float = 0.05,
    noise_multiplier: float | None = 3.0,
    noise_window_seconds: float = 20.0,
    correction_npoints: int | None = None,
) -> list[dict[str, Any]]:
    """
    Check for signal jumps from association to dissociation in fitting datasets.

    Run after ``initiate_fitting_datasets``, preferably with association-aligned
    data. The check compares the last measured association point and the first
    measured dissociation point, including points excluded by ``trim_time``.
    It warns when the absolute jump exceeds both the relative cutoff and the
    local noise cutoff. A jump exactly at either cutoff passes.

    Parameters
    ----------
    threshold : float
        Nonnegative fraction of the absolute association endpoint. Default 0.05 (5%).
    noise_multiplier : float or None
        Positive multiple of the estimated jump noise. Default 3.0. Use null
        to apply the relative cutoff alone.
    noise_window_seconds : float
        Positive duration of each side's noise window. Default 20 seconds.
    correction_npoints : int or None
        Number of points used per phase by ``inter_step_correction`` on the
        selected traces. Leave null for uncorrected traces, including traces
        with association alignment only. Pass 2 after the default inter-step
        correction. Select traces processed the same way when setting this.

    Returns
    -------
    list of dict
        One record per dataset with its flag and per-trace measurements.
        A dataset warns if any trace warns. Otherwise, it passes if all traces
        pass and is ``'not_evaluated'`` if any trace is unevaluable or absent.
        A trace is unevaluable when an endpoint is missing or non-finite, or
        when the jump exceeds the relative cutoff and local noise is required
        but unavailable. Undefined ratios and unavailable noise are null.

    Notes
    -----
    Jump noise is the scaled median absolute deviation of differences between
    local residuals on both sides of the transition. The estimator excludes the
    two samples nearest the boundary on each side, or the number used for the
    correction. It removes local linear trends before correction and uses
    endpoint deviations from sliding window means after correction. It needs
    at least five residuals per phase. A one-point correction has zero residual
    noise in the endpoint gap by construction.
    """
    if not math.isfinite(threshold) or threshold < 0:
        raise ToolError("threshold must be a finite, nonnegative fraction (0.05 means 5%).")
    if noise_multiplier is not None and (not math.isfinite(noise_multiplier) or noise_multiplier <= 0):
        raise ToolError("noise_multiplier must be a finite, positive number or null.")
    if not math.isfinite(noise_window_seconds) or noise_window_seconds <= 0:
        raise ToolError("noise_window_seconds must be a finite, positive number.")
    if correction_npoints is not None and (not isinstance(correction_npoints, int) or correction_npoints < 1):
        raise ToolError("correction_npoints must be a positive integer or null.")
    if not kg.PY_KINETICS.fittings_names:
        raise ToolError("No fitting datasets are available. Run initiate_fitting_datasets first.")

    results = []
    for dataset in kg.PY_KINETICS.fittings_names:
        fitting = kg.PY_KINETICS.fittings[dataset]
        groups = [
            getattr(fitting, attr, None) for attr in ("assoc_lst", "disso_lst", "time_assoc_lst", "time_disso_lst")
        ]
        phases = zip_longest(*(group if group is not None else () for group in groups))
        traces = []
        for index, (association, dissociation, association_time, dissociation_time) in enumerate(phases, start=1):
            association_end = float(association[-1]) if association is not None and len(association) else math.nan
            dissociation_start = float(dissociation[0]) if dissociation is not None and len(dissociation) else math.nan
            flag = "not_evaluated"
            jump = relative_jump = jump_to_noise = math.nan
            noise = None
            if math.isfinite(association_end) and math.isfinite(dissociation_start):
                jump = abs(dissociation_start - association_end)
                if association_end != 0:
                    relative_jump = jump / abs(association_end)
                if noise_multiplier is not None:
                    noise = _local_jump_noise(
                        association_time,
                        association,
                        dissociation_time,
                        dissociation,
                        noise_window_seconds,
                        correction_npoints,
                    )
                    if noise:
                        jump_to_noise = jump / noise
                tolerance = threshold * abs(association_end)
                # Inclusive endpoint limits keep decimal values such as 1.05 within 5% of 1.0.
                if association_end - tolerance <= dissociation_start <= association_end + tolerance:
                    flag = "pass"
                elif noise_multiplier is None:
                    flag = "warn"
                elif noise is not None:
                    flag = "warn" if jump > noise_multiplier * noise else "pass"

            traces.append(
                {
                    "Trace": index,
                    "Association end": association_end if math.isfinite(association_end) else None,
                    "Dissociation start": dissociation_start if math.isfinite(dissociation_start) else None,
                    "Jump": jump if math.isfinite(jump) else None,
                    "Relative jump": relative_jump if math.isfinite(relative_jump) else None,
                    "Local noise": noise,
                    "Jump / noise": jump_to_noise if math.isfinite(jump_to_noise) else None,
                    "Flag": flag,
                }
            )

        flags = {trace["Flag"] for trace in traces}
        flag = "warn" if "warn" in flags else "pass" if flags == {"pass"} else "not_evaluated"
        results.append({"Dataset": dataset, "Flag": flag, "Traces": traces})

    return results
