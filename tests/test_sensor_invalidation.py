"""Check which fitted datasets survive changes to surface experiments."""

from pathlib import Path

import numpy as np
import pytest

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
