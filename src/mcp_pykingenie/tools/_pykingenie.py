from mcp_pykingenie.mcp import mcp

import os
import json
import math
import warnings
from collections import Counter
from copy import copy
from decimal import Decimal

import pandas as pd
import numpy as np

from ..server import PY_KINETICS, DATA_DIR, EXAMPLE_DATA_DIR
from ._fit_sources import cleared_message, invalidate_fits, record_sources, sensor_edits

from ._fit_state import family_view, publish_preparation
from ._kd_grids import KdGrid, validate_grids
from . import _qc, _uncertainty
from datetime import datetime
from typing import Any, Literal

from mcp.server.mcpserver.exceptions import ToolError

import pykingenie


STEADY_STATE_FITTING_MODELS = {"one_to_one", "two_to_one", "two_to_one_heterogeneous_ligand"}

KINETIC_FITTING_MODEL_REGIONS = {
    "one_to_one": {
        "association_dissociation",
        "association",
        "dissociation",
    },
    "one_to_one_mtl": {"association_dissociation"},
    "one_to_one_if": {"association_dissociation"},
    "two_to_one": {"association_dissociation"},
    "two_to_one_heterogeneous_ligand": {"association_dissociation"},
    "bivalent_analyte": {"association_dissociation"},
}

CORRELATION_KINDS = {"kinetics", "steady_state"}

_DOSE_COLUMN = "[Analyte] (μM)"
_TO_MICROMOLAR = {
    "M": 1_000_000,
    "mM": 1000,
    "μM": 1,
    "µM": 1,
    "uM": 1,
    "nM": Decimal("0.001"),
    "pM": Decimal("0.000001"),
}
_DOSE_UNITS = {f"[Analyte] ({unit})": unit for unit in _TO_MICROMOLAR}
_DOSE_REQUIREMENT = (
    "Provide one finite, nonnegative analyte concentration in a single [Analyte] (unit) column. "
    "Use M, mM, μM, µM, uM, nM or pM. The value must be representable in μM."
)


def _normalize_dose(row: dict[str, Any]) -> str | None:
    """Normalize a copied row before pandas combines differently labeled columns."""
    keys = [key for key in row if "[Analyte]" in key]
    if len(keys) != 1:
        return None
    key = keys[0]
    unit = _DOSE_UNITS.get(key.strip())
    value = row[key]
    if unit is None or type(value) not in (int, float) or value < 0:
        return None
    # QC counts distinct doses. Scale in decimal so that 0.00013 mM and
    # 0.13 μM produce exactly the same floating-point concentration.
    try:
        dose = float(Decimal(str(value)) * _TO_MICROMOLAR[unit])
    except (ValueError, OverflowError):
        return None
    # Underflow must never turn a positive injection into a zero-dose reference.
    if not math.isfinite(dose) or (value > 0 and dose == 0):
        return None
    del row[key]
    row[_DOSE_COLUMN] = dose
    return unit


def resolve_experiment_name(experiment_id: str) -> str | None:
    """
    Resolve a PyKinGenie experiment name from a name or 1-based index.

    Parameters
    ----------
    experiment_id : str
        Experiment name or 1-based index in ``PY_KINETICS.experiment_names``.

    Returns
    -------
    str or None
        The resolved experiment name, or None when the selector is invalid.
    """
    if experiment_id in PY_KINETICS.experiment_names:
        return experiment_id

    try:
        index = int(experiment_id) - 1
    except ValueError:
        return None
    # Negative indices would silently select from the end of the list.
    if 0 <= index < len(PY_KINETICS.experiment_names):
        return PY_KINETICS.experiment_names[index]
    return None


_LOCATION_DEFAULTS = {"Replicate": 1, "Analyte_location": 0, "Loading_location": 0}


def _validate_locations(row, columns, prefix):
    """Use PyKinGenie's defaults only for columns omitted from the selection."""
    for key, minimum in _LOCATION_DEFAULTS.items():
        if key not in row:
            if key in columns:
                raise ValueError(f"{prefix}: {key} is missing from this row.")
            row[key] = minimum
        if type(row[key]) is not int or row[key] < minimum:
            raise ValueError(f"{prefix}: {key} must be an integer of at least {minimum}.")


def _sample_id(row):
    sample = row.get("SampleID")
    return sample if isinstance(sample, str) and sample.strip() else None


def _acquisition_key(name, row):
    """Identify a recorded series independently of the user-supplied cycle ID."""
    find_start = getattr(PY_KINETICS.experiments[name], "_association_cycle_start", None)
    if find_start is None:
        return None
    start = find_start(row["Loading_location"], row["Analyte_location"], row["Replicate"])
    return (name, row["Sensor"], start) if start is not None else None


def _index_selected_cycle(selected, row):
    """Keep explicit links and physical acquisitions for checking incomplete history."""
    name = row["Experiment"]
    sample = row["SampleID"]
    cycle = row.get("Cycle_ID")
    acquisition = _acquisition_key(name, row)
    # Index both the named sample and an unnamed lookup for checking missing
    # SampleIDs. Keep the declared IDs so incomplete rows can be rejected.
    for owner in (sample, None):
        if cycle is not None:
            explicit = selected.setdefault((owner, cycle), {})
            explicit.setdefault((name, cycle), set()).add((sample, cycle))
        if acquisition is not None:
            recorded = selected.setdefault((owner, None), {})
            recorded.setdefault(acquisition, set()).add((sample, cycle))


def _resolve_excluded_step(row, prefix, valid_dose, selected, columns) -> int | None:
    """Resolve a verified history row to its step, or skip unrelated cycles."""
    sample, cycle_id = _sample_id(row), row.get("Cycle_ID")
    cycles = selected.get((sample, cycle_id))
    if not cycles:
        return None

    experiments = PY_KINETICS.experiments
    name = row.get("Experiment")
    known = isinstance(name, str) and bool(name.strip()) and name in experiments
    if known and not any(cycle[0] == name for cycle in cycles):
        return None

    prefix = f"{prefix}: excluded injection in a selected cycle"
    sensor = row.get("Sensor")
    if not isinstance(sensor, str) or not sensor.strip():
        raise ValueError(f"{prefix}: Sensor must not be empty.")
    # Explicit IDs link sensors. An inferred cycle cannot cross a sensor or
    # experiment boundary, even when another sensor has the same step numbers.
    if cycle_id is None and not any(
        cycle[1] == sensor and (not known or cycle[0] == name) for cycle in cycles
    ):
        return None

    supplied = _LOCATION_DEFAULTS.keys() & row.keys()
    _validate_locations(row, columns, prefix)
    names = [name] if known else PY_KINETICS.experiment_names
    candidates = [n for n in names if sensor in experiments[n].sensor_names]
    if not candidates:
        raise ValueError(f"{prefix}: Sensor {sensor!r} was not found in the specified experiment.")

    # Validate the acquisition itself. Excluded steps can lack signal readings.
    matches = {}
    for candidate in candidates:
        try:
            matches[candidate] = experiments[candidate]._association_step_index(
                row["Loading_location"], row["Analyte_location"], row["Replicate"]
            )
        except (IndexError, KeyError, ValueError):
            continue
    if not matches:
        raise ValueError(
            f"{prefix}: no association step on Sensor {sensor!r} matches "
            f"Analyte_location={row['Analyte_location']}, Loading_location={row['Loading_location']}, "
            f"Replicate={row['Replicate']}."
        )
    linked = set()
    for candidate in matches:
        key = (candidate, cycle_id) if cycle_id is not None else _acquisition_key(candidate, row)
        linked.update(cycles.get(key, ()))
    if not linked:
        return None  # A different acquisition on the same sensor.
    if sample is None:
        samples = ", ".join(sorted({owner for owner, _ in linked}))
        raise ValueError(f"{prefix}: SampleID must be a nonempty string. This injection could belong to {samples}.")
    if cycle_id is None and any(cycle is not None for _, cycle in linked):
        raise ValueError(f"{prefix}: Cycle_ID is required because this acquisition uses explicit cycle IDs.")
    if len(matches) != 1 or ("Experiment" in row and not known):
        raise ValueError(f"{prefix}. Set Experiment to the name of a loaded experiment.")
    # An optional column supplied only on a relevant exclusion is still
    # required on the selected traces. Unrelated rows cannot introduce it.
    missing = supplied - columns
    if missing:
        raise ValueError(f"{prefix}: {min(missing)} is missing from the selected traces.")
    if not valid_dose:
        raise ValueError(f"{prefix}. {_DOSE_REQUIREMENT} Use zero only for a known reference.")
    row["Experiment"], step = next(iter(matches.items()))
    return step


def _check_measurement(row, index, step, measurement_rows):
    """Index selected steps first, then check retained history against them."""
    # A zero location is a wildcard. Different selectors can resolve to the same step.
    key = (row["SampleID"], row["Experiment"], row["Sensor"], step)
    if key in measurement_rows:
        first, second = sorted((measurement_rows[key], index))
        conflict = "" if row["Select"] else " with conflicting selections (selected and excluded)"
        raise ValueError(
            f"Sample rows {first} and {second} for {row['SampleID']!r} refer to the same "
            f"measurement in experiment {row['Experiment']!r} on sensor {row['Sensor']!r}{conflict}. "
            "Remove the duplicate or assign it to a different SampleID."
        )
    if row["Select"]:
        measurement_rows[key] = index


def _include_sample_row(row, requested):
    """Keep unidentified exclusions until their acquisition can be checked."""
    if not isinstance(row, dict):
        return False
    sample = _sample_id(row)
    if sample is not None:
        return sample in requested
    if row.get("Select") is False:
        return True
    # Even a selected zero-dose reference contributes only to cycle history.
    probe = row.copy()
    return row.get("Select") is True and _normalize_dose(probe) is not None and probe[_DOSE_COLUMN] == 0


