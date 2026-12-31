"""Check which fitted datasets survive changes to surface experiments."""

from copy import deepcopy
from pathlib import Path

import numpy as np
import pytest
from mcp import Client
from mcp.server.mcpserver.exceptions import ToolError

from mcp_pykingenie.mcp import mcp
from mcp_pykingenie.tools import _exports as exports
from mcp_pykingenie.tools import _pykingenie as kg

FOLDER = str(Path(kg.EXAMPLE_DATA_DIR) / "test_bli_folder")


@pytest.fixture
def experiments():
    for name in ("first", "second"):
        kg.import_octet_experiment_base(folder=FOLDER, exp_name=name)
        kg.align_association(name)
        kg.align_dissociation(name)
        kg.subtract_reference(name, reference_sensor="H1")
    return [
        dict(row, SampleID=row["Experiment"]) for row in kg.obtain_sample_info_table() if row["SampleID"] == "wt - imd"
    ]


@pytest.mark.asyncio
async def test_invalid_positions_cannot_edit_an_experiment_or_clear_its_results(experiments):
    kg.initiate_fitting_datasets(experiments)
    await kg.run_kinetics_fitting()
    await kg.calc_leave_one_out_errors()
    analysis = kg.PY_KINETICS
    before = kg.get_fitting_parameters(), kg.get_leave_one_out_results()
    sensors = {name: list(exp.sensor_names) for name, exp in analysis.experiments.items()}
    async with Client(mcp) as client:
        for index in ("0", "-1"):
            for tool in (
                "align_association",
                "align_dissociation",
                "inter_step_correction",
                "subtract_reference",
                "average_sensors",
                "delete_sensors",
            ):
                result = await client.call_tool(tool, {"experiment_id": index})
                assert "not found" in result.content[0].text, (tool, result.content)
            result = await client.call_tool("subtract_reference", {"experiment_id": "first", "reference_sensor": index})
            assert "not found" in result.content[0].text
            with pytest.raises(KeyError, match="not found"):
                kg.list_experiment_attributes(index)
    assert {name: exp.sensor_names for name, exp in analysis.experiments.items()} == sensors
    assert (kg.get_fitting_parameters(), kg.get_leave_one_out_results()) == before


def test_exact_numeric_names_take_precedence_over_positions(experiments):
    kg.import_octet_experiment_base(folder=FOLDER, exp_name="0")
    exp = kg.PY_KINETICS.experiments["0"]
    kg.average_sensors("0", ["H1"], sensor_output_name="0")
    assert "0" in exp.sensor_names
    assert kg.resolve_experiment_name("0") == "0"
    assert kg.resolve_experiment_name("1") == "first"
    assert kg.resolve_experiment_name("2") == "second"
    assert kg.resolve_experiment_name(True) is None
    assert kg.resolve_experiment_name(1.5) is None
    assert "Reference sensor '0' subtracted" in kg.subtract_reference("0", ["A1"], reference_sensor="0")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "tool, arguments",
    [
        ("delete_sensors", {"experiment_id": "second", "list_of_sensor_names": ["A1 - H1"]}),
        ("align_association", {"experiment_id": "second", "sensor_names": ["A1 - H1"]}),
        ("delete_experiment", {"experiment_ids": "second"}),
    ],
)
async def test_edit_with_stale_neighbor_reports_success_and_clears_obsolete_table(experiments, tool, arguments):
    kg.initiate_fitting_datasets(experiments)
    await kg.run_kinetics_fitting()
    await kg.calc_leave_one_out_errors()
    analysis = kg.PY_KINETICS
    assert set(analysis.get_fitting_results()["Name"]) == {"first", "second"}
    first = analysis.fittings["first"]
    original = first.assoc_lst[0][0]
    qc = deepcopy(analysis.postfit_qc_results["first"])
    loo = kg.get_leave_one_out_results()
    first.assoc_lst[0][0] += 1
    async with Client(mcp) as client:
        with pytest.warns(UserWarning, match="combined kinetic table.*first"):
            result = await client.call_tool(tool, arguments)
            assert not result.is_error, result.content
    text = result.content[0].text
    assert "Fitting datasets were cleared (second)" in text
    assert "combined kinetic table" in text and "first" in text
    if tool == "delete_sensors":
        assert "A1 - H1" not in analysis.experiments["second"].sensor_names
    assert analysis.fittings == {"first": first}
    assert analysis.fittings_names == ["first"]
    assert analysis.postfit_qc_results == {"first": qc}
    assert analysis.fit_params_kinetics_all.empty
    first.assoc_lst[0][0] = original
    assert kg.get_leave_one_out_results() == [row for row in loo if row["Name"] == "first"]
    assert set(analysis.get_fitting_results()["Name"]) == {"first"}


