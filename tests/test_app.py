from importlib.metadata import version
import importlib
import json
import copy
import re
from pathlib import Path
import runpy
import shutil
import sys
from types import SimpleNamespace
from unittest.mock import patch
import zipfile

import numpy as np
import pandas as pd
import pytest
from click.testing import CliRunner
from mcp import Client
from mcp.server.mcpserver.exceptions import ToolError
from packaging.version import Version

import mcp_pykingenie
import mcp_pykingenie.server as server
import mcp_pykingenie.config as config
import mcp_pykingenie.tools._pykingenie as pykingenie_tools
import mcp_pykingenie.tools._plotting_xy as plotting_xy_tools
import mcp_pykingenie.tools._exports as export_tools
from mcp_pykingenie.main import run_app
from mcp_pykingenie.mcp import mcp
import mcp_pykingenie.main as main_module
from mcp_pykingenie.paths import (
    RESULTS_DIR_ENV_VAR,
    USER_DATA_DIR_NAME,
    get_example_data_root,
    get_user_data_root,
)
from pykingenie.surface_exp import SurfaceBasedExperiment


MIN_PYKINGENIE_VERSION = Version("1.2.2")
TEST_DATA_DIR = Path(__file__).parent / "data"


def _load_example_and_selected_fitting():
    """Load bundled Octet data and prepare one real fitting dataset."""
    pykingenie_tools.load_octet_example()
    pykingenie_tools.align_association()
    pykingenie_tools.align_dissociation()
    pykingenie_tools.subtract_reference(reference_sensor="H1")
    sample_info = pykingenie_tools.obtain_sample_info_table()
    df = pd.DataFrame(sample_info)
    df["Select"] = [True] * 8 + [False] * (len(df) - 8)
    pykingenie_tools.initiate_fitting_datasets(df.to_dict(orient="records"))
    return df


def _saved_path_from_message(message: str) -> Path:
    """Extract the generated artifact path from a tool result message."""
    return Path(message.split(": ", 1)[1].strip())


def _assert_fit_message(message, header):
    """Check the original model description and each dataset's native QC verdict."""
    assert message.splitlines()[0] == header
    assert server.PY_KINETICS.fittings_names
    for name in server.PY_KINETICS.fittings_names:
        verdict = server.PY_KINETICS.postfit_qc_results[name]
        assert f"{name} — Fit converged. Post-fit QC = {verdict['flag']}" in message


def _result_data(result):
    """Extract the Python value returned by an MCP v2 tool call."""
    structured = getattr(result, "structured_content", None)
    if structured is not None:
        if isinstance(structured, dict) and set(structured) == {"result"}:
            return structured["result"]
        return structured

    content = getattr(result, "content", None) or []
    if len(content) == 1 and hasattr(content[0], "text"):
        text = content[0].text
        try:
            return json.loads(text)
        except (json.JSONDecodeError, TypeError):
            return text

    return content


def test_package_has_version():
    """Testing package version exist."""
    assert mcp_pykingenie.__version__ is not None


def test_pykingenie_version():
    """Testing pykingenie version used by the test environment."""
    assert Version(version("pykingenie")) >= MIN_PYKINGENIE_VERSION


def test_user_data_root_defaults_to_home(monkeypatch):
    """Testing default root folder for generated files."""
    monkeypatch.delenv(RESULTS_DIR_ENV_VAR, raising=False)
    assert get_user_data_root() == Path.home() / USER_DATA_DIR_NAME


def test_user_data_root_uses_configured_results_dir(monkeypatch, tmp_path):
    """Testing RESULTS_DIR override for generated files."""
    results_dir = tmp_path / "results"
    monkeypatch.setenv(RESULTS_DIR_ENV_VAR, str(results_dir))
    assert get_user_data_root() == results_dir.resolve()


def test_example_data_root_points_to_packaged_data():
    """Testing packaged example data folder resolution."""
    example_data_dir = get_example_data_root()
    assert example_data_dir.is_dir()
    assert (example_data_dir / "test_bli_folder").is_dir()


def test_documentation_example_bli_download_archive_contains_raw_data():
    """Testing docs expose a downloadable Octet BLI example archive."""
    archive_path = Path(__file__).parents[1] / "docs" / "_static" / "downloads" / "octet_bli_example_data.zip"

    assert archive_path.is_file()

    with zipfile.ZipFile(archive_path) as zip_file:
        names = set(zip_file.namelist())

    assert "test_bli_folder/230309_001.frd" in names
    assert "test_bli_folder/230309_Manifest.fmx" in names
    assert "test_bli_folder/230309_ExpMethod.fmf" in names


def test_server_instructions_show_current_data_folder():
    """Testing server instructions include the current output folder."""
    instructions = config.build_server_instructions(server.DATA_DIR)

    assert server.DATA_DIR in instructions
    assert "surface-based binding kinetics data only" in instructions
    assert "Plots and generated files for this session are saved in:" in instructions

def test_config_import_creates_results_directories(monkeypatch, tmp_path):
    """Testing config startup creates the base and dated results folders."""
    results_dir = tmp_path / "created-results"
    monkeypatch.setenv(RESULTS_DIR_ENV_VAR, str(results_dir))
    monkeypatch.delenv("MCP_PYKINGENIE_SKIP_USER_DATA_INIT", raising=False)

    reloaded_config = importlib.reload(config)

    assert results_dir.is_dir()
    assert Path(reloaded_config.DATA_DIR).is_dir()
    assert Path(reloaded_config.DATA_DIR).parent == results_dir

    # Restore config without creating the normal user-data directory.
    monkeypatch.setenv("MCP_PYKINGENIE_SKIP_USER_DATA_INIT", "1")
    monkeypatch.delenv(RESULTS_DIR_ENV_VAR, raising=False)
    importlib.reload(config)


def test_cli_prints_results_folder():
    """Testing CLI reports the active results folder at startup."""
    runner = CliRunner()
    calls = []

    fake_mcp = SimpleNamespace(
        run=lambda **kwargs: calls.append(kwargs)
    )

    with patch("mcp_pykingenie.mcp.mcp", fake_mcp):
        result = runner.invoke(run_app, [])

    assert result.exit_code == 0
    assert calls == [{"transport": "stdio"}]
    assert (
        f"mcp_pykingenie results folder: {server.DATA_DIR}"
        in result.stderr
    )


def test_cli_version_prints_package_version_without_starting_transport():
    """Testing CLI version flag returns the installed package version."""
    runner = CliRunner()

    result = runner.invoke(run_app, ["--version"])

    assert result.exit_code == 0
    assert result.output == f"{mcp_pykingenie.__version__}\n"


def test_development_transport_http_and_custom_modes_call_mcp_run():
    """Testing development transport dispatch without starting real servers."""
    calls = []
    fake_mcp = SimpleNamespace(run=lambda **kwargs: calls.append(kwargs))

    main_module.run_development_transport(fake_mcp, "http", 8123, "127.0.0.1")
    main_module.run_development_transport(fake_mcp, "sse", 8124, "localhost")

    assert calls == [
        {"transport": "http", "port": 8123, "host": "127.0.0.1"},
        {"transport": "sse"},
    ]


def test_cli_production_environment_is_not_implemented():
    """Testing production mode currently reports that it is not implemented."""
    runner = CliRunner()

    result = runner.invoke(run_app, ["--env", "production"])

    assert isinstance(result.exception, NotImplementedError)


def test_main_module_entrypoint_prints_version():
    """Testing python -m style module entrypoint."""
    with patch.object(sys, "argv", ["mcp_pykingenie.main", "--version"]):
        with pytest.warns(RuntimeWarning, match="mcp_pykingenie.main"):
            with pytest.raises(SystemExit) as exc_info:
                runpy.run_module("mcp_pykingenie.main", run_name="__main__")

    assert exc_info.value.code == 0


def test_package_entrypoint_prints_version():
    """Testing package __init__ entrypoint guard."""
    init_path = Path(mcp_pykingenie.__file__)

    with patch.object(sys, "argv", [str(init_path), "--version"]):
        with pytest.raises(SystemExit) as exc_info:
            runpy.run_path(str(init_path), run_name="__main__")

    assert exc_info.value.code == 0


