"""Write surface sensorgrams in the format read by PyKinGenie's KinGenieCsv."""

import json
import re
from contextlib import ExitStack
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any

from mcp.server.mcpserver.exceptions import ToolError

from mcp_pykingenie.mcp import mcp

from . import _pykingenie as kg

CONCENTRATION = "Analyte_concentration_micromolar_constant"


def _series(fit):
    """Group independent traces together and split linked traces at restarts."""
    independent = []
    linked = []
    previous = None
    for i in range(len(fit.lig_conc_lst)):
        cycle = fit.cycle_id[i] if fit.cycle_id is not None else None
        if cycle is None:
            independent.append(i + 1)
        else:
            if cycle != previous or i in fit.initial_state_traces:
                linked.append([])
            linked[-1].append(i + 1)
        previous = cycle
    if independent:
        yield independent, False
    for traces in linked:
        yield traces, True


def _timing_options(fit, traces):
    """Keep recorded phase boundaries that the standard CSV reader cannot infer."""
    indices = [trace - 1 for trace in traces]
    options = {}
    if fit.trim_time:
        options["trim_time"] = fit.trim_time
    if indices[0] in fit.initial_state_traces:
        options["initial_state_traces"] = [0]
    if fit.association_delays is not None:
        delays = [fit.association_delays[i] for i in indices]
        if any(delays):
            options["association_delays"] = delays
    if fit.phase_switches is not None:
        switches = [fit.phase_switches[i] for i in indices]
        if any(switches):
            options["phase_switches"] = switches
    if fit.cycle_transitions is not None:
        transitions = [None] + [fit.cycle_transitions[i] for i in indices[1:]]
        # KinGenieCsv assigns the entire gap to dissociation by default.
        if any(pair and pair[1] for pair in transitions):
            options["cycle_transitions"] = transitions
    return options


def _csv_tables(name, fit, export_type):
    """Adapt PyKinGenie's ordered phase export to the surface CSV reader."""
    frame = fit.create_export_df(type=export_type)
    phases = frame.groupby("Trace")["Type"].nunique()
    if len(phases) != len(fit.lig_conc_lst) or (phases != 2).any():
        raise ToolError(
            f"{name} needs both association and dissociation for every trace. Export raw data or fit both phases."
        )
    frame = frame.rename(columns={"Analyte_concentration_micromolar": CONCENTRATION})
    frame["Smax_ID"] = frame["Trace"].map(dict(enumerate(fit.smax_id, 1)))
    # The reader groups by Smax. A categorical label avoids inventing a
    # measured capacity for raw traces or changing groups after a fit.
    frame["Smax"] = "group_" + frame["Smax_ID"].astype(str)
    columns = ["Time", "Signal", "Smax", CONCENTRATION, "Injection_concentration_micromolar", "Trace", "Smax_ID"]
    for traces, linked in _series(fit):
        table = frame.loc[frame["Trace"].isin(traces), columns].copy()
        warnings = []
        if linked:
            # Cycle in KinGenieCsv numbers injections within one series.
            table["Cycle"] = table["Trace"] - traces[0] + 1
            if table["Smax"].nunique() > 1:
                table["Smax"] = "linked"
                warnings.append("This series shares one CSV sensor. Original capacity groups are in Smax_ID.")
            if traces[0] - 1 in fit.initial_state_traces:
                warnings.append(
                    "This series starts after an omitted injection. The CSV reader cannot restore "
                    "the fitted starting occupancy or the earlier injection history."
                )
        timing = _timing_options(fit, traces)
        if timing:
            # One optional JSON cell per file, readable with standard PyKinGenie
            # constructor arguments. KinGenieCsv ignores unrecognized columns.
            table["KineticsFitter_options"] = ""
            table.at[table.index[0], "KineticsFitter_options"] = json.dumps(timing, allow_nan=False)
            warnings.append(
                "The standard reader ignores KineticsFitter_options in the first row. "
                "Use these options to restore timing and starting-state settings when refitting."
            )
        yield table, traces, warnings


@mcp.tool()
def export_kingenie_surface_csv(export_type: str = "raw", dataset: str | None = None) -> list[dict[str, Any]]:
    """Save sensorgrams that PyKinGenie can load again with ``import_binding_data``.

    Files are saved under the current data directory. Each dataset's independent
    injections go into one file. Each uninterrupted single-cycle series gets
    its own file. Only selected traces are exported. The CSV stores sensorgrams
    and dose groups, without fitted parameters, QC or instrument metadata.
    If present, the first row's ``KineticsFitter_options`` contains JSON timing
    and restart settings for refitting. The standard CSV reader ignores it.

    Parameters
    ----------
    export_type : str
        ``raw`` for prepared measurements or ``fit`` / ``fitted`` for kinetic
        curves with predictions for both phases.
    dataset : str, optional
        Exact fitting dataset name. Defaults to all available for this export.

    Returns
    -------
    list of dict
        Dataset, absolute path, one-based trace numbers and warnings for each
        file. Pass each path separately to ``import_binding_data``.
    """
    if export_type not in {"raw", "fit", "fitted"}:
        raise ToolError("export_type must be 'raw', 'fit', or 'fitted'.")
    analysis = kg.PY_KINETICS
    if dataset is not None and dataset not in analysis.fittings:
        raise ToolError(f"Unknown fitting dataset {dataset!r}.")
    names = [dataset] if dataset is not None else analysis.fittings_names
    if not names:
        raise ToolError("Run initiate_fitting_datasets before exporting sensorgrams.")
    if export_type != "raw":
        analysis = kg.family_view(analysis, "kinetics", fitted_only=True, names=names)
        names = analysis.fittings_names
        if not names:
            raise ToolError("Call run_kinetics_fitting before exporting fitted sensorgrams.")

    files = []
    with ExitStack() as cleanup:
        for name in names:
            stem = re.sub(r"[^A-Za-z0-9_-]+", "_", name).strip("_")[:60] or "dataset"
            for table, traces, warnings in _csv_tables(name, analysis.fittings[name], export_type):
                with NamedTemporaryFile(
                    mode="w",
                    encoding="utf-8",
                    newline="",
                    dir=kg.DATA_DIR,
                    prefix=f"{stem}_{export_type}_",
                    suffix=".csv",
                    delete=False,
                ) as stream:
                    path = Path(stream.name).resolve()
                    cleanup.callback(path.unlink, missing_ok=True)
                    # Octet clocks can be float32. Keep their precise values
                    # when PyKinGenie reads the CSV into float64 arrays.
                    table.to_csv(stream, index=False, float_format="%.17g")
                files.append({"dataset": name, "path": str(path), "traces": traces, "warnings": warnings})
        cleanup.pop_all()
    return files
