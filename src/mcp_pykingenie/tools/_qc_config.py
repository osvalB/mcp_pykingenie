"""MCP access to PyKinGenie's session-level surface QC configuration."""

from typing import Any, Literal

from mcp.server.mcpserver.exceptions import ToolError
from pydantic import StrictBool

from mcp_pykingenie.mcp import mcp

from . import _pykingenie as kg
from ._results import json_value

Stage = Literal["prefit", "postfit", "posterror"]
_STAGES = ("prefit", "postfit", "posterror")

# Only presentation metadata belongs here. The installed library owns the
# list of fields, validation, defaults and model-specific RSS thresholds.
_FIELDS = {
    "association_min_signal_to_noise": ("ratio", "Minimum association signal/noise for equilibrium and rise timing"),
    "equilibrium_max_slope": ("normalized slope", "Largest absolute slope after allowing for noise"),
    "steady_state_min_concentrations": ("count", "Minimum distinct doses after equilibrium exclusions"),
    "steady_state_saturation_ratio": ("ratio", "Low/high dose plateau ratio indicating saturation"),
    "fast_association_min_points": ("points", "Minimum samples to half the association response"),
    "fast_association_exception_loss_fraction": ("fraction", "Loss required to allow a fast association"),
    "fast_dissociation_min_points": ("points", "Minimum samples to half the observed decay"),
    "fast_dissociation_min_signal_to_noise": ("ratio", "Minimum loss/noise to evaluate fast decay"),
    "fast_dissociation_min_loss_fraction": ("fraction", "Minimum loss for a fast decay warning"),
    "fast_dissociation_slow_phase_loss_fraction": ("fraction", "Late loss that clears a fast decay warning"),
    "dose_order_min_concentration_ratio": ("ratio", "Minimum highest/comparison dose ratio within each Smax group"),
    "dose_order_loss_fraction": ("fraction", "Stop before the highest dose loses this share of its observed drop"),
    "dose_order_window_fraction": ("fraction", "Share of common wash time used if the highest dose has no net loss"),
    "dose_order_response_tolerance": (
        "fraction",
        "Largest passing deficit relative to the absolute lower-dose response",
    ),
    "dose_order_fail_threshold": (
        "fraction",
        "Deficit that blocks kinetics. Must exceed dose_order_response_tolerance",
    ),
    "rising_dissociation_early_window": ("phase fractions", "Early dissociation median window"),
    "rising_dissociation_late_window": ("phase fractions", "Late dissociation median window"),
    "rising_dissociation_noise_multiplier": ("multiple", "Minimum rise relative to noise"),
    "rising_dissociation_response_fraction": ("fraction", "Minimum rise relative to the association endpoint"),
    "below_baseline_window": ("phase fractions", "Late dissociation window for the baseline check"),
    "below_baseline_noise_multiplier": ("multiple", "Required baseline deficit relative to noise"),
    "below_baseline_response_fraction": ("fraction", "Required baseline deficit relative to response"),
    "weak_association_min_signal_to_noise": ("ratio", "Minimum rise/noise to clear weak association"),
    "weak_association_rise_window": ("phase fractions", "Window for estimating the association rise"),
    "weak_association_noise_window": ("phase fractions", "Window for estimating association noise"),
    "weak_association_noise_lag_seconds": ("s", "Lag between samples for noise estimation"),
    "weak_association_noise_lag_tolerance_seconds": ("s", "Allowed deviation from the noise lag"),
    "association_min_points": ("points", "Minimum valid association points in each curve"),
    "bounds_relative_tolerance": ("fraction", "Relative distance considered near a parameter bound"),
    "rmse_warn_threshold_percent": ("%", "Warn at or above this normalized RMSE"),
    "rmse_fail_threshold_percent": ("%", "Fail above this normalized RMSE. Null keeps warnings only"),
    "rmse_min_response": ("response units", "Minimum phase reference response or steady-state group maximum to score"),
    "rmse_min_signal_to_noise": ("ratio", "Minimum kinetic reference response divided by phase residual noise"),
    "rmse_min_flagged_curve_fraction": ("fraction", "Fraction of scored curves or groups needed to flag a fit"),
    "dissociation_fraction_threshold": ("fraction", "Required dissociated fraction at the highest dose"),
    "signal_ratio_warn_threshold_percent": ("%", "Allowed induced-fit signal amplitude difference"),
    "loo_cv_warn": ("%", "Warn at this leave-one-out coefficient of variation"),
    "loo_cv_fail": ("%", "Fail a parameter at this leave-one-out coefficient of variation"),
    "loo_coverage_pass": ("%", "Pass above this share of valid eligible omissions"),
    "loo_coverage_fail": ("%", "Fail below this share of valid eligible omissions"),
    "loo_influence_warn": ("fold", "Warn at this symmetric fold change from the full fit"),
    "loo_influence_fail": ("fold", "Fail a primary parameter above this fold change"),
    "rss_width_warn": ("ratio", "Warn at this upper/lower limit ratio. Null uses model defaults"),
    "rss_width_fail": ("ratio", "Fail at this upper/lower limit ratio. Null uses model defaults"),
}