def test_list_files_in_folder_returns_only_real_files(tmp_path):
    """Testing folder listing uses the real filesystem and ignores folders."""
    folder = tmp_path / "files"
    folder.mkdir()
    (folder / "alpha.txt").write_text("alpha")
    (folder / "beta.csv").write_text("beta")
    (folder / "nested").mkdir()

    files = pykingenie_tools.list_files_in_folder(str(folder))

    assert set(files) == {"alpha.txt", "beta.csv"}


def test_list_files_in_folder_reports_missing_folder():
    """Testing folder listing reports inaccessible folders."""
    missing_folder = Path(server.DATA_DIR) / "does-not-exist"

    with pytest.raises(FileNotFoundError, match="does-not-exist"):
        pykingenie_tools.list_files_in_folder(str(missing_folder))


def test_list_files_in_folder_requires_folder_argument():
    """Testing folder listing raises a useful error for empty input."""
    with pytest.raises(
        FileNotFoundError,
        match="No folder provided. Please specify a folder.",
    ):
        pykingenie_tools.list_files_in_folder()


def test_import_octet_experiment_accepts_folder_relative_to_data_dir():
    """Testing Octet import resolves relative folders from the active data dir."""
    relative_folder = "relative_octet"
    shutil.copytree(
        get_example_data_root() / "test_bli_folder",
        Path(server.DATA_DIR) / relative_folder,
    )

    message = pykingenie_tools.import_octet_experiment(relative_folder, "Relative Experiment")

    assert message == f"Octet experiment added from {relative_folder}."
    assert pykingenie_tools.list_experiment_names() == ["Relative Experiment"]


def test_import_gator_experiment_accepts_folder_relative_to_data_dir():
    """Testing Gator import resolves relative folders from the active data dir."""
    relative_folder = "gator_minimal"
    shutil.copytree(
        TEST_DATA_DIR / relative_folder,
        Path(server.DATA_DIR) / relative_folder,
    )

    message = pykingenie_tools.import_gator_experiment(relative_folder, "Gator Example")

    experiment = server.PY_KINETICS.experiments["Gator Example"]
    assert message == f"Gator experiment added from {relative_folder}."
    assert pykingenie_tools.list_experiment_names() == ["Gator Example"]
    assert experiment.sensor_names == ["A", "B", "C", "D", "E", "F", "G", "H"]
    assert len(experiment.xs) == 8
    assert experiment.no_steps > 0
    assert len(experiment.xs[0]) > 0
    assert experiment.ligand_conc_df["SampleID"].str.contains("EGFR-Cetuximab").any()


def test_import_gator_experiment_accepts_absolute_zip_file():
    """Testing Gator import extracts and reads a real zip file."""
    zip_stem = "gator_zip_case"
    zip_path = Path(server.DATA_DIR) / f"{zip_stem}.zip"

    with zipfile.ZipFile(zip_path, "w") as zip_file:
        for source_file in (TEST_DATA_DIR / "gator_minimal").iterdir():
            zip_file.write(source_file, Path(zip_stem) / source_file.name)

    message = pykingenie_tools.import_gator_experiment(str(zip_path), "Gator Zip Example")

    experiment = server.PY_KINETICS.experiments["Gator Zip Example"]
    assert message == f"Gator experiment added from {zip_stem}."
    assert experiment.sensor_names == ["A", "B", "C", "D", "E", "F", "G", "H"]
    assert experiment.no_steps > 0
    assert len(experiment.xs[0]) > 0


def test_import_gator_experiment_accepts_relative_zip_file():
    """Testing Gator import resolves relative zip files from the active data dir."""
    zip_stem = "gator_relative_zip_case"
    zip_name = f"{zip_stem}.zip"
    zip_path = Path(server.DATA_DIR) / zip_name

    with zipfile.ZipFile(zip_path, "w") as zip_file:
        for source_file in (TEST_DATA_DIR / "gator_minimal").iterdir():
            zip_file.write(source_file, Path(zip_stem) / source_file.name)

    message = pykingenie_tools.import_gator_experiment(zip_name, "Gator Relative Zip Example")

    experiment = server.PY_KINETICS.experiments["Gator Relative Zip Example"]
    assert message == f"Gator experiment added from {zip_stem}."
    assert experiment.sensor_names == ["A", "B", "C", "D", "E", "F", "G", "H"]
    assert experiment.no_steps > 0
    assert len(experiment.xs[0]) > 0


def test_import_kingenie_surface_csv_accepts_relative_and_absolute_paths():
    """Testing KinGenie CSV import uses real simulation CSV files."""
    csv_name = "single_cycle_kingenie.csv"
    csv_path = Path(server.DATA_DIR) / csv_name
    shutil.copy2(TEST_DATA_DIR / csv_name, csv_path)

    relative_message = pykingenie_tools.import_kingenie_surface_csv(csv_name, "CSV Experiment")
    absolute_message = pykingenie_tools.import_kingenie_surface_csv(str(csv_path), "CSV Experiment")

    experiment = server.PY_KINETICS.experiments["CSV Experiment"]
    duplicate_experiment = server.PY_KINETICS.experiments["CSV Experiment1"]
    assert relative_message == f"Experiment added from {csv_name}."
    assert absolute_message == f"Experiment added from {csv_path}."
    assert pykingenie_tools.list_experiment_names() == ["CSV Experiment", "CSV Experiment1"]
    assert experiment.sensor_names == ["sim. sensor 1"]
    assert duplicate_experiment.sensor_names == ["sim. sensor 1"]
    assert len(experiment.xs[0]) > 0
    assert len(experiment.ligand_conc_df) == 8


def test_numeric_experiment_id_and_reference_index_use_loaded_octet_data():
    """Testing numeric selectors operate on the real loaded experiment."""
    pykingenie_tools.load_octet_example()
    expected_reference = server.PY_KINETICS.experiments["Example Experiment"].sensor_names[0]

    association_message = pykingenie_tools.align_association(experiment_id="1")
    dissociation_message = pykingenie_tools.align_dissociation(experiment_id="1")
    subtraction_message = pykingenie_tools.subtract_reference(experiment_id="1", reference_sensor="1")

    assert "Association phase aligned for experiment: Example Experiment" in association_message
    assert "Dissociation phase aligned for experiment: Example Experiment" in dissociation_message
    assert f"Reference sensor '{expected_reference}' subtracted" in subtraction_message
    assert expected_reference in server.PY_KINETICS.experiments["Example Experiment"].sensor_names


def test_inter_step_correction():
    """Testing inter-step correction runs on a real loaded experiment."""
    pykingenie_tools.load_octet_example()

    bli = server.PY_KINETICS.experiments["Example Experiment"]

    assoc_idx = bli.df_steps.index[bli.df_steps['Type'] == 'ASSOC'].to_numpy()[0]

    assert assoc_idx == 11
    non_assoc_idx = assoc_idx + 1

    ys_ori = copy.deepcopy(bli.ys.copy())
    
    ys_ori_assoc = ys_ori[0][assoc_idx]
    ys_ori_not_assoc = ys_ori[0][non_assoc_idx]

    message = pykingenie_tools.inter_step_correction(
        experiment_id="1",
        npoints=2,
        in_place=False,  # Change to False to test not in place
        new_names=True, 
        sensor_names=["A1"]
    )

    assert "Inter-step correction (shift association) done for experiment: Example Experiment" in message
    assert "A1" in message

    # Extract the new ys after inter-step correction
    ys_new= copy.deepcopy(bli.ys.copy())
    ys_new_assoc = ys_new[-1][assoc_idx]

    # Verify both are numpy arrays
    assert isinstance(ys_new_assoc, np.ndarray), "The new ys should be a numpy array."

    assert not np.array_equal(ys_ori_assoc, ys_new_assoc), "The ASSOC step should have been corrected by the inter-step correction."
    
    ys_new_not_assoc = ys_new[-1][non_assoc_idx]
    assert np.array_equal(ys_ori_not_assoc, ys_new_not_assoc), "The non-ASSOC step should not have been modified by the inter-step correction."
    


