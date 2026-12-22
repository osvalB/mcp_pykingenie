"""Keep the latest submission separate from PyKinGenie's archive of successful fits."""

import warnings
from copy import copy
from dataclasses import asdict, dataclass, field

from mcp.server.mcpserver.exceptions import ToolError


@dataclass
class Submission:
    """One fit family on one generated fitter. No key means the batch produced no fit."""

    key: str | None
    qc_config: dict
    native_postfit: dict | None = None
    report: dict = field(default_factory=dict)
    calculations: dict = field(default_factory=dict)
    uncertainty_snapshots: list[dict] = field(default_factory=list)

    def snapshots_for(self, method):
        """Return the assessments for one method in calculation order."""
        return [entry for entry in self.uncertainty_snapshots if entry["method"] == method]


def stage_settings(analysis, stage):
    """Capture the analyzer settings, including resolved model-specific RSS limits."""
    config = getattr(analysis, f"{stage}_qc")
    if config is False:
        return {"enabled": False, "settings": None}
    data = {"enabled": True, "settings": asdict(config)}
    if stage == "posterror":
        data["rss_width_limits"] = {
            model: dict(zip(("warn", "fail"), config.rss_width_limits(one_to_one=plain), strict=True))
            for model, plain in (("plain_one_to_one", True), ("other", False))
        }
    return data


def verdict(config, result):
    """Never translate missing evidence into a pass."""
    if config is False:
        return {"flag": "disabled", "reasons": []}
    return result or {"flag": "not_evaluated", "reasons": []}


def publish_preparation(analysis, staged):
    """Publish the fit registry and derived results together on the shared analyzer."""
    analysis.fittings = staged.fittings
    analysis.fittings_names = staged.fittings_names
    analysis.postfit_qc_results.clear()
    analysis.postfit_qc_results.update(staged.postfit_qc_results)
    if hasattr(staged, "fit_params_kinetics_all"):
        analysis.fit_params_kinetics_all = staged.fit_params_kinetics_all


def refresh_kinetic_table(analysis) -> str | None:
    """Refresh an existing table after a batch, keeping its outcomes available."""
    if not hasattr(analysis, "fit_params_kinetics_all"):
        return None
    try:
        analysis.get_fitting_results()
    except ValueError as exc:
        # PyKinGenie validates all active fits before replacing the old table.
        message = f"Could not refresh the combined kinetic table. Previous table retained. {exc}"
        warnings.warn(message, stacklevel=3)
        return message
    return None


def record_submission(analysis, kind, qc_config):
    """Index current results and share one QC snapshot across the batch."""
    field = "fit_params_ss" if kind == "steady_state" else "fit_params_kinetics"
    for fit in analysis.fittings.values():
        key = fit.save_fit_result() if getattr(fit, field) is not None else None
        vars(fit).setdefault("_mcp_submissions", {})[kind] = Submission(key, qc_config)


def family_view(analysis, kind, *, fitted_only=False, activate=False, names=None):
    """Select validated fits without changing the active model on a read.

    A shallow analyzer view shares the measured traces. Restore inactive fits on
    private fitter copies so plots and queries never write back to the archive.
    Only explicit uncertainty calculations need to activate a saved fit in place.
    """
    view = copy(analysis)
    view.fittings = {}
    for name in analysis.fittings_names if names is None else names:
        fit = analysis.fittings[name]
        result = getattr(fit, "_mcp_submissions", {}).get(kind)
        if result is None or result.key is None:
            if fitted_only:
                continue
            # Include observations for trace plots, without overlays from a
            # different family, a failed submission or a previous batch.
            if getattr(fit, "active_fit_result", None) is not None:
                fit = copy(fit)
                fit.active_fit_result = None
                fit.clear_fittings()
        else:
            try:
                fit.validate_fit_result(result.key)
                if fit.active_fit_result != result.key:
                    if not activate:
                        fit = copy(fit)
                        # Switching normally saves the old active fit first.
                        fit.active_fit_result = None
                    fit.restore_fit_result(result.key)
            except (ValueError, KeyError) as exc:
                raise ToolError(f"{name}: {exc}") from exc
        view.fittings[name] = fit
    view.fittings_names = list(view.fittings)
    return view