def prepare_sample_rows(
    sample_info: list[Any], datasets: list[str] | None = None, *, conversions: Counter | None = None
) -> list[dict[str, Any]]:
    """
    Validate the selection and preserve injection history for PyKinGenie.

    Only selected positive doses need complete traces. PyKinGenie uses the
    remaining rows to identify cycle starts and gaps in the selected traces.

    Parameters
    ----------
    sample_info : list
        Records from ``obtain_sample_info_table``, possibly edited.
    datasets : list of str, optional
        Sample IDs to regenerate, including their omitted injection rows.
    conversions : Counter, optional
        Count rescaled input rows by sample and source unit for the preparation message.

    Returns
    -------
    list of dict
        Injection records with resolved experiment names and selection flags.

    Raises
    ------
    ValueError
        If a row is invalid, matches no or several experiments, or no row is
        selected.
    """
    if not isinstance(sample_info, list) or not sample_info:
        raise ValueError("Provide sample metadata with at least one selected, positive-concentration trace.")

    # Keep the one-based positions from the supplied table, including when
    # excluded injections are checked after the selected rows.
    numbered_rows = list(enumerate(sample_info, 1))
    if datasets is not None:
        if not isinstance(datasets, list) or not datasets or any(not isinstance(name, str) or not name.strip() for name in datasets):
            raise ValueError("Specify at least one nonempty dataset name or omit datasets to replace all.")
        requested = set(datasets)
        # Filter by sample before validating traces. An unrelated, edited
        # sensor can be absent, and unselected injections still carry history.
        numbered_rows = [(index, row) for index, row in numbered_rows if _include_sample_row(row, requested)]

    normalized = []
    columns = set()
    for index, original in numbered_rows:
        prefix = f"Sample row {index}"
        sample_id = _sample_id(original) if isinstance(original, dict) else None
        if sample_id is not None:
            prefix += f" ({sample_id})"
        if not isinstance(original, dict) or type(original.get("Select")) is not bool:
            raise ValueError(f"{prefix}: Select must be true or false.")
        row = original.copy()
        cycle = row.get("Cycle_ID")
        if "Cycle_ID" in row and (pd.isna(cycle) or (isinstance(cycle, str) and not cycle.strip())):
            row["Cycle_ID"] = None
        unit = _normalize_dose(row)
        if row["Select"] and unit is None:
            raise ValueError(f"{prefix}: {_DOSE_REQUIREMENT}")
        row["Select"] = row["Select"] and row[_DOSE_COLUMN] > 0
        if conversions is not None and unit is not None and _TO_MICROMOLAR[unit] != 1:
            sample = row.get("SampleID")
            if isinstance(sample, str):
                conversions[sample, unit] += 1

        normalized.append((index, prefix, row, unit is not None))
        if row["Select"]:
            columns.update(row)

    measurement_rows = {}
    selected = {}
    for index, prefix, row, _ in normalized:
        if not row["Select"]:
            continue

        for key in ("Sensor", "SampleID"):
            if not isinstance(row.get(key), str) or not row[key].strip():
                raise ValueError(f"{prefix}: {key} must not be empty.")

        if type(row.get("Smax_ID")) is not int or row["Smax_ID"] < 0:
            raise ValueError(f"{prefix}: Smax_ID must be an integer of at least 0.")
        _validate_locations(row, columns, prefix)

        names = PY_KINETICS.experiment_names
        if "Experiment" in row:
            if row["Experiment"] not in names:
                raise ValueError(f"{prefix}: experiment {row['Experiment']!r} is not loaded.")
            names = [row["Experiment"]]

        candidates = []
        for name in names:
            experiment = PY_KINETICS.experiments[name]
            try:
                available = all(len(experiment.get_step_xy(
                    row["Sensor"], row["Loading_location"], row["Analyte_location"],
                    step_type=phase, replicate=row["Replicate"], type=axis,
                )) for phase in ("ASSOC", "DISASSOC") for axis in ("x", "y"))
            except (ValueError, IndexError, KeyError, TypeError):
                available = False
            if available:
                candidates.append(name)

        if not candidates:
            raise ValueError(f"{prefix}: no loaded experiment contains sensor {row['Sensor']!r}, analyte location "
                             f"{row['Analyte_location']}, loading location {row['Loading_location']}, replicate "
                             f"{row['Replicate']} with association and dissociation data.")
        if len(candidates) > 1:
            raise ValueError(f"{prefix}: the trace matches several experiments ({', '.join(candidates)}). "
                             "Set Experiment in the sample metadata.")
        row["Experiment"] = candidates[0]

        experiment = PY_KINETICS.experiments[row["Experiment"]]
        step = experiment._association_step_index(row["Loading_location"], row["Analyte_location"], row["Replicate"])
        _check_measurement(row, index, step, measurement_rows)
        _index_selected_cycle(selected, row)

    if datasets is not None:
        missing = requested - {row["SampleID"] for _, _, row, _ in normalized if row["Select"]}
        if missing:
            raise ValueError(f"No selected positive-concentration trace for datasets: {', '.join(sorted(missing))}.")
    if not measurement_rows:
        raise ValueError("Select at least one trace with a positive analyte concentration.")
    # Earlier omissions can depend on later selections. Preserve input order.
    rows = []
    for index, prefix, row, valid_dose in normalized:
        if not row["Select"]:
            step = _resolve_excluded_step(row, prefix, valid_dose, selected, columns)
            if step is None:
                continue
            _check_measurement(row, index, step, measurement_rows)
        rows.append(row)
    return rows


def current_hour_min_sec():
    """
    Get the current time in HH-MM-SS format.

    Returns
    -------
    str
        Current time as a string.
    """
    now = datetime.now()
    return now.strftime('%H-%M-%S')


# To be called by mcp tools import_octet_experiment and load_octet_example
def import_octet_experiment_base(folder: str = '.', exp_name: str = 'Experiment') -> str:
    """
    Import Octet BLI data into the shared PyKinGenie analyzer.

    The folder is read with :class:`pykingenie.OctetExperiment`. PyKinGenie
    parses the ``.frd`` sensor traces and sample plate metadata, then the
    resulting experiment is registered in ``PY_KINETICS``.

    Parameters
    ----------
    folder : str
        Absolute path or ``DATA_DIR``-relative folder containing Octet files.
    exp_name : str
        Name used when storing the experiment in the analyzer.

    Returns
    -------
    str
        Confirmation message naming the imported folder.
    """

    # Find if full path is provided or just the folder name
    if os.path.isabs(folder):
        folder_path = folder
    else:
        folder_path = os.path.join(DATA_DIR, folder)

    octet = pykingenie.OctetExperiment()

    files = sorted(os.listdir(folder_path))
    files = [os.path.join(folder_path, f) for f in files]

    octet.read_sensor_data(files)
    octet.read_sample_plate_info(files)

    PY_KINETICS.add_experiment(octet, exp_name)
    removed = invalidate_fits(PY_KINETICS, {exp_name})

    return f"Octet experiment added from {folder}." + cleared_message(removed)


@mcp.tool()
def print_data_dir() -> str:
    """
    Print the path to the data directory, where the generated files will be stored.

    Returns
    -------
    str
        The path to the data directory.
    """
    return f"{DATA_DIR}"


@mcp.tool()
def list_files_in_folder(folder: str = '') -> list[str]:
    """
    List all files in the selected folder.

    Parameters
    ----------
    folder : str
        The folder to list files from.

    Returns
    -------
    list
        A list of file names in the data directory.
    """

    if not folder:
        raise FileNotFoundError("No folder provided. Please specify a folder.")

    try:
        files = os.listdir(folder)
    except OSError as exc:
        raise FileNotFoundError(
            f"The folder '{folder}' does not exist or is not accessible."
        ) from exc

    return [x for x in files if os.path.isfile(os.path.join(folder, x))]


@mcp.tool()
def import_kingenie_surface_csv(csv: str, exp_name: str = 'Experiment') -> str:
    """
    Import a KinGenie surface-simulation CSV into the analyzer.

    The CSV is parsed with :class:`pykingenie.KinGenieCsv`. It should contain
    exported surface-simulation columns such as ``Time``, ``Signal``, ``Smax``,
    and ``Analyte_concentration_micromolar_constant``; a ``Cycle`` column is
    supported for single-cycle data. If ``exp_name`` already exists, a numeric
    suffix is appended before storing the experiment in ``PY_KINETICS``.

    Parameters
    ----------
    csv : str
        Absolute path or ``DATA_DIR``-relative path to the simulation CSV file.
    exp_name : str
        Requested experiment name in the analyzer.

    Returns
    -------
    str
        Confirmation message naming the imported CSV path.
    """
    exp = pykingenie.KinGenieCsv()

    # Find if full path is provided or just the file name
    if os.path.isabs(csv):
        csv_path = csv
    else:
        # If not absolute, assume it's in the DATA_DIR
        csv_path = os.path.join(DATA_DIR, csv)

    exp.read_csv(csv_path)

    if exp_name in PY_KINETICS.experiment_names:
        exp_name = exp_name + str(len(PY_KINETICS.experiment_names))

    PY_KINETICS.add_experiment(exp, exp_name)
    removed = invalidate_fits(PY_KINETICS, {exp_name})

    return f"Experiment added from {csv}." + cleared_message(removed)


def resolve_data_path(path: str) -> str:
    """Return ``path`` unchanged if absolute, else joined to ``DATA_DIR``."""
    path = os.path.expanduser(path)
    return path if os.path.isabs(path) else os.path.join(DATA_DIR, path)


def file_format(path: str) -> str:
    """Return the PyKinGenie format of one file (``.fmf`` plate files included)."""
    if path.lower().endswith(".fmf"):
        return "octet_fmf"
    return pykingenie.detect_file_format(path)


