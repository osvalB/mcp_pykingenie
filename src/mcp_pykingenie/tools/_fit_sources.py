"""Track which experiment sensors contributed to each generated surface dataset."""

from contextlib import contextmanager


def record_sources(analysis, table):
    """Keep source names on the fitter so a new selection replaces its dependencies."""
    used = table["Select"]
    if "Cycle_ID" in table:
        # An explicit cycle can also depend on omitted injections on another
        # sensor. Inferred cycles are already confined to the selected sensor.
        linked = table.groupby(["SampleID", "Experiment", "Cycle_ID"], sort=False, dropna=False)["Select"].transform(
            "any"
        )
        used = used | (table["Cycle_ID"].notna() & linked)
    for name, rows in table.loc[used].groupby("SampleID", sort=False):
        analysis.fittings[name]._mcp_sources = frozenset(zip(rows["Experiment"], rows["Sensor"], strict=True))


def invalidate_fits(analysis, experiments, sensors=None):
    """Discard entire dependent fits, including their saved results and QC."""
    removed = [
        name
        for name, fit in analysis.fittings.items()
        if any(
            exp in experiments and (sensors is None or sensor in sensors)
            for exp, sensor in getattr(fit, "_mcp_sources", ())
        )
    ]
    if removed:
        for name in removed:
            del analysis.fittings[name]
            analysis.postfit_qc_results.pop(name, None)
        analysis.fittings_names = list(analysis.fittings)
        if hasattr(analysis, "fit_params_kinetics_all"):
            analysis.get_fitting_results()
    return removed


def cleared_message(removed):
    """Name the datasets an agent may need to regenerate after an edit."""
    return f" Fitting datasets were cleared ({', '.join(removed)})." if removed else ""


@contextmanager
def sensor_edits(analysis, name, inplace):
    """Identify original sensors actually edited by a PyKinGenie preprocessing call."""
    experiment = analysis.experiments[name]
    removed = []
    if not inplace or not analysis.fittings:
        yield experiment, removed
        return

    # PyKinGenie 1.1 replaces individual step arrays, sometimes renaming the
    # sensor too. Keep references only. Skipped sensors retain all their steps.
    before = {sensor: tuple(steps) for sensor, steps in zip(experiment.sensor_names, experiment.ys, strict=True)}
    try:
        yield experiment, removed
    finally:
        after = dict(zip(experiment.sensor_names, experiment.ys, strict=True))
        changed = {
            sensor
            for sensor, steps in before.items()
            if sensor not in after
            or len(steps) != len(after[sensor])
            or any(old is not new for old, new in zip(steps, after[sensor], strict=True))
        }
        if changed:
            removed.extend(invalidate_fits(analysis, {name}, changed))
