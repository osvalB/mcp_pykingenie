"""A physical measurement can contribute only once to a given dataset."""

import json
from copy import deepcopy
from pathlib import Path

import pytest
from mcp import Client
from mcp.server.mcpserver.exceptions import ToolError

from mcp_pykingenie.mcp import mcp
from mcp_pykingenie.tools import _pykingenie as kg

SAMPLE = "wt - imd"
DOSE = "[Analyte] (μM)"


@pytest.fixture
def rows():
    kg.load_octet_example()
    kg.align_association()
    kg.align_dissociation()
    kg.subtract_reference(reference_sensor="H1")
    return kg.obtain_sample_info_table()


@pytest.mark.asyncio
async def test_duplicate_through_mcp_rejects_whole_selection_before_replacing_fits(rows):
    samples = rows[:8]
    kg.initiate_fitting_datasets(samples)
    await kg.run_steady_state_fitting()
    await kg.run_kinetics_fitting()
    await kg.calc_leave_one_out_errors()
    analysis = kg.PY_KINETICS
    fit = analysis.fittings[SAMPLE]
    params = kg.get_fitting_parameters()
    loo = kg.get_leave_one_out_results()
    qc = deepcopy(analysis.postfit_qc_results)
    assert {row["Fit type"] for row in params} == {"Kinetics", "Steady-state"}
    assert loo and qc

    async with Client(mcp) as client:
        for duplicate in (samples[0].copy(), dict(samples[0], **{DOSE: 0.26})):
            # Include another dataset and a reference in the original row count.
            table = [rows[8], *samples, duplicate]
            result = await client.call_tool("initiate_fitting_datasets", {"sample_info": json.dumps(table)})
            assert result.is_error
            error = result.content[0].text
            assert "rows 2 and 10" in error and "duplicate" in error.lower()
            assert SAMPLE in error and duplicate["Sensor"] in error and duplicate["Experiment"] in error
            assert analysis.fittings == {SAMPLE: fit}
            assert kg.get_fitting_parameters() == params
            assert kg.get_leave_one_out_results() == loo
            assert analysis.postfit_qc_results == qc


@pytest.mark.parametrize(
    "changes",
    [
        {"Smax_ID": 7},
        {"Cycle_ID": "other"},
        {"Analyte_location": 0},
        {"Loading_location": 0, "Replicate": 3},
    ],
)
def test_duplicate_detection_uses_resolved_step_and_experiment(rows, changes):
    first = rows[0]
    duplicate = {**first, **changes}
    del duplicate["Experiment"]  # Resolve to the same experiment as the explicitly named row.
    with pytest.raises(ToolError, match="rows 1 and 2"):
        kg.initiate_fitting_datasets([first, duplicate])


def test_same_dose_on_distinct_sensors_injections_and_replicates_is_valid(rows):
    first = rows[0]
    same_sensor = [row for row in rows if row["Sensor"] == first["Sensor"] and row["SampleID"] == "wt - reg"]
    assert [row["Replicate"] for row in same_sensor] == [1, 2]
    samples = [dict(row, SampleID=SAMPLE, **{DOSE: 0.13}) for row in [first, rows[1], *same_sensor]]
    kg.initiate_fitting_datasets(samples)
    assert len(kg.PY_KINETICS.fittings[SAMPLE].assoc_lst) == 4


def test_same_measurement_can_be_used_in_separate_datasets(rows):
    kg.initiate_fitting_datasets([rows[0], dict(rows[0], SampleID="comparison")])
    assert set(kg.PY_KINETICS.fittings) == {SAMPLE, "comparison"}


def test_matching_sensors_and_steps_in_separate_experiments_are_distinct():
    folder = str(Path(kg.EXAMPLE_DATA_DIR) / "test_bli_folder")
    for name in ("first", "second"):
        kg.import_octet_experiment_base(folder=folder, exp_name=name)
    samples = [row for row in kg.obtain_sample_info_table() if row["SampleID"] == SAMPLE and row["Sensor"] == "A1"]
    assert {row["Experiment"] for row in samples} == {"first", "second"}
    kg.initiate_fitting_datasets(samples)
    assert len(kg.PY_KINETICS.fittings[SAMPLE].assoc_lst) == 2