def expand_paths(paths: str | list[str]) -> list[tuple[str, str]]:
    """
    Turn files and folders into ``(file, format)`` pairs.

    Files are kept as given. Folders are expanded to their visible files, and
    files of unknown format (images, logs, ...) inside them are left out.
    """
    if isinstance(paths, str):
        paths = [paths]
    pairs = []
    for path in paths:
        path = resolve_data_path(path)
        if os.path.isdir(path):
            for name in sorted(os.listdir(path)):
                file = os.path.join(path, name)
                if name.startswith(".") or not os.path.isfile(file):
                    continue
                kind = file_format(file)
                if kind != "unknown":
                    pairs.append((file, kind))
        elif os.path.isfile(path):
            pairs.append((path, file_format(path)))
        else:
            raise ToolError(f"'{path}' is not a file or folder.")
    return pairs


@mcp.tool()
def detect_data_format(paths: list[str] | str) -> list[dict[str, str]]:
    """
    Report the binding-data format of each file, without importing anything.

    Call this before ``import_binding_data`` on unfamiliar files, to know which
    import settings are needed. Formats: ``octet_frd``/``octet_fmf`` (Octet
    BLI), ``gator_zip``/``gator_steps``/``gator_settings``/``gator_csv``
    (Gator BLI), ``biacore_blr`` (Biacore result file), ``spr_text``
    (paired ``_X``/``_Y`` column SPR export, e.g. Biacore or Reichert text),
    ``carterra_csv`` (Carterra ``Label, X1, Y1, ...`` export),
    ``surface_csv_steps``/``surface_csv_traces`` (generic steps table plus
    traces table), ``kingenie_surface``/``kingenie_solution`` (KinGenie CSV),
    or ``unknown``.

    Parameters
    ----------
    paths : list[str] | str
        Files or folders, absolute or relative to the data directory. Folders
        list only their files of a known format.

    Returns
    -------
    list of dict
        One ``{"file", "format"}`` record per file.
    """
    return [{"file": file, "format": kind} for file, kind in expand_paths(paths)]


@mcp.tool()
def read_info_sheet(path: str) -> list[dict[str, Any]]:
    """
    Read an info sheet (``.xlsx``, CSV or TSV).

    The sheet describes SPR runs: baseline, association and dissociation
    durations, analyte, ligand and molar concentrations, one row per sensor
    position. Pass its path as ``info_sheet`` to ``import_binding_data`` (and
    ``info_sheet_row`` when rows differ) to fill the timing and concentrations
    that SPR text and Carterra exports lack. ``Association_skip_s`` is a good
    ``trim_time`` for ``initiate_fitting_datasets``.

    Parameters
    ----------
    path : str
        Absolute path or data-directory-relative path of the sheet.

    Returns
    -------
    list of dict
        One record per row; times in seconds and concentrations in µM.
    """
    try:
        table = pykingenie.read_info_sheet(resolve_data_path(path))
    except (OSError, ValueError) as exc:
        raise ToolError(str(exc)) from None
    return json.loads(table.to_json(orient="records", double_precision=15))


@mcp.tool()
def import_binding_data(
    paths: list[str] | str,
    exp_name: str | None = None,
    association_start: float | list[float] | dict[str, float] | None = None,
    association_end: float | list[float] | dict[str, float] | None = None,
    concentrations: list[float] | dict[str, float | list[float]] | None = None,
    concentration_unit: str | None = None,
    sample_id: str | list[str] | dict[str, str] | None = None,
    time_unit: str | None = None,
    single_cycle: bool | None = None,
    cycle_duration: float | None = None,
    top_concentration: float | None = None,
    dilution_factor: float | None = None,
    highest_last: bool | None = None,
    info_sheet: str | None = None,
    info_sheet_row: int | None = None,
) -> str:
    """
    Import one surface-based binding experiment, detecting its file format.

    Supports Octet (folder of ``.frd`` files), Gator (folder or ``.zip``),
    Biacore result files (``.blr``), paired-column SPR text exports, Carterra
    CSV exports, a generic steps file plus traces file, and KinGenie CSVs. Use
    ``detect_data_format`` first if unsure. All files must belong to one
    experiment; folders are reduced to their files of a known format.

    Octet, Gator, Biacore and KinGenie files carry their own timing and
    concentrations: pass only ``paths`` and ``exp_name``. The other formats need
    settings the files lack, given here or through ``info_sheet``:

    - SPR text and Carterra: ``association_end`` (and ``association_start`` if
      not 0 s), in seconds on the exported time axis; ``concentrations`` (one
      per curve) and ``sample_id`` to fit. Carterra dilution series can use
      ``top_concentration`` and ``dilution_factor`` instead of
      ``concentrations``. Single-cycle data: ``single_cycle=True`` with one
      start, end and concentration per injection (and ``cycle_duration`` for
      Carterra).
    - Generic steps + traces files: optional ``concentrations`` (one per
      association step, or a sensor -> list mapping) and ``sample_id``.

    Missing concentrations import as NaN with a warning; they can be filled
    later by editing the table from ``obtain_sample_info_table``. Reference
    subtraction and alignment are not done on import.

    Parameters
    ----------
    paths : list[str] | str
        Files and/or folders, absolute or relative to the data directory.
    exp_name : str, optional
        Experiment name. By default the run or file name, numbered if taken.
        An existing experiment with this exact name is replaced.
    association_start, association_end : float, list or dict, optional
        Injection boundaries in seconds: one value for all curves, a list with
        one per curve (or per injection when single-cycle), or curve -> value.
    concentrations : list or dict, optional
        Analyte concentrations, in µM unless ``concentration_unit`` is set.
    concentration_unit : str, optional
        ``'M'``, ``'mM'``, ``'uM'``, ``'nM'`` or ``'pM'``.
    sample_id : str, list or dict, optional
        Analyte name(s); curves with the same name are fitted together.
    time_unit : str, optional
        ``'s'`` (default) or ``'min'``, the time unit of the file.
    single_cycle : bool, optional
        Each curve holds several injections without regeneration.
    cycle_duration : float, optional
        Carterra single-cycle only: seconds between injection starts.
    top_concentration, dilution_factor : float, optional
        Carterra only: dilution series instead of ``concentrations``.
    highest_last : bool, optional
        Carterra dilution series: the last row has the highest concentration
        (default True).
    info_sheet : str, optional
        Info sheet supplying timing, concentrations and analyte (SPR text
        and Carterra). Explicit settings take precedence.
    info_sheet_row : int, optional
        0-based row of the info sheet to use when its rows differ.

    Returns
    -------
    str
        The experiment name and format, its sensors, steps and any warnings.
    """
    pairs = expand_paths(paths)
    if not pairs:
        raise ToolError("No files of a known binding-data format were found.")

    options = {
        "association_start": association_start,
        "association_end": association_end,
        "concentrations": concentrations,
        "concentration_unit": concentration_unit,
        "sample_id": sample_id,
        "time_unit": time_unit,
        "single_cycle": single_cycle,
        "cycle_duration": cycle_duration,
        "top_concentration": top_concentration,
        "dilution_factor": dilution_factor,
        "highest_last": highest_last,
    }
    options = {key: value for key, value in options.items() if value is not None}
    if info_sheet is not None:
        info = resolve_data_path(info_sheet)
        if info_sheet_row is not None:
            try:
                info = pykingenie.read_info_sheet(info).iloc[info_sheet_row]
            except (OSError, ValueError, IndexError) as exc:
                raise ToolError(f"Info sheet: {exc}") from None
        options["info"] = info
    elif info_sheet_row is not None:
        raise ToolError("info_sheet_row requires info_sheet.")

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        try:
            experiment = PY_KINETICS.load([file for file, _ in pairs], name=exp_name, **options)
        except (TypeError, ValueError, KeyError, OSError) as exc:
            formats = ", ".join(sorted({kind for _, kind in pairs}))
            raise ToolError(f"Import failed ({formats}): {exc}") from None

    removed = invalidate_fits(PY_KINETICS, {experiment.name})
    formats = ", ".join(sorted({kind for _, kind in pairs}))
    lines = [
        f"Experiment '{experiment.name}' imported ({formats}) from {len(pairs)} file(s).",
        f"Sensors ({len(experiment.sensor_names)}): {', '.join(map(str, experiment.sensor_names))}.",
    ]
    steps = getattr(experiment, "df_steps", None)
    if steps is not None and "Type" in steps:
        lines.append("Step types: " + ", ".join(f"{k} x{v}" for k, v in steps["Type"].value_counts().items()) + ".")
    conc = getattr(experiment, "ligand_conc_df", None)
    if conc is not None:
        column = next((c for c in conc.columns if "Concentration" in c or "[Analyte]" in c), None)
        missing = int(conc[column].isna().sum()) if column else 0
        lines.append(f"Association traces: {len(conc)}" + (f", {missing} without concentration." if missing else "."))
    messages = list(dict.fromkeys(str(w.message) for w in caught))
    if messages:
        lines.append("Warnings:\n- " + "\n- ".join(messages))
    return "\n".join(lines) + cleared_message(removed)


@mcp.tool()
def import_octet_experiment(folder: str = '.', exp_name: str = 'Experiment') -> str:
    """
    Import an Octet experiment folder into the shared PyKinGenie analyzer.

    This wraps :class:`pykingenie.OctetExperiment`, loading sensor traces and
    sample plate metadata before adding the experiment to ``PY_KINETICS``.

    Parameters
    ----------
    folder : str
        Absolute path or ``DATA_DIR``-relative folder containing Octet files.
    exp_name : str
        Name used when storing the experiment in the analyzer.

    Returns
    -------
    str
        Confirmation message naming the imported folder.
    """

    return import_octet_experiment_base(folder, exp_name)