def test_invalid_experiment_selectors_return_not_found_messages():
    """Testing invalid experiment selectors report the expected error text."""
    pykingenie_tools.load_octet_example()

    expected = "Experiment with index 99 not found in kingenie."

    assert pykingenie_tools.align_association(experiment_id="99") == expected
    assert pykingenie_tools.subtract_reference(experiment_id="99") == expected
    assert pykingenie_tools.subtract_experiment(experiment_id="99", reference_experiment_id="1") == expected
    assert pykingenie_tools.subtract_experiment(experiment_id="1", reference_experiment_id="99") == expected
    assert pykingenie_tools.subtract_sensor_columns(experiment_id="99") == expected
    assert pykingenie_tools.align_dissociation(experiment_id="99") == expected
    with pytest.raises(KeyError, match=expected):
        pykingenie_tools.list_experiment_attributes("99")


def test_invalid_reference_selectors_return_not_found_messages():
    """Testing invalid reference selectors report the expected error text."""
    pykingenie_tools.load_octet_example()

    assert (
        pykingenie_tools.subtract_reference(experiment_id="Example Experiment", reference_sensor="99")
        == "Reference sensor '99' not found in the list of sensors for experiment 'Example Experiment'."
    )
    assert pykingenie_tools.subtract_reference(
        experiment_id="Example Experiment", reference_sensor="missing"
    ) == "Reference sensor 'missing' not found in the list of sensors for experiment 'Example Experiment'."


def test_experiment_properties_and_attributes_reflect_loaded_data():
    """Testing property and attribute tools inspect a real loaded experiment."""
    pykingenie_tools.load_octet_example()

    sensor_names = pykingenie_tools.list_experiment_properties("sensor_names")
    attributes = pykingenie_tools.list_experiment_attributes("1")
    loaded_sensor_names = server.PY_KINETICS.experiments["Example Experiment"].sensor_names

    assert sensor_names == [loaded_sensor_names]
    assert attributes["sensor_names"] == loaded_sensor_names
    assert set(loaded_sensor_names) == {"A1", "B1", "C1", "D1", "E1", "F1", "G1", "H1"}
    assert "sensor_names_unique" in attributes


def test_align_then_subtract_reference_runs_real_workflow():
    """Testing separate alignment and subtraction calls mutate the experiment."""
    pykingenie_tools.load_octet_example()

    alignment_message = pykingenie_tools.align_association(experiment_id="Example Experiment")
    subtraction_message = pykingenie_tools.subtract_reference(
        experiment_id="Example Experiment", reference_sensor="H1"
    )

    sensor_names = server.PY_KINETICS.experiments["Example Experiment"].sensor_names
    assert "Association phase aligned for experiment: Example Experiment" in alignment_message
    assert "Reference sensor 'H1' subtracted" in subtraction_message
    assert "G1 - H1" in sensor_names
    assert "H1" in sensor_names


def test_subtract_experiment_runs_real_surface_experiment_subtraction():
    """Testing experiment subtraction uses PyKinGenie's real Octet traces."""
    pykingenie_tools.load_octet_example()
    pykingenie_tools.import_octet_experiment(
        str(get_example_data_root() / "test_bli_folder"),
        "Reference Experiment",
    )

    message = pykingenie_tools.subtract_experiment(
        experiment_id="Example Experiment",
        reference_experiment_id="Reference Experiment",
    )

    experiment = server.PY_KINETICS.experiments["Example Experiment"]
    assert "Experiment 'Reference Experiment' subtracted" in message
    assert "A1 - A1" in experiment.sensor_names
    np.testing.assert_allclose(experiment.ys[experiment.sensor_names.index("A1 - A1")][0], 0, atol=1e-12)


def test_subtract_experiment_rejects_inplace_self_subtraction():
    pykingenie_tools.load_octet_example()
    with pytest.raises(ToolError, match="from itself"):
        pykingenie_tools.subtract_experiment("1", "1")


def test_subtract_experiment_with_single_sensor_reference_zeroes_first_trace_only():
    """Testing subtraction with only the first reference sensor modifies all traces against that sensor."""
    pykingenie_tools.load_octet_example()
    pykingenie_tools.import_octet_experiment(
        str(get_example_data_root() / "test_bli_folder"),
        "Reference Experiment",
    )

    target_experiment = server.PY_KINETICS.experiments["Example Experiment"]
    reference_experiment = server.PY_KINETICS.experiments["Reference Experiment"]

    reference_experiment.sensor_names = reference_experiment.sensor_names[:1]
    reference_experiment.xs = reference_experiment.xs[:1]
    reference_experiment.ys = reference_experiment.ys[:1]

    if hasattr(reference_experiment, "sensor_names_unique"):
        reference_experiment.sensor_names_unique = reference_experiment.sensor_names_unique[:1]
    if hasattr(reference_experiment, "ligand_conc_df"):
        reference_experiment.ligand_conc_df = reference_experiment.ligand_conc_df[
            reference_experiment.ligand_conc_df["Sensor"].isin(reference_experiment.sensor_names)
        ].copy()

    message = pykingenie_tools.subtract_experiment(
        experiment_id="Example Experiment",
        reference_experiment_id="Reference Experiment",
    )

    assert "Experiment 'Reference Experiment' subtracted" in message

    first_sensor_index = target_experiment.sensor_names.index("A1 - A1")
    np.testing.assert_allclose(target_experiment.ys[first_sensor_index][0], 0, atol=1e-12)

    non_zero_other_traces = []
    for sensor_name, sensor_traces in zip(target_experiment.sensor_names, target_experiment.ys):
        if sensor_name == "A1 - A1":
            continue
        sensor_max = max(float(np.max(np.abs(step_trace))) for step_trace in sensor_traces)
        non_zero_other_traces.append(sensor_max > 0)

    assert all(non_zero_other_traces)


def test_subtract_experiment_with_reference_missing_first_three_steps_still_yields_zero_traces():
    """Requirement test: trimming first 3 reference steps should zero only baseline before association, 
    assoc. & dissociation traces."""
    pykingenie_tools.load_octet_example()
    pykingenie_tools.import_octet_experiment(
        str(get_example_data_root() / "test_bli_folder"),
        "Reference Experiment",
    )

    target_experiment = server.PY_KINETICS.experiments["Example Experiment"]
    reference_experiment = server.PY_KINETICS.experiments["Reference Experiment"]

    for sensor_index in range(len(reference_experiment.xs)):
        reference_experiment.xs[sensor_index] = reference_experiment.xs[sensor_index][3:]
        reference_experiment.ys[sensor_index] = reference_experiment.ys[sensor_index][3:]

    reference_experiment.df_steps = reference_experiment.df_steps.iloc[3:].reset_index(drop=True)
    ys_before = copy.deepcopy(target_experiment.ys)

    message = pykingenie_tools.subtract_experiment(
        experiment_id="Example Experiment",
        reference_experiment_id="Reference Experiment",
    )

    assert "Experiment 'Reference Experiment' subtracted" in message

    assoc_indices = target_experiment.df_steps.index[target_experiment.df_steps["Type"] == "ASSOC"].tolist()
    assert assoc_indices

    bl_indices = [x - 1 for x in assoc_indices]
    diss_indices = [x + 1 for x in assoc_indices]

    useful_indices = bl_indices + assoc_indices + diss_indices

    for sensor_index, sensor_traces in enumerate(target_experiment.ys):
        for step_index, step_trace in enumerate(sensor_traces):
            if step_index in useful_indices:
                np.testing.assert_allclose(step_trace, 0, atol=1e-12)
            else:
                np.testing.assert_allclose(step_trace, ys_before[sensor_index][step_index], atol=1e-12)


