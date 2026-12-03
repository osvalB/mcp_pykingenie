"""Measure the residual error of fitted kinetic sensorgrams."""

import math
from itertools import zip_longest
from typing import Any

import numpy as np
from mcp.server.mcpserver.exceptions import ToolError
from pykingenie.utils.fitting_surface import trim_masks
from scipy.stats import median_abs_deviation

from mcp_pykingenie.mcp import mcp

from . import _pykingenie as kg
from ._exports import _python_value

DEFAULT_NRMSE_THRESHOLD_PERCENT = 5.0
DEFAULT_FAIL_THRESHOLD_PERCENT = 10.0
DEFAULT_MIN_SIGNAL_TO_NOISE = 20.0


def _series(values):
    return () if values is None else values


def _fitted_window(time, observed, trim_time):
    time = np.asarray(time, dtype=float)
    observed = np.asarray(observed, dtype=float)
    if time.ndim != 1 or time.shape != observed.shape or not time.size or not np.isfinite(time).all():
        return None, None

    masks = trim_masks([time], trim_time)
    keep = slice(None) if masks is None else masks[0]
    return observed[keep], keep


def _association_span(time, observed, trim_time):
    response, _ = _fitted_window(time, observed, trim_time)
    if response is None or response.size < 3 or not np.isfinite(response).all():
        return None
    # Keep a pre-trim baseline even when the fitted window starts near a plateau.
    baseline = np.asarray(observed, dtype=float)[:3]
    if not np.isfinite(baseline).all():
        return None
    span = float(np.percentile(np.abs(response - np.median(baseline)), 95))
    return span if math.isfinite(span) else None


def _phase_error(time, observed, predicted, trim_time):
    response, keep = _fitted_window(time, observed, trim_time)
    if response is None or np.shape(predicted) != np.shape(observed):
        return None, None, 0, "Measured and fitted points are missing or do not align."

    predicted = np.asarray(predicted, dtype=float)[keep]
    if not response.size or not np.isfinite(response).all() or not np.isfinite(predicted).all():
        return None, None, response.size, "The fitted window is empty or contains non-finite values."
    residuals = response - predicted
    rmse = float(np.sqrt(np.mean(np.square(residuals))))
    if not math.isfinite(rmse):
        return None, None, response.size, "The residual RMSE is non-finite."
    noise = None
    if residuals.size >= 4:
        noise = _python_value(float(median_abs_deviation(np.diff(residuals), scale="normal") / math.sqrt(2)))
    return rmse, noise, response.size, None


def _flagged_curves(traces):
    curves = {}
    for trace in traces:
        flag = trace["Flag"]
        if flag not in {"fail", "warn"}:
            continue
        index = trace["Trace"]
        curve = curves.setdefault(index, {
            "Trace": index,
            "Analyte_concentration_micromolar": trace["Analyte_concentration_micromolar"],
            "Flag": flag,
            "Phases": [],
        })
        if flag == "fail":
            curve["Flag"] = flag
        curve["Phases"].append({
            "Phase": trace["Phase"],
            "Flag": flag,
            "Normalised RMSE (%)": trace["Normalised RMSE (%)"],
        })
    return [curves[index] for index in sorted(curves)]


def _dataset_rmse(fit, threshold_percent, min_response, fail_threshold_percent, min_signal_to_noise):
    trim_time = getattr(fit, "trim_time", 0)
    association = _series(getattr(fit, "assoc_lst", None))
    association_time = _series(getattr(fit, "time_assoc_lst", None))
    spans = [
        _association_span(time, observed, trim_time)
        for time, observed in zip_longest(association_time, association)
    ]
    dissociation_time = getattr(fit, "time_disso_lst_subset", None)
    dissociation = getattr(fit, "disso_lst_subset", None)
    if dissociation_time is None or dissociation is None:
        dissociation_time = getattr(fit, "time_disso_lst", None)
        dissociation = getattr(fit, "disso_lst", None)

    concentrations = _series(getattr(fit, "lig_conc_lst", None))
    traces = []
    for phase, times, signals, predictions in (
        ("Association", association_time, association, getattr(fit, "signal_assoc_fit", None)),
        ("Dissociation", dissociation_time, dissociation, getattr(fit, "signal_disso_fit", None)),
    ):
        if predictions is None or len(predictions) == 0:
            continue
        observations = zip_longest(_series(times), _series(signals), predictions, concentrations, spans)
        for index, (time, observed, predicted, concentration, span) in enumerate(observations, start=1):
            rmse, noise, count, reason = _phase_error(time, observed, predicted, trim_time)
            signal_to_noise = span / noise if span is not None and noise else None
            percent = None
            flag = "not_evaluated"
            if rmse is not None:
                if span is None:
                    reason = "The association response span is unavailable."
                elif span <= min_response:
                    flag = "low_signal"
                    reason = "The association response span is at or below the minimum."
                elif min_signal_to_noise and noise is None:
                    reason = "The fitted phase needs at least four points and a finite noise estimate."
                elif signal_to_noise is not None and signal_to_noise < min_signal_to_noise:
                    flag = "low_signal"
                    reason = "The signal-to-noise ratio is below the minimum."
                else:
                    percent = (rmse / span) * 100
                    if not math.isfinite(percent):
                        percent = None
                        reason = "The normalised RMSE is non-finite."
                    elif fail_threshold_percent is not None and percent > fail_threshold_percent:
                        flag = "fail"
                    elif percent >= threshold_percent:
                        flag = "warn"
                    else:
                        flag = "pass"
            traces.append({
                "Trace": index,
                "Phase": phase,
                "Analyte_concentration_micromolar": _python_value(concentration),
                "Fitted points": count,
                "RMSE": rmse,
                "Association response span": span,
                "Estimated noise": noise,
                "Signal / noise": _python_value(signal_to_noise),
                "Normalised RMSE (%)": percent,
                "Flag": flag,
                "Reason": reason,
            })

    flags = {trace["Flag"] for trace in traces}
    if "fail" in flags:
        flag = "fail"
    elif "warn" in flags:
        flag = "warn"
    else:
        flag = "pass" if flags - {"low_signal"} == {"pass"} else "not_evaluated"
    result = {"Flag": flag, "Traces": traces, "Flagged curves": _flagged_curves(traces)}
    if not traces:
        result["Reason"] = "No fitted kinetic curves are available."
    elif flags == {"low_signal"}:
        result["Reason"] = "All fitted trace phases have low signal."
    return result