@mcp.tool()
def import_gator_experiment(folder: str = '.', exp_name: str = 'Experiment') -> str:
    """
    Import Gator BLI data into the shared PyKinGenie analyzer.

    Folder contents are parsed with :class:`pykingenie.GatorExperiment`, which
    reads experiment steps, settings, and sensor-channel CSV traces. If a zip
    file is provided, it is extracted under ``DATA_DIR`` and then read as a
    folder.

    Parameters
    ----------
    folder : str
        Absolute path or ``DATA_DIR``-relative folder or zip file containing
        ``Assay_#_Channel#.csv`` files plus ``Setting.ini`` and
        ``ExperimentStep.ini``.
    exp_name : str
        Name used when storing the experiment in the analyzer.

    Returns
    -------
    str
        Confirmation message naming the imported folder or zip stem.
    """

    # Find if full path is provided or just the folder name
    if os.path.isabs(folder):
        folder_path = folder
    else:
        folder_path = os.path.join(DATA_DIR, folder)

    # Check if we have a zip file or a folder, if we have a zip, extract it to a folder
    if folder_path.endswith('.zip'):
        import zipfile
        with zipfile.ZipFile(folder_path, 'r') as zip_ref:
            zip_ref.extractall(DATA_DIR)  # Extract to the data directory
            # Obtain the name of the zip file without the .zip extension
            # and use it as the folder name
            folder = os.path.splitext(os.path.basename(folder))[0]
            # Update the folder path to the extracted folder
            folder_path = os.path.join(DATA_DIR, folder)

    gator = pykingenie.GatorExperiment()

    files = sorted(os.listdir(folder_path))
    files = [os.path.join(folder_path, f) for f in files]

    gator.read_all_gator_data(files)

    PY_KINETICS.add_experiment(gator, exp_name)
    removed = invalidate_fits(PY_KINETICS, {exp_name})

    return f"Gator experiment added from {folder}." + cleared_message(removed)


@mcp.tool()
def load_octet_example() -> str:
    """
    Load the packaged Octet example into the shared analyzer.

    The bundled BLI example is imported through the same
    :class:`pykingenie.OctetExperiment` path as ``import_octet_experiment`` and
    stored as ``"Example Experiment"``.

    Returns
    -------
    str
        Confirmation message naming the packaged example folder.
    """
    example_folder_path = os.path.join(EXAMPLE_DATA_DIR, 'test_bli_folder')

    return import_octet_experiment_base(folder=example_folder_path, exp_name='Example Experiment')


@mcp.tool()
def get_legends_table() -> list[dict[str, Any]]:
    """
    Build a plotting legend table from PyKinGenie sensor metadata.

    Sensor names and unique sensor IDs are collected with
    ``PY_KINETICS.get_experiment_properties`` and converted with
    :func:`pykingenie.get_plotting_df`.

    Returns
    -------
    str
        JSON records for a DataFrame with ``Internal_ID``, ``Color``,
        ``Legend``, and ``Show`` columns.
    """

    labels = PY_KINETICS.get_experiment_properties('sensor_names')
    ids = PY_KINETICS.get_experiment_properties('sensor_names_unique')

    # Flatten the lists
    labels = [item for sublist in labels for item in sublist]
    ids = [item for sublist in ids for item in sublist]

    df = pykingenie.get_plotting_df(ids, labels)
    return df.to_dict(orient="records")


@mcp.tool()
def list_experiment_names() -> list[str]:
    """
    Get the names of all experiments in the pykinetics analyzer.

    Returns
    -------
    list
        A list of experiment names.
    """
    return PY_KINETICS.experiment_names


@mcp.tool()
def delete_experiment(experiment_ids: list[str] | str) -> str:
    """
    Remove loaded experiments from the analyzer, e.g. a wrong import.

    All selectors are checked before anything is removed. Only fitting datasets
    using a deleted experiment are cleared, including fits shared across experiments.

    Parameters
    ----------
    experiment_ids : list[str] | str
        Experiment names or 1-based indices, as in ``list_experiment_names``.

    Returns
    -------
    str
        The removed experiments and the ones still loaded.
    """
    if isinstance(experiment_ids, str):
        experiment_ids = [experiment_ids]
    if not experiment_ids:
        raise ToolError("Name at least one experiment to delete.")

    names = []
    for experiment_id in experiment_ids:
        name = resolve_experiment_name(str(experiment_id))
        if name is None:
            raise ToolError(f"Experiment '{experiment_id}' not found. Loaded: {PY_KINETICS.experiment_names}.")
        if name not in names:
            names.append(name)

    PY_KINETICS.delete_experiment(names)

    message = f"Deleted experiment(s): {', '.join(names)}."
    removed = invalidate_fits(PY_KINETICS, set(names))
    message += cleared_message(removed)
    remaining = PY_KINETICS.experiment_names
    return message + (f" Still loaded: {', '.join(remaining)}." if remaining else " No experiments are loaded.")


@mcp.tool()
def align_association(experiment_id: str = '1',
                      sensor_names: list[str] | None = None,
                      in_place: bool = True,
                      new_names: bool = False) -> str:
    """
    Align association phases for selected sensors in a PyKinGenie experiment.

    This calls ``SurfaceBasedExperiment.align_association``. PyKinGenie
    subtracts the signal before association from the selected traces and updates
    trace arrays, sensor names, and ligand metadata according to ``in_place`` and
    ``new_names``.

    Parameters
    ----------
    experiment_id : str
        The name of the experiment to align. If a number is provided, it will be
        used to select the experiment by its index.
    sensor_names : list
        Sensor names to align. If empty, all sensors in the experiment are used.
    in_place : bool
        If True, modifies the existing sensors; if False, creates new sensors.
    new_names : bool
        If True, uses new names for the aligned sensors.

    Returns
    -------
    str
        A confirmation message.
    """

    if experiment_id not in PY_KINETICS.experiment_names:
        try:
            experiment_name = PY_KINETICS.experiment_names[int(experiment_id) - 1]
        except (ValueError, IndexError):
            return f"Experiment with index {experiment_id} not found in kingenie."
    else:
        experiment_name = experiment_id

    # If no sensor names are provided, use all sensors in the experiment
    if not sensor_names:
        sensor_names = PY_KINETICS.experiments[experiment_name].sensor_names

    with sensor_edits(PY_KINETICS, experiment_name, in_place) as (experiment, removed):
        experiment.align_association(sensor_names, in_place, new_names)

    # Print the message with the experiment and sensor names
    return (f"Association phase aligned for experiment: {experiment_name} with sensors: {', '.join(sensor_names)}."
            + cleared_message(removed))


@mcp.tool()
def subtract_reference(experiment_id: str = '1', list_of_sensor_names: list[str] | None = None,
                       reference_sensor: str = '1', inplace: bool = True) -> str:
    """
    Subtract a reference sensor from selected PyKinGenie sensor traces.

    This calls ``SurfaceBasedExperiment.subtraction`` and updates trace arrays,
    sensor names, and ligand metadata. The reference sensor may be named
    directly or selected by 1-based sensor index.

    Parameters
    ----------
    experiment_id : str
        The name of the experiment to subtract the reference from.
        If a number is provided, it will be used to select the experiment by its index.
    list_of_sensor_names : list
        A list of sensor names to subtract the reference from.
        If no names are provided, all sensors except the reference will be used.
    reference_sensor : str
        The name of the reference sensor to subtract.
        If a number is provided, it will be used to select the sensor by its index.
    inplace : bool
        If True, modifies the existing sensors; if False, creates new sensors.

    Returns
    -------
    str
        A confirmation message.
    """

    if experiment_id not in PY_KINETICS.experiment_names:
        try:
            experiment_name = PY_KINETICS.experiment_names[int(experiment_id) - 1]
        except (ValueError, IndexError):
            return f"Experiment with index {experiment_id} not found in kingenie."
    else:
        experiment_name = experiment_id

    # If no sensor names are provided, use all sensors in the experiment, different from the reference sensor
    sensor_names = PY_KINETICS.experiments[experiment_name].sensor_names

    # If the reference sensor is not in the list of sensor names, try to select it by index
    if reference_sensor not in sensor_names:
        try:
            reference_sensor = sensor_names[int(reference_sensor) - 1]
        except (ValueError, IndexError):
            return f"Reference sensor '{reference_sensor}' not found in the list of sensors for experiment '{experiment_name}'."

    if not list_of_sensor_names:
        list_of_sensor_names = [s for s in sensor_names if s != reference_sensor]

    with sensor_edits(PY_KINETICS, experiment_name, inplace) as (experiment, removed):
        experiment.subtraction(list_of_sensor_names, reference_sensor, inplace)

    # Obtain the new names of the sensors after subtraction
    new_sensor_names = PY_KINETICS.experiments[experiment_name].sensor_names

    return (f"Reference sensor '{reference_sensor}' subtracted from sensors: {list_of_sensor_names}. "
            f"New sensor names: {new_sensor_names}." + cleared_message(removed))


@mcp.tool()
def average_sensors(
    experiment_id: str = '1',
    list_of_sensor_names: list[str] | None = None,
    sensor_output_name: str = 'average') -> str:

    """
    Average signal values of selected sensors from a specific experiment

    Parameters
    ----------
    experiment_id : str
        Name or 1-based index of the experiment to modify. 
    list_of_sensor_names : list
        A list of sensor names to subtract the reference from.
        If no names are provided, all sensors will be used.
    sensor_output_name : str
        Name of the new sensor that contains the averaged traces 

    Returns
    -------
    str
        A confirmation message.
    """

    if experiment_id not in PY_KINETICS.experiment_names:
        try:
            experiment_name = PY_KINETICS.experiment_names[int(experiment_id) - 1]
        except (ValueError, IndexError):
            return f"Experiment with index {experiment_id} not found in kingenie."
    else:
        experiment_name = experiment_id

    # If no sensor names are provided, use all sensors in the experiment, different from the reference sensor
    sensor_names = PY_KINETICS.experiments[experiment_name].sensor_names

    if not list_of_sensor_names:
        list_of_sensor_names = [s for s in sensor_names ]

    try:
        PY_KINETICS.experiments[experiment_name].average(list_of_sensor_names, sensor_output_name)
    except (ValueError, RuntimeError) as exc:
        raise ToolError(str(exc)) from exc
    return (
        f"Successfully averaged {len(list_of_sensor_names)} sensors "
        f"({', '.join(list_of_sensor_names)}) "
        f"into the new sensor '{sensor_output_name}'."
    )

