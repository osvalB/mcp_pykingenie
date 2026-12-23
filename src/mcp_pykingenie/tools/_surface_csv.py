"""Write surface sensorgrams in the format read by PyKinGenie's KinGenieCsv."""

import re
from contextlib import ExitStack
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any

from mcp.server.mcpserver.exceptions import ToolError
from pykingenie import surface_csv_tables, write_surface_csv

from mcp_pykingenie.mcp import mcp

from . import _pykingenie as kg


@mcp.tool()
def export_kingenie_surface_csv(
    export_type: str = "raw", dataset: str | None = None, split_series: bool = False
) -> list[dict[str, Any]]:
    """Save sensorgrams that PyKinGenie can load again with ``import_binding_data``.

    By default, one file per dataset preserves joint fits, capacity groups,
    sample IDs, timing, restarts, trim time and baseline references. Reload
    prepared measurements without repeating preprocessing. Keep the first
    row's KineticsFitter_options and reuse any custom fit settings.

    Parameters
    ----------
    export_type : str
        ``raw`` for prepared measurements or ``fit`` / ``fitted`` for kinetic
        curves with predictions for both phases.
    dataset : str, optional
        Exact fitting dataset name. Defaults to all available for this export.
    split_series : bool
        Write uninterrupted series separately for legacy readers. Fitting
        the pieces independently can change the shared parameter estimates.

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
            try:
                records = surface_csv_tables(analysis.fittings[name], export_type, split_series=split_series)
            except ValueError as exc:
                raise ToolError(f"{name}: {exc}") from exc
            for record in records:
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
                    write_surface_csv(record["table"], stream)
                files.append(
                    {"dataset": name, "path": str(path), "traces": record["traces"], "warnings": record["warnings"]}
                )
        cleanup.pop_all()
    return files
