"""Standalone diagnostics outside the combined QC classifiers."""

import math
from typing import Any, Literal

import numpy as np
from mcp.server.mcpserver.exceptions import ToolError
from numpy.lib.stride_tricks import sliding_window_view
from scipy.stats import median_abs_deviation

from mcp_pykingenie.mcp import mcp

from . import _pykingenie as kg
from ._qc import json_value


def _noise_residuals(times, signal, boundary, window, correction_npoints) -> np.ndarray:
    """Sample fluctuations in one phase, ordered from the transition outward."""
    excluded = correction_npoints
    offsets = np.asarray(times, dtype=float)[excluded:] - boundary
    signals = np.asarray(signal, dtype=float)[excluded:]
    nearby = np.isfinite(offsets) & (np.abs(offsets) <= window)
    offsets, signals = offsets[nearby], signals[nearby]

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
    if correction_npoints is not None and (type(correction_npoints) is not int or correction_npoints < 1):
        raise ToolError("correction_npoints must be a positive integer or null.")
    if noise_multiplier is not None and (not math.isfinite(noise_multiplier) or noise_multiplier <= 0):
        raise ToolError("noise_multiplier must be a finite, positive number or null.")
    # 1.1.0 handles the endpoints, relative threshold and uncorrected noise.
    # Only corrected traces need the MCP sliding-window noise estimate.
    try:
        checks = kg.PY_KINETICS.check_inter_step_correction(
            threshold, noise_multiplier if correction_npoints is None else None, noise_window_seconds
        )
    except ValueError as exc:
        raise ToolError(str(exc)) from exc
    if not kg.PY_KINETICS.fittings_names:
        raise ToolError("No fitting datasets are available. Run initiate_fitting_datasets first.")
    results = []
    for name, data in checks.items():
        traces = json_value(data["traces"])
        flag = data["flag"]
        if correction_npoints is not None and noise_multiplier is not None:
            fit = kg.PY_KINETICS.fittings[name]
            for row in traces:
                if row["Jump"] is None:
                    continue
                i = row["Trace"] - 1
                noise = _local_jump_noise(
                    fit.time_assoc_lst[i],
                    fit.assoc_lst[i],
                    fit.time_disso_lst[i],
                    fit.disso_lst[i],
                    noise_window_seconds,
                    correction_npoints,
                )
                row["Local noise"] = noise
                row["Jump / noise"] = row["Jump"] / noise if noise else None
                if row["Flag"] == "warn":
                    if noise is None:
                        row["Flag"] = "not_evaluated"
                    elif row["Jump"] <= noise_multiplier * noise:
                        row["Flag"] = "pass"
            flags = {row["Flag"] for row in traces}
            flag = "warn" if "warn" in flags else "pass" if flags == {"pass"} else "not_evaluated"
        results.append({"Dataset": name, "Flag": flag, "Traces": traces})
    return json_value(results)


@mcp.tool()
def check_kinetics_fit_rmse(
    threshold_percent: float | None = None,
    min_response: float | None = None,
    fail_threshold_percent: float | Literal["configured"] | None = "configured",
    min_signal_to_noise: float | None = None,
) -> list[dict[str, Any]]:
    """Read per-phase kinetic nRMSE and flagged curves with optional one-call overrides.

    Omit thresholds to use current settings. Explicit null for fail_threshold_percent
    keeps warnings only. The worst phase flag here can differ from the aggregate
    fit verdict in get_qc_results, which accounts for the fraction of flagged curves.
    """
    view = kg.family_view(kg.PY_KINETICS, "kinetics")
    if not view.fittings:
        raise ToolError("No fitting datasets are available. Run initiate_fitting_datasets first.")
    overrides = {} if fail_threshold_percent == "configured" else {"fail_threshold_percent": fail_threshold_percent}
    try:
        checks = view.check_kinetics_fit_rmse(
            threshold_percent=threshold_percent,
            min_response=min_response,
            min_signal_to_noise=min_signal_to_noise,
            **overrides,
        )
    except (ValueError, TypeError) as exc:
        raise ToolError(str(exc)) from exc
    return json_value(
        [
            {"Dataset": name, "Flag": data["flag"], "Traces": data["traces"], "Flagged curves": data["flagged_curves"]}
            for name, data in checks.items()
        ]
    )