@mcp.tool()
def delete_sensors(
    experiment_id: str = "1",
    list_of_sensor_names: list[str] | None = None) -> str:

    """
    Delete sensor traces from a given experiment.

    Parameters
    ----------
    experiment_id : str
        Name or 1-based index of the experiment to modify.
    list_of_sensor_names : list[str] | None
        Names of sensors to delete.
        If None, all sensors will be deleted.

    Returns
    -------
    str
        Message describing the result.
    """

    # Resolve experiment name
    if experiment_id not in PY_KINETICS.experiment_names:
        try:
            index = int(experiment_id) - 1
            if index < 0:
                raise IndexError
            experiment_name = PY_KINETICS.experiment_names[index]
        except (ValueError, IndexError):
            return f"Experiment '{experiment_id}' not found in KinGenie."
    else:
        experiment_name = experiment_id

    experiment = PY_KINETICS.experiments[experiment_name]
    sensor_names = experiment.sensor_names

    # Default to all sensors
    if list_of_sensor_names is None:
        list_of_sensor_names = list(sensor_names)

    # Validate sensor names
    invalid_sensors = [
        s for s in list_of_sensor_names if s not in sensor_names
    ]

    if invalid_sensors:
        return (
            f"Sensors {invalid_sensors} not found in experiment "
            f"'{experiment_name}'. Available sensors: {list(sensor_names)}."
        )

    # Find indices and sort descending
    indexes = sorted(
        [
            i for i, name in enumerate(sensor_names)
            if name in list_of_sensor_names
        ],
        reverse=True,
    )

    # Delete corresponding traces
    for i in indexes:
        experiment.xs.pop(i)
        experiment.ys.pop(i)

    # Update sensor names once
    experiment.sensor_names = [s for i, s in enumerate(sensor_names) if i not in indexes]
    experiment.create_unique_sensor_names()
    metadata = experiment.ligand_conc_df
    if metadata is not None:
        experiment.ligand_conc_df = metadata[metadata["Sensor"].isin(experiment.sensor_names)].copy()
    removed = invalidate_fits(PY_KINETICS, {experiment_name}, set(list_of_sensor_names))

    return (
        f"Successfully deleted {len(indexes)} sensor(s) "
        f"({', '.join(list_of_sensor_names)}) "
        f"from experiment '{experiment_name}'." + cleared_message(removed)
    )

@mcp.tool()
def subtract_experiment(experiment_id: str = '1',
                        reference_experiment_id: str = '2',
                        inplace: bool = True) -> str:
    """
    Subtract one surface-based experiment from another sensor by sensor.

    This calls ``SurfaceBasedExperiment.subtract_experiment`` on the selected
    target experiment. PyKinGenie sorts sensor names alphanumerically and
    subtracts each matching sensor trace from the reference experiment. Both
    experiments must have the same number of sensors and compatible time data.

    Parameters
    ----------
    experiment_id : str
        Name or 1-based index of the experiment to modify.
    reference_experiment_id : str
        Name or 1-based index of the experiment to subtract from
        ``experiment_id``.
    inplace : bool
        If True, modifies the target experiment; if False, creates new sensors.
    only_interaction : bool
        If True, only subtracts the interaction terms (baseline before association, assoc. & dissociation phases) between sensors.

    Returns
    -------
    str
        A confirmation message with the updated target sensor names.
    """
    experiment_name = resolve_experiment_name(experiment_id)
    if experiment_name is None:
        return f"Experiment with index {experiment_id} not found in kingenie."

    reference_experiment_name = resolve_experiment_name(reference_experiment_id)
    if reference_experiment_name is None:
        return f"Experiment with index {reference_experiment_id} not found in kingenie."

    target_experiment = PY_KINETICS.experiments[experiment_name]
    reference_experiment = PY_KINETICS.experiments[reference_experiment_name]

    if target_experiment is reference_experiment and inplace:
        raise ToolError("Cannot subtract an experiment from itself in place.")

    # Find experiment compatibility
    compatible, compatibility_type = target_experiment.find_experiments_compatibility(reference_experiment)

    if not compatible:
        raise ValueError(
            f"Experiments '{experiment_name}' and '{reference_experiment_name}' are not compatible: {compatibility_type}"
        )

    only_interaction = compatibility_type == "interaction"

    with sensor_edits(PY_KINETICS, experiment_name, inplace) as (_, removed):
        target_experiment.subtract_experiment(reference_experiment, inplace=inplace, only_interaction=only_interaction)

    return (
        f"Experiment '{reference_experiment_name}' subtracted from experiment "
        f"'{experiment_name}'. New sensor names: {target_experiment.sensor_names}." + cleared_message(removed)
    )


@mcp.tool()
def subtract_sensor_columns(experiment_id: str = '1',
                            sensors_column_one: int = 1,
                            sensors_column_two: int = 2,
                            inplace: bool = True) -> str:
    """
    Subtract one column of sensors from another in a surface experiment.

    This calls ``SurfaceBasedExperiment.subtraction_by_column``. PyKinGenie
    finds sensor names containing ``sensors_column_one`` and subtracts the
    corresponding sensor obtained by replacing that column number with
    ``sensors_column_two``.

    Parameters
    ----------
    experiment_id : str
        Name or 1-based index of the experiment to modify.
    sensors_column_one : int
        Column number of the sensors to subtract from.
    sensors_column_two : int
        Column number of the reference sensors to subtract.
    inplace : bool
        If True, modifies the target sensors; if False, creates new sensors.

    Returns
    -------
    str
        A confirmation message listing PyKinGenie's subtraction messages and
        updated sensor names.
    """
    experiment_name = resolve_experiment_name(experiment_id)
    if experiment_name is None:
        return f"Experiment with index {experiment_id} not found in kingenie."

    with sensor_edits(PY_KINETICS, experiment_name, inplace) as (experiment, removed):
        subtraction_messages = experiment.subtraction_by_column(
            sensors_column_one,
            sensors_column_two,
            inplace=inplace,
        )

    return (
        f"Sensor column {sensors_column_two} subtracted from column "
        f"{sensors_column_one} for experiment '{experiment_name}'. "
        f"Operations: {subtraction_messages}. "
        f"New sensor names: {experiment.sensor_names}." + cleared_message(removed)
    )

@mcp.tool()
def inter_step_correction(experiment_id: str = '1',
                        sensor_names: list[str] | None = None,
                        in_place: bool = True,
                        new_names: bool = False,
                        npoints: int = 2) -> str:
    """
    Perform the inter-step correction by shifting the association phase in a PyKinGenie experiment.
    This process step assumes that the baseline and dissociation phases were carried out in the same well.

    Note: in the Octet software, this is called "Inter-Step Correction" with the option "Align data to Dissociation Step"

    This calls ``SurfaceBasedExperiment.assoc_inter_step_correction``. PyKinGenie 
    moves the association traces to match the beginning of the dissociation phase.

    Parameters
    ----------
    experiment_id : str
        The name of the experiment to align. If a number is provided, it will be
        used to select the experiment by its index.
    sensor_names : list
        A list of sensor names to align. If no names are provided, all sensors in
        the experiment will be used.
    in_place : bool
        If True, modifies the existing sensors; if False, creates new sensors.
    new_names : bool
        If True, uses new names for the aligned sensors.
    npoints : int
        Number of points PyKinGenie uses around alignment positions.

    Returns
    -------
    str
        A confirmation message.
    """

    if experiment_id not in PY_KINETICS.experiment_names:
        try:
            experiment_name = PY_KINETICS.experiment_names[int(experiment_id) - 1]
        except (ValueError, IndexError):
            return f"Experiment with index {experiment_id} not found in kingenie."
    else:
        experiment_name = experiment_id

    # If no sensor names are provided, use all sensors in the experiment
    if not sensor_names:
        sensor_names = PY_KINETICS.experiments[experiment_name].sensor_names

    with sensor_edits(PY_KINETICS, experiment_name, in_place) as (experiment, removed):
        experiment.assoc_inter_step_correction(sensor_names, in_place, new_names, npoints)

    # Print the message with the experiment and sensor names
    return (f"Inter-step correction (shift association) done for experiment: {experiment_name} "
            f"with sensors: {', '.join(sensor_names)}." + cleared_message(removed))

@mcp.tool()
def align_dissociation(experiment_id: str = '1',
                       sensor_names: list[str] | None = None,
                       in_place: bool = True,
                       new_names: bool = False,
                       npoints: int = 2) -> str:
    """
    Align dissociation phases for selected sensors in a PyKinGenie experiment.

    This calls ``SurfaceBasedExperiment.align_dissociation``. PyKinGenie shifts the 
    dissociation traces to match the end of the association phase.

    Parameters
    ----------
    experiment_id : str
        The name of the experiment to align. If a number is provided, it will be
        used to select the experiment by its index.
    sensor_names : list
        A list of sensor names to align. If no names are provided, all sensors in
        the experiment will be used.
    in_place : bool
        If True, modifies the existing sensors; if False, creates new sensors.
    new_names : bool
        If True, uses new names for the aligned sensors.
    npoints : int
        Number of points PyKinGenie uses around alignment positions.

    Returns
    -------
    str
        A confirmation message.
    """

    if experiment_id not in PY_KINETICS.experiment_names:
        try:
            experiment_name = PY_KINETICS.experiment_names[int(experiment_id) - 1]
        except (ValueError, IndexError):
            return f"Experiment with index {experiment_id} not found in kingenie."
    else:
        experiment_name = experiment_id

    # If no sensor names are provided, use all sensors in the experiment
    if not sensor_names:
        sensor_names = PY_KINETICS.experiments[experiment_name].sensor_names

    with sensor_edits(PY_KINETICS, experiment_name, in_place) as (experiment, removed):
        experiment.align_dissociation(sensor_names, in_place, new_names, npoints)

    # Print the message with the experiment and sensor names
    return (f"Dissociation phase aligned for experiment: {experiment_name} with sensors: {', '.join(sensor_names)}."
            + cleared_message(removed))