def _stages(stage):
    if stage == "all":
        return list(_STAGES)
    if stage not in _STAGES:
        raise ToolError(f"Unknown QC stage {stage!r}.")
    return [stage]


def _describe(stage):
    data = kg.PY_KINETICS.surface_qc_config()[stage]
    data["fields"] = {}
    for key in data["defaults"]:
        unit, description = _FIELDS.get(key, (None, key.replace("_", " ")))
        data["fields"][key] = {"unit": unit, "description": description}
    return json_value(data)


@mcp.tool()
def get_qc_config(stage: Literal["all", "prefit", "postfit", "posterror"] = "all") -> dict[str, Any]:
    """Read enabled stages, settings, PyKinGenie defaults, units and descriptions for this analyzer."""
    return {name: _describe(name) for name in _stages(stage)}


@mcp.tool()
def update_qc_config(
    stage: Stage, settings: dict[str, Any] | None = None, enabled: StrictBool | None = None
) -> dict[str, Any]:
    """Update one QC stage atomically. Omitted fields on active stages stay unchanged.

    Pass enabled=false alone to disable. Changing settings on a disabled stage
    requires enabled=true in the same call. Re-enabling applies the supplied
    settings to PyKinGenie defaults. Explicit null disables the nRMSE failure threshold or
    restores model-specific RSS limits. Never runs fits or error calculations.
    """
    if stage not in _STAGES:
        raise ToolError(f"Unknown QC stage {stage!r}.")
    settings = settings or {}
    before = _describe(stage)
    unknown = settings.keys() - before["defaults"].keys()
    if unknown:
        raise ToolError(f"Unknown {stage} fields: {', '.join(sorted(unknown))}")
    if enabled is None and not settings:
        raise ToolError("Supply settings or enabled.")
    if settings and not before["enabled"] and enabled is not True:
        raise ToolError(f"{stage} QC is disabled. Pass enabled=True with settings to re-enable it and apply changes.")
    toggle = None if enabled and before["enabled"] else enabled
    try:
        getattr(kg.PY_KINETICS, f"set_{stage}_qc")(toggle, **settings)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ToolError(str(exc)) from exc
    after = _describe(stage)
    changed = {
        key: value
        for key, value in (after["settings"] or {}).items()
        if not before["enabled"] or before["settings"][key] != value
    }
    if before["enabled"] != after["enabled"]:
        changed["enabled"] = after["enabled"]
    return {"stage": stage, "changes": changed, **after}


@mcp.tool()
def reset_qc_config(stage: Literal["all", "prefit", "postfit", "posterror"] = "all") -> dict[str, Any]:
    """Enable the selected QC stages and restore PyKinGenie defaults without refitting."""
    for name in _stages(stage):
        getattr(kg.PY_KINETICS, f"set_{name}_qc")(True)
    return get_qc_config(stage)