def test_subtract_sensor_columns_runs_real_surface_column_subtraction():
    """Testing column subtraction calls PyKinGenie's surface experiment method."""
    experiment = SurfaceBasedExperiment("Column Experiment", "synthetic_surface")
    experiment.df_steps = pd.DataFrame({"Type": ["ASSOC"]})
    experiment.sensor_names = ["A1", "A2", "B1", "B2"]
    experiment.xs = [[np.array([0.0, 1.0])]] * 4
    experiment.ys = [
        [np.array([1.0, 2.0])],
        [np.array([0.25, 0.75])],
        [np.array([3.0, 5.0])],
        [np.array([1.0, 1.5])],
    ]
    experiment.ligand_conc_df = pd.DataFrame(
        {
            "Sensor": experiment.sensor_names,
            "SampleID": ["Sample A", "Sample A", "Sample B", "Sample B"],
        }
    )
    experiment.traces_loaded = True
    experiment.create_unique_sensor_names()
    server.PY_KINETICS.add_experiment(experiment, "Column Experiment")

    message = pykingenie_tools.subtract_sensor_columns(
        experiment_id="Column Experiment",
        sensors_column_one=1,
        sensors_column_two=2,
    )

    assert "Subtracted A2 from A1" in message
    assert "Subtracted B2 from B1" in message
    assert experiment.sensor_names == ["A1 - A2", "A2", "B1 - B2", "B2"]
    np.testing.assert_allclose(experiment.ys[0][0], [0.75, 1.25])
    np.testing.assert_allclose(experiment.ys[2][0], [2.0, 3.5])


def test_xy_sample_plate_plot_accepts_experiment_name():
    """Testing XY sample plate plotting accepts a real experiment name."""
    pykingenie_tools.load_octet_example()

    image_path = _saved_path_from_message(
        plotting_xy_tools.plot_sample_plate_info(
            experiment_id="Example Experiment",
        )
    )

    assert image_path.is_file()


def test_xy_config_tools_update_only_provided_fields():
    """Testing XY config tools keep unspecified fields and reset to defaults."""
    plot_config = plotting_xy_tools.update_xy_plot_config(plot_width=700, x_range=[0, 100])
    assert plot_config["plot_width"] == 700
    assert plot_config["x_range"] == (0.0, 100.0)
    assert plot_config["plot_height"] is None

    plot_config = plotting_xy_tools.update_xy_plot_config(plot_type="SVG")
    assert plot_config["plot_width"] == 700
    assert plot_config["plot_type"] == "svg"

    plot_config = plotting_xy_tools.update_xy_plot_config(palette="Blues")
    assert plot_config["palette"] == "blues"
    assert plot_config["plot_width"] == 700

    axis_config = plotting_xy_tools.update_xy_axis_config(x_bounds="data", y_label="Shift (nm)")
    assert axis_config["x_bounds"] == "data"
    assert axis_config["y_label"] == "Shift (nm)"

    assert plotting_xy_tools.update_xy_layout_config(ncols=2)["ncols"] == 2
    assert plotting_xy_tools.update_xy_legend_config(loc="lower left")["loc"] == "lower left"
    assert plotting_xy_tools.update_xy_trace_config(show_fit=False)["show_fit"] is False

    configs = plotting_xy_tools.get_xy_plot_configs()
    assert set(configs) == {"plot_config", "axis_config", "layout_config", "legend_config", "trace_config"}
    assert configs["plot_config"]["plot_width"] == 700

    assert plotting_xy_tools.update_xy_plot_config(x_range=[])["x_range"] is None

    plotting_xy_tools.reset_xy_plot_configs()
    configs = plotting_xy_tools.get_xy_plot_configs()
    assert configs["plot_config"]["plot_width"] is None
    assert configs["plot_config"]["palette"] is None
    assert configs["trace_config"]["show_fit"] is None


def test_xy_config_tools_reject_invalid_values_without_changing_config():
    """Testing invalid XY settings raise and keep the previous configuration."""
    plotting_xy_tools.update_xy_plot_config(plot_width=700)

    with pytest.raises(ToolError, match="plot_width"):
        plotting_xy_tools.update_xy_plot_config(plot_width=0)
    with pytest.raises(ToolError, match="plot_type"):
        plotting_xy_tools.update_xy_plot_config(plot_type="gif")
    with pytest.raises(ToolError, match="palette"):
        plotting_xy_tools.update_xy_plot_config(palette="magma")
    with pytest.raises(ToolError, match="opacity"):
        plotting_xy_tools.update_xy_trace_config(opacity=2)

    assert plotting_xy_tools.get_xy_plot_configs()["plot_config"]["plot_width"] == 700
    assert plotting_xy_tools.get_xy_plot_configs()["trace_config"]["opacity"] == 1


@pytest.mark.asyncio
async def test_xy_plot_tools_save_image_and_html_for_real_octet_data():
    """Testing XY plot tools produce real image and HTML artifacts."""
    _load_example_and_selected_fitting()
    await pykingenie_tools.run_steady_state_fitting()

    paths = [
        _saved_path_from_message(plotting_xy_tools.plot_sample_plate_info(experiment_id="1", save_html=True)),
        _saved_path_from_message(await plotting_xy_tools.plot_traces_with_all_steps(save_html=True)),
        _saved_path_from_message(await plotting_xy_tools.plot_steady_state(save_html=True)),
        _saved_path_from_message(await plotting_xy_tools.plot_kinetic_traces(save_html=True)),
    ]

    for image_path in paths:
        assert image_path.suffix == ".png"
        assert image_path.is_file()
        assert image_path.with_suffix(".html").is_file()


@pytest.mark.asyncio
async def test_xy_plot_tools_use_shared_config_format_and_legends():
    """Testing XY plots follow the configured format and legend selection."""
    pykingenie_tools.load_octet_example()
    plotting_xy_tools.update_xy_plot_config(plot_type="svg", plot_width=600, plot_height=400)

    legends = pykingenie_tools.get_legends_table()
    for row in legends[1:]:
        row["Show"] = False

    image_path = _saved_path_from_message(
        await plotting_xy_tools.plot_traces_with_all_steps(legends_df=json.dumps(legends))
    )

    assert image_path.suffix == ".svg"
    assert image_path.is_file()
    assert not image_path.with_suffix(".html").exists()


def test_xy_plots_saved_in_the_same_second_get_unique_names():
    """Testing repeated XY plots do not overwrite each other."""
    pykingenie_tools.load_octet_example()

    with patch.object(pykingenie_tools, "current_hour_min_sec", return_value="12-00-00"):
        first = _saved_path_from_message(plotting_xy_tools.plot_sample_plate_info(save_html=True))
        second = _saved_path_from_message(plotting_xy_tools.plot_sample_plate_info(save_html=True))

    assert first != second
    assert second.stem == first.stem + "_2"
    for image_path in (first, second):
        assert image_path.is_file()
        assert image_path.with_suffix(".html").is_file()


def test_xy_sample_plate_plot_reports_missing_experiment():
    """Testing XY sample plate plotting reports unknown experiments."""
    pykingenie_tools.load_octet_example()

    assert (
        plotting_xy_tools.plot_sample_plate_info(experiment_id="99")
        == "Experiment with index 99 not found in kingenie."
    )


def test_initiate_fitting_datasets_rejects_invalid_json_without_resetting_fits():
    """Testing invalid JSON is reported and leaves the existing fits in place."""
    _load_example_and_selected_fitting()
    fittings = dict(pykingenie_tools.PY_KINETICS.fittings)

    with pytest.raises(ToolError, match="not valid JSON"):
        pykingenie_tools.initiate_fitting_datasets("not valid json")

    assert pykingenie_tools.PY_KINETICS.fittings == fittings


def test_initiate_fitting_datasets_uses_default_table_without_metadata():
    """Testing missing metadata fits every positive-concentration trace."""
    pykingenie_tools.load_octet_example()

    message = pykingenie_tools.initiate_fitting_datasets()

    assert "Fitting datasets generated with the following names:" in message
    assert pykingenie_tools.PY_KINETICS.fittings_names