@mcp.tool()
def check_kinetics_fit_rmse(
    threshold_percent: float = DEFAULT_NRMSE_THRESHOLD_PERCENT,
    min_response: float = 0.0,
    fail_threshold_percent: float | None = DEFAULT_FAIL_THRESHOLD_PERCENT,
    min_signal_to_noise: float = DEFAULT_MIN_SIGNAL_TO_NOISE,
) -> list[dict[str, Any]]:
    """
    Check kinetic fit error per sensor trace and fitted phase.

    Run after ``run_kinetics_fitting``. RMSE uses the measured and fitted
    signals at the points used by the fit, respecting trimming and any
    dissociation time limit. Normalised RMSE is 100 times RMSE divided by
    the trace's measured association response span. The span is the 95th
    percentile of absolute distances from the median of the first three
    association points. The percentile uses the retained association points
    after trimming. The same span is used for both phases.

    Signal-to-noise divides the same response span by the fitted phase's
    noise estimate. Noise is the normal-scaled median absolute deviation of
    successive residual differences, divided by sqrt(2). The tool skips
    percentage scoring for low-signal phases and reports their raw RMSE.

    Parameters
    ----------
    threshold_percent : float
        Inclusive warning threshold in percent. The default is 5%.
    min_response : float
        Nonnegative minimum association span in the signal's units. Set an
        assay-specific floor to leave weak responses unevaluated. Raw RMSE
        remains available when a span is at or below the floor.
    fail_threshold_percent : float or None
        A phase fails when its normalised RMSE exceeds this percentage
        (10% by default). Use null for percentage warnings alone.
    min_signal_to_noise : float
        Skip phases below this signal-to-noise ratio. The default is 20.
        Use zero to disable the signal-to-noise check.

    Returns
    -------
    list of dict
        One record per dataset, with per-phase diagnostics and a list of
        flagged curves with their triggering phases. A dataset fails if any
        phase fails and otherwise warns if any phase warns. If the only other
        phases are low signal, the dataset passes when at least one phase
        passes. A dataset with only low-signal phases is ``not_evaluated``.
    """
    if not math.isfinite(threshold_percent) or threshold_percent <= 0:
        raise ToolError("threshold_percent must be a finite, positive percentage (5.0 means 5%).")
    if not math.isfinite(min_response) or min_response < 0:
        raise ToolError("min_response must be finite and nonnegative.")
    if fail_threshold_percent is not None:
        if not math.isfinite(fail_threshold_percent) or fail_threshold_percent <= 0:
            raise ToolError("fail_threshold_percent must be a finite, positive percentage or null.")
        if fail_threshold_percent < threshold_percent:
            raise ToolError("fail_threshold_percent must be at least threshold_percent.")
    if not math.isfinite(min_signal_to_noise) or min_signal_to_noise < 0:
        raise ToolError("min_signal_to_noise must be finite and nonnegative.")
    if not kg.PY_KINETICS.fittings_names:
        raise ToolError("No fitting datasets are available. Run initiate_fitting_datasets first.")

    return [
        {
            "Dataset": name,
            **_dataset_rmse(
                kg.PY_KINETICS.fittings[name],
                threshold_percent,
                min_response,
                fail_threshold_percent,
                min_signal_to_noise,
            ),
        }
        for name in kg.PY_KINETICS.fittings_names
    ]