@mcp.tool()
def obtain_sample_info_table() -> list[dict[str, Any]]:
    """
    Return merged PyKinGenie sample metadata as JSON records.

    This calls ``PY_KINETICS.merge_ligand_conc_df`` across loaded experiments.
    The resulting table can be edited and passed to
    ``initiate_fitting_datasets`` to choose traces, concentrations, sample names,
    replicates, and Smax grouping. The ``Experiment`` column holds the names
    the experiments were loaded with, and is kept even when only one
    experiment is loaded, so a saved table stays tied to its data.

    Returns
    -------
    str
        JSON records for the merged ligand-concentration DataFrame.
    """

    # PyKinGenie fills Experiment with each experiment's internal name, but
    # generate_fittings looks experiments up by the name they were loaded with.
    for name, experiment in PY_KINETICS.experiments.items():
        if getattr(experiment, "ligand_conc_df", None) is not None:
            experiment.ligand_conc_df["Experiment"] = name

    PY_KINETICS.merge_ligand_conc_df()
    df = PY_KINETICS.combined_ligand_conc_df
    names = PY_KINETICS.experiment_names
    if "Experiment" not in df.columns and len(names) == 1:
        df = df.assign(Experiment=names[0])
    return df.to_dict(orient="records")


@mcp.tool()
def initiate_fitting_datasets(sample_info: list[dict[str, Any]] | str | None = None,
                              trim_time: float = 0,
                              steady_state_model: str = "one_to_one",
                              fit_sigma: bool = False,
                              structured: bool = False,
                              datasets: list[str] | None = None) -> str | dict[str, Any]:
    """
    Generate PyKinGenie fitting objects from sample metadata JSON.

    Set structured=True for pre-fit eligibility under steady_state_model and fit_sigma.
    If the preview raises an exception, all existing fits and results are preserved.
    A blocked or disabled verdict still completes preparation.
    A template for the JSON representation can be generated using the
    ``obtain_sample_info_table`` tool. The user can edit the JSON string to select
    only the data they want to fit, change analyte concentrations, change sample
    names, and alter Smax grouping. Without metadata, selection uses the
    current default table, including its default selection flags.

    The metadata is checked before the existing fitting objects are reset, so
    invalid or ambiguous rows leave the current fits untouched. To exclude a
    single-cycle injection, keep its row and set ``Select`` to false. This
    preserves cycle history so the model can fit the initial occupancy after
    a gap. Even excluded injections in a selected cycle require a finite,
    nonnegative concentration. Use zero only for a known zero dose.
    Keep SampleID on excluded injections and zero-dose references. If an
    acquisition uses explicit Cycle_ID values, supply them on its excluded
    rows too. You can omit Cycle_ID throughout an inferred series.
    Only selected positive doses contribute signals to the fit. For every
    injection in a selected cycle, including excluded rows, ``Experiment``
    must name a loaded experiment. Omit the field only if the experiment
    can be inferred unambiguously. Blank, null and unknown names are invalid.

    Excluded injections in a selected cycle need a valid Sensor and acquisition
    step, even when signal readings are missing. Analyte_location and
    Loading_location must be nonnegative integers and Replicate must be a
    positive integer. Omit a location or replicate column only in its entirety.

    Select each measurement only once per SampleID. The experiment, sensor
    and resolved injection identify the measurement. An excluded injection
    in a selected cycle cannot duplicate a selected measurement. Distinct
    replicates and reuse across different SampleIDs are allowed.

    Give each row one ``[Analyte] (unit)`` field. M, mM, μM, µM, uM, nM and
    pM are supported. Concentrations are converted to μM before preparation.
    The message reports each conversion factor and row count by sample.

    Parameters
    ----------
    sample_info : list[dict] | str | None
        Sample metadata records, or a JSON string with them. Validation
        errors identify the original one-based row and its SampleID when
        available, even when regenerating only selected datasets.
    trim_time : float
        Finite, nonnegative number of seconds to omit from the start of each
        association and dissociation in kinetic fits. For example, use 1-5 s
        to skip the SPR bulk refractive index spike. The points are still
        plotted and the models start at the original step times. Default 0.
        Invalid values leave existing fits and uncertainty results unchanged.
    steady_state_model : str
        Model for the eligibility preview. Use the same model on submission.
    fit_sigma : bool
        Include the cooperativity parameter in the two-site preview.
    structured : bool
        Request a preview of kinetic and steady-state eligibility with blocking
        reasons and proposed curve exclusions.
    datasets : list of str, optional
        Rebuild only these exact SampleID values. Other fits and QC histories
        stay intact. Pass the full metadata for each sample, including omitted
        injections, and reapply custom trim_time. Omit datasets to replace all.
        Use the same names when fitting to leave the other results unchanged.

    Returns
    -------
    str or dict
        Dataset names or a message with per-dataset pre-fit checks.
    """

    if steady_state_model not in STEADY_STATE_FITTING_MODELS:
        raise ToolError(f"Unknown steady-state fitting model {steady_state_model!r}.")
    if not math.isfinite(trim_time) or trim_time < 0:
        raise ToolError("trim_time must be a finite, nonnegative number of seconds.")

    if sample_info is None:
        sample_info = obtain_sample_info_table()

    try:
        if isinstance(sample_info, str):
            try:
                sample_info = json.loads(sample_info)
            except json.JSONDecodeError as exc:
                raise ValueError("Sample metadata is not valid JSON.") from exc
        conversions = Counter()
        rows = prepare_sample_rows(sample_info, datasets, conversions=conversions)
    except ValueError as exc:
        raise ToolError(str(exc)) from None

    # PyKinGenie assigns a fresh registry, QC mapping and combined results
    # table on generation. Share the measurements until the preview succeeds.
    staged = copy(PY_KINETICS)
    table = pd.DataFrame(rows)
    staged.generate_fittings(table, trim_time=trim_time, append=datasets is not None)
    record_sources(staged, table)

    fitting_names = staged.fittings_names if datasets is None else list(dict.fromkeys(datasets))

    # The preview covers only the new fitters.
    message = "Fitting datasets generated with the following names:\n"
    for name in fitting_names:
        message += f"- {name}\n"
    for (sample, unit), count in conversions.items():
        if sample in fitting_names:
            factor = _TO_MICROMOLAR[unit]
            message += f"Converted {unit} to μM (×{factor}) for {sample} in {count} row{'s' if count != 1 else ''}.\n"

    if datasets is not None:
        generated = set(fitting_names)
        retained = [name for name in staged.fittings_names if name not in generated]
        if retained:
            message += f"Retained existing datasets: {', '.join(retained)}.\n"

    if structured:
        preview = _qc.prefit(staged, fitting_names, steady_state_model, fit_sigma)
        result = {"message": message, "datasets": [{"Dataset": name, "prefit": data} for name, data in preview.items()]}
        if datasets is not None:
            result["retained_datasets"] = retained
    publish_preparation(PY_KINETICS, staged)
    return result if structured else message


@mcp.tool()
async def run_steady_state_fitting(steady_state_model: str = 'one_to_one',
                                   fit_sigma: bool = False,
                                   force: bool = False,
                                   structured: bool = False,
                                   datasets: list[str] | None = None) -> str | dict[str, Any]:
    """
    Run PyKinGenie steady-state fitting for generated fitting datasets.

    This calls ``PY_KINETICS.submit_steady_state_fitting`` to fit
    concentration-response data independently from kinetic trace fitting.
    Existing kinetic fitting results are kept.
    Each dataset's message includes fit status, post-fit QC and any QC reasons.
    Uncertainty QC uses the automatically calculated RSS intervals.

    Parameters
    ----------
    steady_state_model : str
        Steady-state model to fit. PyKinGenie accepts ``'one_to_one'``,
        ``'two_to_one'`` and ``'two_to_one_heterogeneous_ligand'``
    fit_sigma : bool
        If True with ``'two_to_one'`` steady-state fitting, fit the shared
        cooperativity factor sigma.
    force : bool
        Bypass pre-fit QC only on explicit request. Single-cycle and model
        identifiability constraints still apply.
    structured : bool
        Include per-dataset outcomes, exclusions, post-fit QC and RSS quality.
    datasets : list of str, optional
        Fit only these prepared datasets, preserving the others. Omit to fit all.

    Returns
    -------
    str or dict
        Submission message or a message with dataset records.
    """
    if steady_state_model not in STEADY_STATE_FITTING_MODELS:
        valid_models = ", ".join(sorted(STEADY_STATE_FITTING_MODELS))
        raise ValueError(
            f"Unknown steady-state fitting model '{steady_state_model}'. "
            f"Valid models: {valid_models}."
        )

    outcomes, table_warning = _qc.submit(
        PY_KINETICS, "steady_state", force, datasets=datasets,
        fitting_model=steady_state_model,
        fit_sigma=fit_sigma,
    )

    message = f"Steady-state fitting submitted with model: {steady_state_model}"
    if steady_state_model == "two_to_one":
        message += ", fit sigma: {}".format(fit_sigma)
    return _qc.response(message + ".", outcomes, structured, table_warning=table_warning)