def test_sample_info_table_keeps_experiment_for_single_experiment():
    """Testing the sample table names its experiment when only one is loaded."""
    pykingenie_tools.load_octet_example()

    rows = pykingenie_tools.obtain_sample_info_table()

    assert {row["Experiment"] for row in rows} == {"Example Experiment"}


@pytest.mark.parametrize(
    ("change", "match"),
    [
        ({"Select": "yes"}, "Select must be true or false"),
        ({"[Analyte] (μM)": -1.0}, "nonnegative analyte concentration"),
        ({"[Analyte] (μM)": float("nan")}, "nonnegative analyte concentration"),
        ({"Sensor": " "}, "Sensor must not be empty"),
        ({"Smax_ID": 1.5}, "Smax_ID must be an integer"),
        ({"Replicate": 0}, "Replicate must be an integer of at least 1"),
        ({"Experiment": "Missing"}, "experiment 'Missing' is not loaded"),
        ({"Sensor": "Z9"}, "no loaded experiment contains sensor 'Z9'"),
    ],
)
def test_initiate_fitting_datasets_rejects_invalid_rows_before_resetting_fits(change, match):
    """Testing invalid sample rows are reported by row and keep existing fits."""
    df = _load_example_and_selected_fitting()
    fittings = dict(pykingenie_tools.PY_KINETICS.fittings)
    rows = df.to_dict(orient="records")
    rows[0].update(change)

    with pytest.raises(ToolError, match=rf"Sample row 1 \(wt - imd\): .*{re.escape(match)}"):
        pykingenie_tools.initiate_fitting_datasets(rows)

    assert pykingenie_tools.PY_KINETICS.fittings == fittings


def test_initiate_fitting_datasets_requires_a_positive_selected_trace():
    """Testing tables with only references or unselected rows are rejected."""
    pykingenie_tools.load_octet_example()
    rows = pykingenie_tools.obtain_sample_info_table()
    for row in rows:
        row["Select"] = row["[Analyte] (μM)"] == 0

    with pytest.raises(ToolError, match="Select at least one trace"):
        pykingenie_tools.initiate_fitting_datasets(rows)

    with pytest.raises(ToolError, match="at least one selected"):
        pykingenie_tools.initiate_fitting_datasets([])


def test_initiate_fitting_datasets_accepts_rows_without_experiment():
    """Testing rows without Experiment are matched to the one loaded experiment."""
    df = _load_example_and_selected_fitting()
    expected = list(pykingenie_tools.PY_KINETICS.fittings_names)

    rows = df.drop(columns=["Experiment", "Replicate"]).to_dict(orient="records")
    pykingenie_tools.initiate_fitting_datasets(rows)

    assert pykingenie_tools.PY_KINETICS.fittings_names == expected


def test_initiate_fitting_datasets_requires_experiment_for_ambiguous_rows():
    """Testing traces found in several experiments need an Experiment value."""
    pykingenie_tools.load_octet_example()
    pykingenie_tools.import_octet_experiment_base(
        folder=str(Path(server.EXAMPLE_DATA_DIR) / "test_bli_folder"), exp_name="Copy"
    )
    rows = [row for row in pykingenie_tools.obtain_sample_info_table()
            if row["Experiment"] == "Copy" and row["SampleID"] == "wt - imd"]

    pykingenie_tools.initiate_fitting_datasets(rows)
    assert pykingenie_tools.PY_KINETICS.fittings_names
    assert pykingenie_tools.initiate_fitting_datasets()

    for row in rows:
        del row["Experiment"]
    with pytest.raises(ToolError, match="matches several experiments"):
        pykingenie_tools.initiate_fitting_datasets(rows)


@pytest.mark.asyncio
async def test_fits_keep_the_results_of_the_other_fit_type():
    """Testing kinetic and steady-state fits do not erase each other's results."""
    _load_example_and_selected_fitting()
    fitting = next(iter(pykingenie_tools.PY_KINETICS.fittings.values()))

    await pykingenie_tools.run_steady_state_fitting(steady_state_model="two_to_one")
    steady_state_params = fitting.fit_params_ss.copy()

    await pykingenie_tools.run_kinetics_fitting()
    steady = next(iter(pykingenie_tools.family_view(server.PY_KINETICS, "steady_state").fittings.values()))
    pd.testing.assert_frame_equal(steady.fit_params_ss, steady_state_params)
    assert steady.signal_ss_fit is not None
    assert steady.fit_params_ss_bounds is not None
    assert steady.df_fit_ci95_details is not None
    assert fitting.fit_params_ss is None
    kinetic_params = fitting.fit_params_kinetics.copy()

    await pykingenie_tools.run_steady_state_fitting()
    kinetic = next(iter(pykingenie_tools.family_view(server.PY_KINETICS, "kinetics").fittings.values()))
    pd.testing.assert_frame_equal(kinetic.fit_params_kinetics, kinetic_params)
    assert kinetic.signal_assoc_fit is not None
    assert kinetic.fit_params_kinetics_bounds is not None
    assert fitting.fit_params_kinetics is None


@pytest.mark.asyncio
async def test_get_fitting_parameters_returns_both_fit_types():
    """Testing fitted parameters are labeled by fit type and dataset."""
    assert pykingenie_tools.get_fitting_parameters() == []

    _load_example_and_selected_fitting()
    assert pykingenie_tools.get_fitting_parameters() == []

    await pykingenie_tools.run_steady_state_fitting()
    await pykingenie_tools.run_kinetics_fitting()
    records = pykingenie_tools.get_fitting_parameters()

    assert {record["Fit type"] for record in records} == {"Kinetics", "Steady-state"}
    assert {record["Dataset"] for record in records} == set(pykingenie_tools.PY_KINETICS.fittings_names)
    json.dumps(records, allow_nan=False)


@pytest.mark.asyncio
async def test_get_correlation_matrices_returns_both_fit_types():
    """Testing correlation matrices are returned per dataset and kept across fit types."""
    with pytest.raises(ValueError, match="kind must be"):
        pykingenie_tools.get_correlation_matrices("equilibrium")
    with pytest.raises(RuntimeError, match="initiate_fitting_datasets"):
        pykingenie_tools.get_correlation_matrices()

    _load_example_and_selected_fitting()
    with pytest.raises(RuntimeError, match="run_kinetics_fitting"):
        pykingenie_tools.get_correlation_matrices()

    await pykingenie_tools.run_kinetics_fitting()
    await pykingenie_tools.run_steady_state_fitting()

    for kind, first_params in (("kinetics", ["Kd [µM]", "k_off [1/s]"]), ("steady_state", ["Kd [µM]"])):
        matrices = pykingenie_tools.get_correlation_matrices(kind)
        assert set(matrices) == set(pykingenie_tools.PY_KINETICS.fittings_names)
        for result in matrices.values():
            params, matrix = result["parameters"], np.array(result["matrix"], dtype=float)
            assert params[:len(first_params)] == first_params
            assert matrix.shape == (len(params), len(params))
            np.testing.assert_allclose(matrix, matrix.T)
            np.testing.assert_allclose(np.diag(matrix), 1.0)
        json.dumps(matrices, allow_nan=False)


@pytest.mark.asyncio
async def test_export_tools_return_datasets_and_fitted_curves():
    """Testing export tools report and return each kind of fitting data."""
    assert export_tools.get_export_availability() == {
        "datasets": False, "kinetic-curves": False, "steady-state-curves": False,
    }
    assert export_tools.get_export_data("datasets") == []

    _load_example_and_selected_fitting()
    assert export_tools.get_export_availability() == {
        "datasets": True, "kinetic-curves": False, "steady-state-curves": False,
    }
    assert export_tools.get_export_data("kinetic-curves") == []

    await pykingenie_tools.run_steady_state_fitting()
    await pykingenie_tools.run_kinetics_fitting()
    assert all(export_tools.get_export_availability().values())

    datasets = pd.DataFrame(export_tools.get_export_data("datasets"))
    curves = pd.DataFrame(export_tools.get_export_data("kinetic-curves"))
    steady_state = pd.DataFrame(export_tools.get_export_data("steady-state-curves"))

    trace_columns = {"Dataset", "Trace", "ID", "Smax_ID", "Type", "Time", "Signal",
                     "Analyte_concentration_micromolar"}
    assert set(datasets.columns) == trace_columns
    assert set(curves.columns) == trace_columns
    assert set(datasets["Type"]) == {"Association", "Dissociation"}
    assert datasets["Trace"].nunique() == 7  # The zero-concentration reference is left out.
    assert set(steady_state.columns) == {"Dataset", "Smax_ID", "Type", "Signal",
                                         "Analyte_concentration_micromolar"}
    assert len(steady_state) > 0

    with pytest.raises(ToolError, match="Unknown data export"):
        export_tools.get_export_data("plots")