@pytest.mark.asyncio
async def test_edits_preserve_other_experiments_fits_qc_and_exports(experiments):
    kg.initiate_fitting_datasets(experiments)
    await kg.run_steady_state_fitting()
    await kg.run_kinetics_fitting()
    analysis = kg.PY_KINETICS
    analysis.get_fitting_results()  # Populate the analyzer's combined table.
    retained = analysis.fittings["second"]
    qc = analysis.postfit_qc_results["second"]
    params = [row for row in kg.get_fitting_parameters() if row["Dataset"] == "second"]
    assert {row["Fit type"] for row in params} == {"Kinetics", "Steady-state"}

    kg.align_association("first", sensor_names=["A1 - H1"])
    assert analysis.fittings_names == ["second"]
    assert analysis.fittings == {"second": retained}
    assert analysis.postfit_qc_results == {"second": qc}
    assert set(analysis.fit_params_kinetics_all["Name"]) == {"second"}
    assert kg.get_fitting_parameters() == params
    for kind in exports.EXPORT_KINDS:
        assert {row["Dataset"] for row in exports.get_export_data(kind)} == {"second"}


def test_in_place_edit_removes_every_dependent_dataset(experiments):
    samples = kg.obtain_sample_info_table()
    rows = [row for row in samples if row["SampleID"] == "wt - imd"]
    rows += [row for row in samples if row["Experiment"] == "first" and row["SampleID"] == "mut - imd"]
    rows += [
        dict(row, SampleID="unrelated")
        for row in experiments
        if row["Experiment"] == "first" and row["Sensor"] != "A1 - H1"
    ]
    kg.initiate_fitting_datasets(rows)
    assert set(kg.PY_KINETICS.fittings) == {"wt - imd", "mut - imd", "unrelated"}
    kg.subtract_reference("first", ["A1 - H1"], reference_sensor="B1 - H1")
    assert kg.PY_KINETICS.fittings_names == ["unrelated"]


@pytest.mark.asyncio
async def test_additive_operations_keep_results_and_uncertainty(experiments):
    kg.initiate_fitting_datasets([row for row in experiments if row["Experiment"] == "first"])
    await kg.run_kinetics_fitting(linked_smax=True)
    await kg.calc_leave_one_out_errors()
    await kg.run_steady_state_fitting()
    params = kg.get_fitting_parameters()
    loo = kg.get_leave_one_out_results()
    assert params and loo
    kg.align_association("second")
    kg.subtract_experiment("first", "second", inplace=False)
    kg.align_association("first", ["A1 - H1"], in_place=False)
    kg.align_dissociation("first", ["A1 - H1"], in_place=False)
    kg.inter_step_correction("first", ["A1 - H1"], in_place=False)
    kg.subtract_reference("first", ["A1 - H1"], reference_sensor="H1", inplace=False)
    kg.average_sensors("first", ["A1 - H1"])
    kg.delete_sensors("first", ["H1", "average"])
    assert kg.get_fitting_parameters() == params
    assert kg.get_leave_one_out_results() == loo


@pytest.mark.parametrize(
    "edit",
    [
        pytest.param(lambda: kg.align_dissociation("first", ["A1 - H1"], new_names=True), id="rename"),
        pytest.param(lambda: kg.inter_step_correction("first", ["A1 - H1"]), id="correct"),
        pytest.param(lambda: kg.delete_sensors("first", ["A1 - H1"]), id="delete"),
        pytest.param(lambda: kg.subtract_experiment("first", "second"), id="subtract"),
        pytest.param(lambda: kg.delete_experiment("first"), id="remove"),
        pytest.param(lambda: kg.import_octet_experiment_base(folder=FOLDER, exp_name="first"), id="reload"),
        pytest.param(lambda: kg.import_binding_data(FOLDER, exp_name="first"), id="replace"),
    ],
)
def test_invalidation_uses_original_sensor_and_experiment_names(experiments, edit):
    kg.initiate_fitting_datasets(experiments)
    edit()
    assert kg.PY_KINETICS.fittings_names == ["second"]