@mcp.tool()
async def run_kinetics_fitting(fitting_model: str = 'one_to_one',
                               fitting_region: str = 'association_dissociation',
                               linked_smax: bool = False,
                               fit_sigma: bool = False,
                               Kd1_values: KdGrid | None = None,
                               Kd2_values: KdGrid | None = None,
                               fit_signal_ratio: bool = False,
                               compute_k_obs: bool = True,
                               force: bool = False,
                               structured: bool = False,
                               datasets: list[str] | None = None) -> str | dict[str, Any]:
    """
    Run PyKinGenie kinetic fitting for generated fitting datasets.

    PyKinGenie initializes the kinetic fit directly using the selected kinetic
    model, fitted region, Smax sharing setting, and optional two-site
    cooperativity setting. Use ``run_steady_state_fitting`` separately only
    when you want a standalone steady-state fit. Existing steady-state fitting
    results are kept.

    Each dataset's message includes fit status, post-fit QC and any QC reasons.
    Uncertainty QC is pending until a separate LOO or RSS calculation runs.
    Review post-fit QC before choosing uncertainty calculations.

    Parameters
    ----------
    fitting_model : str
        Kinetic model to fit. PyKinGenie accepts ``'one_to_one'``,
        ``'one_to_one_mtl'`` (mass transport limitation),
        ``'one_to_one_if'`` (induced fit),
        ``'two_to_one'``, ``'two_to_one_heterogeneous_ligand'`` and
        ``'bivalent_analyte'`` (avidity: the analyte binds two ligands). Only
        ``'one_to_one'`` supports every fitting region; the other kinetic
        models support only ``'association_dissociation'``.
    fitting_region : str
        The region of the data to be fitted. ``'one_to_one'`` supports
        ``'association_dissociation'``, ``'association'``, and
        ``'dissociation'``. ``'one_to_one_mtl'``, ``'one_to_one_if'``, and
        ``'two_to_one'`` support only ``'association_dissociation'``.
    linked_smax : bool
        Whether to link the Smax values across curves, i.e. assume the same
        sensor capacity.
    fit_sigma : bool
        If True with ``'two_to_one'`` kinetic fitting, fit the shared
        cooperativity factor sigma.
    Kd1_values : list, optional
        Heterogeneous-ligand Kd1 candidates in µM. Supply a nonempty list
        of finite, positive numbers or null for automatic initialization.
    Kd2_values : list, optional
        Kd2 candidates in µM, with the same rules as Kd1. Each eligible
        dataset needs a pair with Kd1 < Kd2 within its fitting bounds.
        With one automatic grid, a preliminary 1:1 fit on a copy of each
        eligible dataset checks the grid before submission. A validation
        error preserves the previous fits, uncertainty results and QC history.
    fit_signal_ratio : bool
        ``'one_to_one_if'`` only: fit a different signal for the induced
        complex than for the intermediate complex.
    compute_k_obs : bool
        ``'one_to_one'`` only: also fit single exponentials to each association
        to report observed rates (k_obs). False makes the fit faster.
    force : bool
        Bypass pre-fit QC only on explicit request. Enabled post-fit QC still runs.
    structured : bool
        Include per-dataset convergence status, reasons and post-fit QC.
    datasets : list of str, optional
        Fit only these prepared datasets, preserving the others. Omit to fit all.

    Returns
    -------
    str or dict
        Submission message or a message with dataset records.
    """

    valid_regions = KINETIC_FITTING_MODEL_REGIONS.get(fitting_model)
    if valid_regions is None:
        valid_models = ", ".join(sorted(KINETIC_FITTING_MODEL_REGIONS))
        raise ValueError(
            f"Unknown kinetic fitting model '{fitting_model}'. "
            f"Valid models: {valid_models}."
        )

    if fitting_region not in valid_regions:
        valid_regions_message = ", ".join(sorted(valid_regions))
        raise ValueError(
            f"Fitting model '{fitting_model}' does not support region "
            f"'{fitting_region}'. Valid regions: {valid_regions_message}."
        )

    if fitting_model == "two_to_one_heterogeneous_ligand":
        Kd1_values, Kd2_values = validate_grids(Kd1_values, Kd2_values)

    outcomes, table_warning = _qc.submit(
        PY_KINETICS, "kinetics", force, datasets=datasets,
        fitting_model=fitting_model,
        fitting_region=fitting_region,
        shared_smax=linked_smax,
        fit_sigma=fit_sigma,
        Kd1_values=Kd1_values,
        Kd2_values=Kd2_values,
        fit_signal_ratio=fit_signal_ratio,
        compute_k_obs=compute_k_obs,
    )

    # create output message, sigma only for two_to_one model, Kd1 and Kd2 only for two_to_one_heterogeneous_ligand model

    base_message = (f"Kinetics fitting submitted with model: {fitting_model}, "
                    f"region: {fitting_region}, "
                    f"linked Smax: {linked_smax}")

    if fitting_model == "two_to_one":
        base_message += ", fit sigma: {}".format(fit_sigma)
    if fitting_model == "two_to_one_heterogeneous_ligand":
        base_message += f", Kd1 values: {Kd1_values}, Kd2 values: {Kd2_values}"
    if fitting_model == "one_to_one_if":
        base_message += f", fit signal ratio: {fit_signal_ratio}"

    return _qc.response(base_message.strip() + ".", outcomes, structured, table_warning=table_warning)

@mcp.tool()
async def calc_leave_one_out_errors(
    datasets: list[str] | None = None, structured: bool = False
) -> str | dict[str, Any]:
    """Refit kinetic curves with one omission at a time for selected datasets.

    Each dataset's message includes the calculation status and combined
    uncertainty QC for available LOO and RSS results. Request structured=True
    for individual checks. With one fitted curve, use calc_rss_errors instead.
    A retry that produces no new usable estimates is marked failed. Previous
    estimates for this kinetic fit remain available, and retained_snapshot_id
    identifies the calculation that produced them.
    """
    selected = _qc.select_datasets(PY_KINETICS, datasets)
    rows = _uncertainty.calculate(PY_KINETICS, selected, "loo")

    def names(status):
        return ", ".join(row["Dataset"] for row in rows if row["status"] == status) or "none"

    message = (
        f"Leave-one-out error calculation completed. "
        f"Successful fits: {names('completed')}. Failed fits: {names('failed')}."
    )
    for row in rows:
        message += f"\n{row['Dataset']} — LOO {row['status']}. "
        message += _uncertainty.uncertainty_message(row["posterror"])
        if row.get("previous_evidence_retained"):
            message += " Previous LOO results retained."
        if row.get("reason") and row["reason"] not in row["posterror"]["reasons"]:
            message += f" {row['reason']}"
    if structured:
        return {"message": message, "datasets": _qc.json_value(rows)}
    return message


@mcp.tool()
def get_leave_one_out_results(
    datasets: list[str] | None = None, detail: Literal["summary", "omissions", "full"] = "summary"
) -> list[dict[str, Any]]:
    """Read saved kinetic LOO summaries or per-trace omissions without calculating.

    Summary preserves the original Name and parameter columns. Omissions
    include failed refits, reasons, trace, cycle, group and injected dose.
    Full returns both tables, the last calculation outcome and the original
    uncertainty QC snapshots for each LOO calculation on this fit.
    When calculation.previous_evidence_retained is true, summary and omissions
    describe the retained results. Read calculation.retry_omissions for any
    individual refits from the failed attempt.
    """
    if detail not in ("summary", "omissions", "full"):
        raise ToolError(f"Unknown leave-one-out detail {detail!r}.")
    names = _qc.select_datasets(PY_KINETICS, datasets)
    results = []
    for name, fit in family_view(PY_KINETICS, "kinetics", names=names, fitted_only=True).fittings.items():
        summary = getattr(fit, "df_fit_loo", None)
        omissions = getattr(fit, "df_fit_loo_details", None)
        if detail == "full":
            submission = fit._mcp_submissions["kinetics"]
            attempt = submission.calculations.get("loo")
            if attempt or summary is not None or omissions is not None:
                results.append(
                    {
                        "Dataset": name,
                        "summary": summary,
                        "omissions": omissions,
                        "calculation": attempt,
                        "snapshots": submission.snapshots_for("loo"),
                    }
                )
        else:
            table = summary if detail == "summary" else omissions
            if table is not None:
                results.extend(table.assign(Name=name).to_dict(orient="records"))
    return _qc.json_value(results)


@mcp.tool()
async def calc_rss_errors(datasets: list[str] | None = None) -> list[dict[str, Any]]:
    """Calculate kinetic 95% profile-RSS intervals using each fit's original settings.

    This can be expensive. Returns per-dataset outcomes and combined post-error
    QC. Use get_rss_results to read intervals. Steady-state fits already include them.
    A failed retry preserves earlier RSS results for this fit. An incomplete
    profile replaces them and includes diagnostics for unresolved endpoints.
    """
    names = _qc.select_datasets(PY_KINETICS, datasets)
    return _qc.json_value(_uncertainty.calculate(PY_KINETICS, names, "rss"))


@mcp.tool()
def get_rss_results(
    kind: Literal["kinetics", "steady_state", "all"] = "kinetics", datasets: list[str] | None = None
) -> list[dict[str, Any]]:
    """Read saved profile-RSS intervals, endpoint statuses, reasons and bound retries without refitting.

    If 95% CI regions contains multiple pairs, report each range separately.
    The outer limits span unsupported gaps. Report any Region error even if
    both endpoints resolved. See rss_region_notes for these cases.
    Snapshots preserve the uncertainty QC verdict and settings at each RSS calculation.
    Read calculation for the latest attempt's status and reason. If it failed,
    retained_snapshot_id identifies the earlier profile still in use.
    """
    names = _qc.select_datasets(PY_KINETICS, datasets)
    return _qc.json_value(_uncertainty.rss_records(PY_KINETICS, names, kind))