def _fake_fitting(**changes):
    """Build a minimal fitting object with two traces and one Smax group."""
    fit = SimpleNamespace(
        time_assoc_lst=[np.array([0.0, 1.0]), np.array([0.0, 1.0])],
        assoc_lst=[np.array([0.1, 0.2]), np.array([0.3, np.nan])],
        time_disso_lst=[np.array([2.0]), np.array([2.0])],
        disso_lst=[np.array([0.2]), np.array([0.4])],
        lig_conc_lst=[1.0, 2.0],
        smax_id=[0, 0],
        names=["Sample"],
        signal_assoc_fit=None,
        signal_disso_fit=None,
        signal_ss_fit=None,
        lig_conc_lst_per_id=[[1.0, 2.0]],
    )
    for key, value in changes.items():
        setattr(fit, key, value)
    return fit


def _use_fake_fittings(monkeypatch, **fittings):
    analyzer = SimpleNamespace(fittings=fittings, fittings_names=list(fittings))
    analyzer.surface_results = lambda kind, **kwargs: analyzer
    monkeypatch.setattr(pykingenie_tools, "PY_KINETICS", analyzer)


def test_export_data_labels_traces_and_skips_missing_curves(monkeypatch):
    """Testing per-trace names, partial fits and non-finite values in exports."""
    fit = _fake_fitting(
        names=["First", "Second"],
        signal_assoc_fit=[np.array([0.1, 0.2]), None],
        signal_ss_fit=None,
    )
    del fit.smax_id
    _use_fake_fittings(monkeypatch, fit=fit, unfitted=_fake_fitting())

    datasets = export_tools.get_export_data("datasets")
    assert {row["ID"] for row in datasets if row["Dataset"] == "fit"} == {"First", "Second"}
    assert {row["ID"] for row in datasets if row["Dataset"] == "unfitted"} == {"Sample"}
    second_trace = [row["Signal"] for row in datasets
                    if row["Dataset"] == "fit" and row["Trace"] == 2 and row["Type"] == "Association"]
    assert second_trace == [0.3, None]
    assert all(type(row["Time"]) is float for row in datasets)

    curves = export_tools.get_export_data("kinetic-curves")
    assert {(row["Dataset"], row["Trace"]) for row in curves} == {("fit", 1)}

    assert export_tools.get_export_data("steady-state-curves") == []


@pytest.mark.parametrize(
    ("kind", "changes", "match"),
    [
        ("datasets", {"lig_conc_lst": [1.0]}, "Association data has inconsistent trace lengths"),
        ("datasets", {"smax_id": [0]}, "Trace and Smax group counts do not match"),
        ("kinetic-curves", {"signal_assoc_fit": [np.array([0.1]), np.array([0.2])]},
         "Fitted curve time and signal lengths do not match"),
        ("steady-state-curves", {"signal_ss_fit": [np.array([0.1, 0.2])], "lig_conc_lst_per_id": None},
         "Steady-state curves have inconsistent group lengths"),
        ("steady-state-curves", {"signal_ss_fit": [np.array([0.1])]},
         "Steady-state concentrations and signals do not match"),
    ],
)
def test_export_data_reports_inconsistent_fitting_data(monkeypatch, kind, changes, match):
    """Testing inconsistent fitting objects are reported instead of misread."""
    _use_fake_fittings(monkeypatch, fit=_fake_fitting(**changes))

    with pytest.raises(ToolError, match=match):
        export_tools.get_export_data(kind)


def test_initiate_fitting_datasets_rejects_a_column_missing_from_one_row():
    """Testing a column present in other rows cannot be left out of one row."""
    df = _load_example_and_selected_fitting()
    rows = df.to_dict(orient="records")
    del rows[1]["Replicate"]

    with pytest.raises(ToolError, match=r"Sample row 2 \(wt - imd\): Replicate is missing from this row"):
        pykingenie_tools.initiate_fitting_datasets(rows)


@pytest.mark.asyncio
async def test_split_fitting_tools_support_real_two_to_one_model():
    """Testing split fitting tools support PyKinGenie's real two-to-one model."""
    _load_example_and_selected_fitting()

    steady_state_message = await pykingenie_tools.run_steady_state_fitting(
        steady_state_model="two_to_one",
        fit_sigma=False,
    )
    _assert_fit_message(
        steady_state_message, "Steady-state fitting submitted with model: two_to_one, fit sigma: False."
    )

    _load_example_and_selected_fitting()
    kinetics_message = await pykingenie_tools.run_kinetics_fitting(
        fitting_model="two_to_one",
        fit_sigma=False,
    )

    _assert_fit_message(
        kinetics_message,
        "Kinetics fitting submitted with model: two_to_one, "
        "region: association_dissociation, linked Smax: False, fit sigma: False.",
    )


@pytest.mark.asyncio
async def test_create_export_df_returns_real_raw_and_fitted_traces():
    """Testing export DataFrame returns real raw and fitted surface traces."""
    _load_example_and_selected_fitting()

    raw_records = pykingenie_tools.create_export_df()
    raw_df = pd.DataFrame(raw_records)

    await pykingenie_tools.run_kinetics_fitting()
    fitted_records = pykingenie_tools.create_export_df(export_type="fitted")
    fitted_df = pd.DataFrame(fitted_records)

    expected_columns = {
        "Time",
        "Signal",
        "Analyte_concentration_micromolar",
        "Type",
        "ID", "Fitting", "Cycle_ID", "Trace", "Injection_concentration_micromolar",
    }
    assert set(raw_df.columns) == expected_columns
    assert set(fitted_df.columns) == expected_columns
    assert {"Association", "Dissociation"} <= set(raw_df["Type"])
    assert {"Association", "Dissociation"} <= set(fitted_df["Type"])
    assert len(raw_df) > 0
    assert len(fitted_df) > 0

    with pytest.raises(ValueError, match="export_type"):
        pykingenie_tools.create_export_df(export_type="unknown")


def test_fitting_result_tools_report_empty_states_clearly():
    """Testing result/export tools reject missing fitting state with clear errors."""
    with pytest.raises(RuntimeError, match="No fitting datasets are available"):
        pykingenie_tools.get_kinetics_fitting_results()

    with pytest.raises(RuntimeError, match="No fitting datasets are available"):
        pykingenie_tools.create_export_df()

    _load_example_and_selected_fitting()

    with pytest.raises(RuntimeError, match="No kinetic fitting results are available"):
        pykingenie_tools.get_kinetics_fitting_results()

    with pytest.raises(RuntimeError, match="No fitted kinetic traces are available"):
        pykingenie_tools.create_export_df(export_type="fitted")


@pytest.mark.asyncio
async def test_run_steady_state_fitting_rejects_unsupported_real_model():
    """Testing steady-state fitting rejects PyKinGenie unsupported models."""
    with pytest.raises(ValueError, match="Unknown steady-state fitting model"):
        await pykingenie_tools.run_steady_state_fitting(steady_state_model="one_to_one_mtl")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("kwargs", "match"),
    [
        (
            {"fitting_model": "unknown"},
            "Unknown kinetic fitting model",
        ),
        (
            {
                "fitting_model": "one_to_one_mtl",
                "fitting_region": "association",
            },
            "does not support region",
        ),
        (
            {
                "fitting_model": "one_to_one_if",
                "fitting_region": "dissociation",
            },
            "does not support region",
        ),
        (
            {
                "fitting_model": "two_to_one",
                "fitting_region": "association",
            },
            "does not support region",
        ),
    ],
)
async def test_run_kinetics_fitting_rejects_unsupported_real_model_region_combinations(
    kwargs,
    match,
):
    """Testing kinetic fitting rejects PyKinGenie unsupported fitting selections."""
    with pytest.raises(ValueError, match=match):
        await pykingenie_tools.run_kinetics_fitting(**kwargs)


