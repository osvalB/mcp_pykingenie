"""Standalone diagnostics outside the combined QC classifiers."""

from typing import Any, Literal

from mcp.server.mcpserver.exceptions import ToolError

from mcp_pykingenie.mcp import mcp

from . import _pykingenie as kg
from ._results import json_value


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
    if not kg.PY_KINETICS.fittings_names:
        raise ToolError("No fitting datasets are available. Run initiate_fitting_datasets first.")
    try:
        checks = kg.PY_KINETICS.check_inter_step_correction(
            threshold, noise_multiplier, noise_window_seconds, correction_npoints=correction_npoints
        )
    except (TypeError, ValueError) as exc:
        raise ToolError(str(exc)) from exc
    return json_value(
        [{"Dataset": name, "Flag": data["flag"], "Traces": data["traces"]} for name, data in checks.items()]
    )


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

    Read Normalisation response and Normalisation source for each phase.
    Single-cycle kinetics uses total signal above the cycle baseline, including
    carryover. Incremental nRMSE (%) describes the added association signal
    and never changes QC flags. Independent injections use the association
    span for both phases. Unscored percentages are null.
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