@mcp.tool()
def get_kinetics_fitting_results() -> list[dict[str, Any]]:
    """
    Return PyKinGenie kinetic fitting results as JSON records.

    Return the latest validated kinetic results, including Kd,
    k_off, k_on, and Smax when available.

    Returns
    -------
    str
        A JSON string representing the fitting results.
    """
    if not PY_KINETICS.fittings_names:
        raise RuntimeError(
            "No fitting datasets are available. Run initiate_fitting_datasets before retrieving kinetic results."
        )

    view = family_view(PY_KINETICS, "kinetics", fitted_only=True)
    if not view.fittings:
        raise RuntimeError(
            "No kinetic fitting results are available. Run run_kinetics_fitting before retrieving results."
        )

    return json.loads(view.get_fitting_results().to_json(orient="records", double_precision=15))


@mcp.tool()
def get_qc_results(
    stage: Literal["all", "prefit", "postfit", "posterror"] = "all",
    datasets: list[str] | None = None,
    detail: Literal["summary", "parameters", "curves", "full"] = "summary",
    kind: Literal["all", "kinetics", "steady_state"] = "all",
    steady_state_model: str = "one_to_one",
    fit_sigma: bool = False,
) -> list[dict[str, Any]]:
    """Review eligibility and current QC by dataset and family without refitting.

    If pre-fit QC fails, that dataset reports "not_evaluated" for both
    fit types with the reason for each in prefit.reasons.
    If post-fit classification fails, only that dataset and fit family receive
    postfit.flag="not_evaluated" with the error in postfit.reasons.
    submission.postfit preserves the fitting tool's verdict. The original
    PyKinGenie flag and reasons are in submission.native_postfit, including
    warnings about unavailable QC. This field is null if no verdict was recorded.
    A failed optional diagnostic reports its own flag and reasons.
    The submission records selected_curves and fitted_curves counts, one-based
    excluded_curves and the reason for each omission in exclusion_details.
    Read submission.settings for the original fit options. With detail="full"
    and stage="all" or "postfit", submission.qc_config contains each stage's
    enabled state and thresholds when the fit was submitted.
    For stage="posterror" or "all", detail="full" includes posterror.snapshots
    in calculation order. Compare them with the current posterror verdict.
    Pre-fit previews use steady_state_model and fit_sigma. Compare current
    postfit to submission.postfit. Request parameters for bounds, curves
    for nRMSE and dissociation, or full for all evidence and original eligibility.
    For a fitted dataset, posterror.methods lists the methods contributing
    to the current verdict. Read each calculation's response for its status
    and any reason for skipping it. Missing evidence is not_evaluated.
    No stage starts a fit or estimates uncertainty.
    """
    if stage in ("all", "prefit") and steady_state_model not in STEADY_STATE_FITTING_MODELS:
        raise ToolError(f"Unknown steady-state fitting model {steady_state_model!r}.")
    return _qc.reports(PY_KINETICS, stage=stage, datasets=datasets, detail=detail,
                       kind=kind, steady_state_model=steady_state_model, fit_sigma=fit_sigma)


@mcp.tool()
def get_fitting_parameters(include_qc: bool = False) -> list[dict[str, Any]]:
    """
    Return the kinetic and steady-state fitted parameters as JSON records.
    With include_qc=True, a post-fit classification error is reported under
    QC.postfit_reasons for the affected dataset and fit family.

    Each record is one row of a dataset's ``fit_params_kinetics`` or
    ``fit_params_ss`` table, labeled with ``Fit type`` (``'Kinetics'`` or
    ``'Steady-state'``) and ``Dataset``. Missing numeric values are returned as
    null. This tool never runs a fit.

    Parameters
    ----------
    include_qc : bool
        Include current post-fit and post-error flags for the same dataset and fit family.

    Returns
    -------
    list of dict
        Fitted parameter records, or an empty list before any fit.
    """
    rows = []
    qc = {}
    if include_qc:
        for stage in ("postfit", "posterror"):
            for row in _qc.reports(PY_KINETICS, stage=stage):
                flags = qc.setdefault((row["Dataset"], row["kind"]), {})
                flags[stage] = row[stage]["flag"]
                if flags[stage] == "not_evaluated" and row[stage]["reasons"]:
                    flags[f"{stage}_reasons"] = row[stage]["reasons"]
    views = (
        ("Kinetics", "fit_params_kinetics", family_view(PY_KINETICS, "kinetics", fitted_only=True)),
        ("Steady-state", "fit_params_ss", family_view(PY_KINETICS, "steady_state", fitted_only=True)),
    )
    for dataset in PY_KINETICS.fittings_names:
        for fit_type, attribute, view in views:
            table = getattr(view.fittings.get(dataset), attribute, None)
            if table is None:
                continue
            # The JSON round trip converts NaN to null and NumPy values to Python.
            for record in json.loads(table.to_json(orient="records", double_precision=15)):
                result = {**record, "Fit type": fit_type, "Dataset": dataset}
                if include_qc:
                    kind = "kinetics" if fit_type == "Kinetics" else "steady_state"
                    result["QC"] = qc[dataset, kind]
                rows.append(result)
    return rows


@mcp.tool()
def get_correlation_matrices(kind: str = "kinetics") -> dict[str, dict[str, Any]]:
    """
    Return the correlation matrices of the fitted parameters, one per fitting dataset.

    Correlations range from -1 to 1. Values near +/-1 mean two parameters trade
    off against each other: the data determine a combination of them, not each
    one separately, so their individual values should not be trusted. This tool
    never runs a fit.

    Parameters
    ----------
    kind : str
        ``'kinetics'`` (default) for the latest kinetic fit, or ``'steady_state'``
        for the latest steady-state fit.

    Returns
    -------
    dict
        Keyed by dataset name. Each value has ``parameters`` (the parameter
        labels, e.g. ``'Kd [µM]'``, ``'k_off [1/s]'``, ``'Smax 1'`` or, for
        per-trace amplitudes, ``'Smax (0.13 µM)'``) and
        ``matrix`` (rows of correlations in the same order). Entries are null
        when a parameter's variance could not be estimated.
    """
    if kind not in CORRELATION_KINDS:
        raise ValueError(f"kind must be 'kinetics' or 'steady_state', got {kind!r}.")

    if not PY_KINETICS.fittings_names:
        raise RuntimeError(
            "No fitting datasets are available. Run initiate_fitting_datasets before retrieving correlation matrices."
        )

    matrices = family_view(PY_KINETICS, kind, fitted_only=True).get_correlation_matrices(kind=kind)
    if not matrices:
        fit_tool = "run_kinetics_fitting" if kind == "kinetics" else "run_steady_state_fitting"
        raise RuntimeError(
            f"No {kind.replace('_', '-')} correlation matrices are available. Run {fit_tool} first."
        )

    results = {}
    for dataset, corr in matrices.items():
        # The JSON round trip converts NaN to null and NumPy values to Python.
        split = json.loads(corr.to_json(orient="split", double_precision=15))
        results[dataset] = {"parameters": split["columns"], "matrix": split["data"]}
    return results


@mcp.tool()
def create_export_df(export_type: str = 'raw') -> list[dict[str, Any]]:
    """
    Return exported PyKinGenie association/dissociation traces as JSON records.

    This calls ``PY_KINETICS.create_export_df`` for all generated fitting
    objects. Raw export returns the measured association and dissociation
    signals; fitted export returns fitted curves after ``run_kinetics_fitting``
    has been called. The analyte concentration is zero during dissociation.
    ``Injection_concentration_micromolar`` retains the dose in both phases.
    Use ``export_kingenie_surface_csv`` to save a reloadable CSV file.

    Parameters
    ----------
    export_type : str
        Signal type to export. Accepts ``'raw'``, ``'fit'``, or ``'fitted'``.
        Use Fitting and Trace together to identify a curve across datasets.

    Returns
    -------
    str
        JSON records for a DataFrame with exported trace points.
    """
    if export_type not in {"raw", "fit", "fitted"}:
        raise ValueError("export_type must be 'raw', 'fit', or 'fitted'.")

    if not PY_KINETICS.fittings_names:
        raise RuntimeError(
            "No fitting datasets are available. Run initiate_fitting_datasets before exporting traces."
        )

    view = PY_KINETICS
    if export_type != "raw":
        view = family_view(PY_KINETICS, "kinetics", fitted_only=True)
        if not view.fittings:
            raise RuntimeError(
                "No fitted kinetic traces are available. Run run_kinetics_fitting before exporting fitted traces."
            )

    df = view.create_export_df(type=export_type)
    return json.loads(df.to_json(orient="records", double_precision=15))


@mcp.tool()
def list_experiment_properties(variable: str, fittings: bool = False) -> list[Any]:
    """
    Get a PyKinGenie property from all experiments or fittings.

    This is a direct wrapper around ``PY_KINETICS.get_experiment_properties``.

    Parameters
    ----------
    variable : str
        The attribute to retrieve, e.g., ``'ligand_concentration'``,
        ``'sensor_names'``, etc.
    fittings : bool
        If True, returns attributes from the fitting objects instead of
        the experiments.

    Returns
    -------
    list
        A list of values for the specified variable from the experiments or fittings.
    """

    return PY_KINETICS.get_experiment_properties(variable, fittings)


@mcp.tool()
def list_experiment_attributes(experiment_name: str) -> dict[str, Any]:
    """
    Return all stored attributes for one PyKinGenie experiment.

    Run this tool only if the user asks for it specifically.

    Parameters
    ----------
    experiment_name : str
        The name of the experiment to list attributes for.
        If a number is provided, it will be used to select the experiment by its index.

    Returns
    -------
    dict
        A dictionary of experiment attributes.
    """

    # Default to the first experiment if no name is provided
    if experiment_name not in PY_KINETICS.experiment_names:
        try:
            experiment_name = PY_KINETICS.experiment_names[int(experiment_name) - 1]
        except (ValueError, IndexError):
            raise KeyError(f"Experiment with index {experiment_name} not found in kingenie.")

    experiment = PY_KINETICS.experiments[experiment_name]

    attributes = vars(experiment)

    return attributes