@pytest.mark.asyncio
async def test_mcp_server():
    """Testing MCP server."""
    async with Client(mcp) as client:
        result = await client.call_tool("print_data_dir", {})
        assert _result_data(result) == server.DATA_DIR

        result = await client.call_tool("load_octet_example", {})
        assert "Octet experiment added from" in _result_data(result)

        result = await client.call_tool("get_legends_table", {})
        legends = _result_data(result)
        df = pd.DataFrame(legends)

        assert isinstance(df, pd.DataFrame)
        assert set(df.columns) == {"Internal_ID", "Color", "Legend", "Show"}
        assert set(df["Legend"]) == {"A1", "B1", "C1", "D1", "E1", "F1", "G1", "H1"}

        result = await client.call_tool(
            "plot_traces_with_all_steps",
            {"legends_df": legends},
        )

        assert "Plot saved to" in _result_data(result)

        result = await client.call_tool("list_experiment_names", {})

        assert _result_data(result) == ["Example Experiment"]

        result = await client.call_tool("align_association", {"experiment_id": "Example Experiment"})

        assert "Association phase aligned for experiment" in _result_data(result)

        result = await client.call_tool("align_dissociation", {
            "experiment_id": "Example Experiment",
            "npoints": 10
        })

        assert "Dissociation phase aligned for experiment" in _result_data(result)

        result = await client.call_tool("subtract_reference", {"reference_sensor": "H1"})

        assert "Reference sensor" in _result_data(result)

        result = await client.call_tool("obtain_sample_info_table", {})

        sample_info = _result_data(result)
        df = pd.DataFrame(sample_info)

        assert isinstance(df, pd.DataFrame)
        assert set(df.columns) == {
            "Sensor",
            "[Analyte] (\u03bcM)",
            "SampleID",
            "Select",
            "Smax_ID",
            "Analyte_location",
            "Loading_location",
            "Replicate",
            "Experiment",
        }
        assert len(df) == 72
        assert "wt - imd" in set(df["SampleID"])

        # Set only the first eight rows to True
        df["Select"] = [True] * 8 + [False] * (len(df) - 8)

        sample_info_new = df.to_dict(orient="records")

        result = await client.call_tool(
            "initiate_fitting_datasets",
            {"sample_info": sample_info_new},
        )

        assert "Fitting datasets generated" in _result_data(result)

        result = await client.call_tool("update_xy_plot_config", {"plot_width": 800, "x_range": [0, 500]})
        assert _result_data(result)["plot_width"] == 800

        # The time range does not fit the logarithmic concentration axis.
        result = await client.call_tool("plot_steady_state", {})
        assert result.is_error
        assert "log" in _result_data(result)

        result = await client.call_tool("update_xy_plot_config", {"x_range": []})
        assert _result_data(result)["x_range"] is None

        for tool in ("plot_sample_plate_info", "plot_traces_with_all_steps",
                     "plot_steady_state", "plot_kinetic_traces"):
            result = await client.call_tool(tool, {})
            assert "Plot saved to" in _result_data(result)

        result = await client.call_tool("run_steady_state_fitting", {})
        _assert_fit_message(_result_data(result), "Steady-state fitting submitted with model: one_to_one.")

        result = await client.call_tool("run_kinetics_fitting", {})
        _assert_fit_message(
            _result_data(result),
            "Kinetics fitting submitted with model: one_to_one, "
            "region: association_dissociation, linked Smax: False.",
        )

        result = await client.call_tool("get_kinetics_fitting_results", {})

        results = _result_data(result)
        df = pd.DataFrame(results)
        assert isinstance(df, pd.DataFrame)
        # pykingenie >= 1.0.19 also adds a 'Concentration [\u00b5M]' column for per-trace fits.
        assert {
            "Kd [\u00b5M]",
            "k_off [1/s]",
            "Smax",
            "(Derived) k_on [1/\u00b5M/s]",
            "Name",
        } <= set(df.columns)
        assert len(df) == 7
        assert df["Name"].unique().tolist() == ["wt - imd"]

        np.testing.assert_allclose(df.loc[0, "k_off [1/s]"], 0.00235, rtol=0.01)

        result = await client.call_tool("get_fitting_parameters", {})
        assert {row["Fit type"] for row in _result_data(result)} == {"Kinetics", "Steady-state"}

        result = await client.call_tool("get_export_availability", {})
        assert all(_result_data(result).values())

        result = await client.call_tool("get_export_data", {"kind": "steady-state-curves"})
        assert len(_result_data(result)) > 0

        result = await client.call_tool("get_export_data", {"kind": "plots"})
        assert result.is_error
        assert "Unknown data export" in _result_data(result)

        result = await client.call_tool("initiate_fitting_datasets", {"sample_info": "not valid json"})
        assert result.is_error
        assert "not valid JSON" in _result_data(result)

        result = await client.call_tool("create_export_df", {"export_type": "fitted"})
        export_df = pd.DataFrame(_result_data(result))
        assert set(export_df.columns) == {
            "Time",
            "Signal",
            "Analyte_concentration_micromolar",
            "Type",
            "ID", "Fitting", "Cycle_ID", "Trace", "Injection_concentration_micromolar",
        }
        assert len(export_df) > 0

        result = await client.call_tool("calc_leave_one_out_errors")

        assert "fits" in _result_data(result)
        assert "Leave-one-out" in _result_data(result)

        result = await client.call_tool("get_leave_one_out_results")

        results = _result_data(result)
        
        df = pd.DataFrame(results)
        assert isinstance(df, pd.DataFrame)
        assert {"Kd [\u00b5M]", "k_off [1/s]", "Name"} <= set(df.columns)
        k_off_mean, k_off_std = map(float, df.loc[0, "k_off [1/s]"].split(" ± "))
        assert k_off_mean - k_off_std <= 0.00235 <= k_off_mean + k_off_std

        

@pytest.mark.asyncio
async def test_mcp_server_average_and_deletion():
    """Testing MCP server."""
    async with Client(mcp) as client:

        result = await client.call_tool("load_octet_example", {})
        assert "Octet experiment added from" in _result_data(result)

        result = await client.call_tool("average_sensors", {
            "experiment_id": "Example Experiment",
            "list_of_sensor_names": ["A1","B1"]
            })

        assert result.is_error
        assert "Different concentrations" in _result_data(result)
        # Make B1 a replicate for the successful averaging case.
        table = server.PY_KINETICS.experiments["Example Experiment"].ligand_conc_df
        doses = "Concentration_micromolar"
        table.loc[table.Sensor == "B1", doses] = table.loc[table.Sensor == "A1", doses].to_numpy()
        result = await client.call_tool("average_sensors", {"list_of_sensor_names": ["A1", "B1"]})
        assert not result.is_error
        assert "average" in _result_data(result)

        result = await client.call_tool("list_experiment_properties", {
            "variable" : "sensor_names"
        })  

        n_sensors = _result_data(result)

        assert len(n_sensors[0]) == 9

        result = await client.call_tool("delete_sensors", {
            "experiment_id": "Example Experiment",
            "list_of_sensor_names": ["A1","D1"]
        })

        assert "delete" in _result_data(result)

        result = await client.call_tool("list_experiment_properties", {
            "variable" : "sensor_names"
        })  

        n_sensors = _result_data(result)

        assert len(n_sensors[0]) == 7