def test_skipped_sensor_keeps_its_dataset(experiments):
    kg.initiate_fitting_datasets(experiments)
    exp = kg.PY_KINETICS.experiments["first"]
    first_baseline = exp.df_steps.index[exp.df_steps["Type"] == "ASSOC"][0] - 1
    exp.ys[0][first_baseline] = np.full_like(exp.ys[0][first_baseline], np.nan)
    with pytest.warns(UserWarning, match="Skipping association alignment"):
        kg.align_association("first", ["A1 - H1"])
    assert kg.PY_KINETICS.fittings_names == ["first", "second"]


def test_subtract_columns_only_invalidates_the_modified_target():
    kg.load_octet_example()
    exp = kg.PY_KINETICS.experiments["Example Experiment"]
    # Put one trace in column 2, paired with the original A1 in column 1.
    exp.sensor_names[1] = "A2"
    exp.ligand_conc_df["Sensor"] = exp.ligand_conc_df["Sensor"].replace("B1", "A2")
    exp.create_unique_sensor_names()
    rows = [dict(row, SampleID=row["Sensor"]) for row in kg.obtain_sample_info_table()[:2]]
    kg.initiate_fitting_datasets(rows)

    kg.subtract_sensor_columns("1", 2, 1, inplace=False)
    assert kg.PY_KINETICS.fittings_names == ["A1", "A2"]
    kg.subtract_sensor_columns("1", 2, 1)
    assert kg.PY_KINETICS.fittings_names == ["A1"]


def test_reselection_replaces_dependencies_and_ignores_unused_sensors(experiments):
    kg.initiate_fitting_datasets(experiments)
    for row in experiments:
        row["Select"] = row["Sensor"] != "A1 - H1"
    kg.initiate_fitting_datasets(experiments)
    kg.delete_sensors("first", ["A1 - H1"])
    assert kg.PY_KINETICS.fittings_names == ["first", "second"]
    kg.delete_sensors("first", ["B1 - H1"])
    assert kg.PY_KINETICS.fittings_names == ["second"]


def test_default_average_rejects_mixed_doses_without_invalidating_fits(experiments):
    kg.initiate_fitting_datasets(experiments)
    first = kg.PY_KINETICS.fittings["first"]
    with pytest.raises(ToolError, match="Different concentrations"):
        kg.average_sensors("first")
    assert "average" not in kg.PY_KINETICS.experiments["first"].sensor_names
    assert kg.PY_KINETICS.fittings["first"] is first


def test_reference_average_preserves_missing_doses_and_distinguishes_zero():
    kg.load_octet_example()
    exp = kg.PY_KINETICS.experiments["Example Experiment"]
    table = exp.ligand_conc_df
    table.loc[table.Sensor == "G1", "Concentration_micromolar"] = np.nan
    with pytest.raises(ToolError, match="Different concentrations"):
        kg.average_sensors(list_of_sensor_names=["G1", "H1"])
    assert "average" not in exp.sensor_names

    table.loc[table.Sensor == "H1", "Concentration_micromolar"] = np.nan
    kg.average_sensors(list_of_sensor_names=["G1", "H1"])
    rows = [row for row in kg.obtain_sample_info_table() if row["Sensor"] == "average"]
    assert rows and all(row["[Analyte] (μM)"] is None for row in rows)
    with pytest.raises(ToolError, match="analyte concentration"):
        kg.initiate_fitting_datasets([dict(rows[0], Select=True)])
    kg.subtract_reference(list_of_sensor_names=["A1"], reference_sensor="average")
    assert "A1 - average" in exp.sensor_names


@pytest.mark.asyncio
async def test_baseline_interpolation_can_be_disabled_before_subtraction(experiments):
    kg.initiate_fitting_datasets(experiments)
    target, reference = (kg.PY_KINETICS.experiments[name] for name in ("first", "second"))
    baseline = target.df_steps.index[target.df_steps.Type == "ASSOC"][0] - 1
    x = target.xs[0][baseline].astype(float)
    jittered = x.copy()
    jittered[5] += 0.005
    reference.xs[0][baseline] = jittered
    reference.ys[0][baseline] = jittered - x[0]
    target.ys[0][baseline] = x - x[0] + 1
    async with Client(mcp) as client:
        strict = await client.call_tool("subtract_experiment", {"interpolate_baselines": False})
        assert strict.is_error and "not compatible" in strict.content[0].text
        np.testing.assert_array_equal(target.ys[0][baseline], x - x[0] + 1)
        assert kg.PY_KINETICS.fittings_names == ["first", "second"]
        result = await client.call_tool("subtract_experiment", {})
        assert not result.is_error, result.content
        np.testing.assert_allclose(target.ys[0][baseline], 1, atol=1e-10)
        assert kg.PY_KINETICS.fittings_names == ["second"]