@pytest.mark.asyncio
async def test_mcp_server_two_site_fit():

    """Testing MCP server."""
    async with Client(mcp) as client:

        csv_name = "simulation_KinGenie_kon-2_koff-0.1_sigma-2_plRmax-3.5_pl2_Rmax-7.csv"
        csv_path = Path(server.DATA_DIR) / csv_name
        shutil.copy2(TEST_DATA_DIR / csv_name, csv_path)

        result = await client.call_tool("import_kingenie_surface_csv", {
            "csv": csv_name,
            "exp_name": "CSV Experiment"
        })

        assert "Experiment added from" in _result_data(result)

        result = await client.call_tool("obtain_sample_info_table", {})
        sample_info = _result_data(result)
        for row in sample_info:
            row["Select"] = True

        result = await client.call_tool("initiate_fitting_datasets", {
            "sample_info": sample_info
        })
        assert "Fitting datasets generated" in _result_data(result)

        result = await client.call_tool("run_steady_state_fitting", {
            "steady_state_model": "two_to_one",
            "fit_sigma": True
            })

        _assert_fit_message(
            _result_data(result), "Steady-state fitting submitted with model: two_to_one, fit sigma: True."
        )

        result = await client.call_tool("run_kinetics_fitting", {
            "fitting_model": "two_to_one",
            "fitting_region": "association_dissociation",
            "linked_smax": False,
            "fit_sigma": True
        })

        # verify params

        fitting = next(iter(server.PY_KINETICS.fittings.values()))
        df_fit = fitting.fit_params_kinetics

        assert isinstance(df_fit, pd.DataFrame)

        # verify fitted values
        kon_true = 2.0
        koff_true = 0.1
        sigma_true = 2.0
        kd_true = koff_true / kon_true
        rmax_pl_true = 3.5
        rmax_lpl_true = 5.0

        for col in ["Kd [µM]", "k_off [1/s]", "Rmax_PL", "Rmax_LPL", "sigma", "(Derived) k_on [1/µM/s]"]:
            assert col in df_fit.columns

        kd_fit = float(df_fit["Kd [µM]"].iloc[0])
        koff_fit = float(df_fit["k_off [1/s]"].iloc[0])
        kon_fit = float(df_fit["(Derived) k_on [1/µM/s]"].iloc[0])
        sigma_fit = float(df_fit["sigma"].iloc[0])
        rmax_pl_fit = float(df_fit["Rmax_PL"].iloc[0])
        rmax_lpl_fit = float(df_fit["Rmax_LPL"].iloc[0])

        # Tolerances are moderate for this nonlinear global two-site fit.
        assert np.isclose(kd_fit, kd_true, rtol=0.1)
        assert np.isclose(koff_fit, koff_true, rtol=0.1)
        assert np.isclose(kon_fit, kon_true, rtol=0.1)
        assert np.isclose(sigma_fit, sigma_true, rtol=0.1)
        assert np.isclose(rmax_pl_fit, rmax_pl_true, rtol=0.1)
        assert np.isclose(rmax_lpl_fit, rmax_lpl_true, rtol=0.1)


@pytest.mark.asyncio
async def test_mcp_server_heterogeneous_ligand_null_grid_and_solver_failure(monkeypatch):
    """Exercise client validation and a deterministic solver failure independent of SciPy."""
    async with Client(mcp) as client:

        csv_name = "simulation_KinGenie_kon-2_koff-0.1_sigma-2_plRmax-3.5_pl2_Rmax-7.csv"
        csv_path = Path(server.DATA_DIR) / csv_name
        shutil.copy2(TEST_DATA_DIR / csv_name, csv_path)

        result = await client.call_tool("import_kingenie_surface_csv", {
            "csv": csv_name,
            "exp_name": "CSV Experiment"
        })

        assert "Experiment added from" in _result_data(result)

        result = await client.call_tool("obtain_sample_info_table", {})
        sample_info = _result_data(result)
        for row in sample_info:
            row["Select"] = True

        result = await client.call_tool("initiate_fitting_datasets", {
            "sample_info": sample_info
        })
        assert "Fitting datasets generated" in _result_data(result)

        result = await client.call_tool("run_steady_state_fitting", {
            "steady_state_model": "two_to_one_heterogeneous_ligand"
            })

        _assert_fit_message(
            _result_data(result), "Steady-state fitting submitted with model: two_to_one_heterogeneous_ligand."
        )

        def fail(**options):
            assert options["Kd1_values"] is None and options["Kd2_values"] is None
            raise RuntimeError("solver did not converge")

        fit = next(iter(server.PY_KINETICS.fittings.values()))
        monkeypatch.setattr(fit, "fit_two_site_heterogeneous_ligand_assoc_and_disso", fail)
        with pytest.warns(UserWarning, match="solver did not converge"):
            result = await client.call_tool("run_kinetics_fitting", {
                "fitting_model": "two_to_one_heterogeneous_ligand",
                "fitting_region": "association_dissociation",
                "linked_smax": False,
                "Kd1_values": None,
                "Kd2_values": None,
            })
        assert not result.is_error
        assert _result_data(result).startswith(
            "Kinetics fitting submitted with model: "
            "two_to_one_heterogeneous_ligand, region: association_dissociation, "
            "linked Smax: False, Kd1 values: None, Kd2 values: None."
        )
        assert "solver did not converge" in _result_data(result)
        [report] = _result_data(await client.call_tool("get_qc_results", {"kind": "kinetics"}))
        assert report["fit_status"] == "failed"
        assert report["postfit"]["flag"] == "not_evaluated"


@pytest.mark.asyncio
async def test_qc_mcp_configuration_reclassification_and_legacy_text(prepared):
    async with Client(mcp) as client:
        async def call(tool, **arguments):
            result = await client.call_tool(tool, arguments)
            assert not result.is_error, result.content
            data = _result_data(result)
            json.dumps(data, allow_nan=False)
            return data

        tools = {tool.name for tool in (await client.list_tools()).tools}
        assert {
            "get_qc_config", "update_qc_config", "reset_qc_config", "get_qc_results", "get_surface_qc_flags",
            "calc_rss_errors", "get_rss_results", "check_kinetics_fit_rmse", "check_inter_step_correction",
        } <= tools
        defaults = await call("get_qc_config")
        assert all(settings["enabled"] for settings in defaults.values())
        legacy = await call("run_kinetics_fitting")
        assert isinstance(legacy, str) and "Kinetics fitting submitted" in legacy
        before = await call("get_fitting_parameters")
        changed = await call("update_qc_config", stage="postfit", settings={
            "rmse_warn_threshold_percent": 0.0001, "rmse_fail_threshold_percent": None,
        })
        assert changed["settings"]["rmse_fail_threshold_percent"] is None
        invalid = await client.call_tool("update_qc_config", {
            "stage": "postfit", "settings": {"rmse_min_signal_to_noise": -1},
        })
        assert invalid.is_error
        assert (await call("get_qc_config", stage="postfit"))["postfit"]["settings"] == changed["settings"]
        [report] = await call("get_qc_results", kind="kinetics")
        assert report["submission"]["postfit"]["flag"] == "pass"
        assert report["postfit"]["flag"] == "warn"
        assert report["posterror"]["flag"] == "not_evaluated"
        assert "curves" not in report["prefit"] and "nrmse" not in report["postfit"]
        assert await call("get_fitting_parameters") == before
        assert not await call("get_rss_results")
        [diagnostic] = await call("check_kinetics_fit_rmse")
        assert diagnostic["Flag"] == "warn" and diagnostic["Flagged curves"]
        assert await call("reset_qc_config") == defaults
        [restored] = await call("get_qc_results", kind="kinetics", stage="postfit")
        assert restored["postfit"] == report["submission"]["postfit"]
        assert await call("get_leave_one_out_results") == []
        result = await call("calc_leave_one_out_errors", structured=True)
        assert result["datasets"][0]["status"] == "completed"
        omissions = await call("get_leave_one_out_results", detail="omissions")
        assert {item["Trace"] for item in omissions} == set(range(1, 8))
        flags = await call("get_fitting_parameters", include_qc=True)
        assert flags[0]["QC"]["posterror"] == result["datasets"][0]["posterror"]["flag"]
