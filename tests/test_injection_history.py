"""Check single-cycle selection against PyKinGenie using the complete injection table."""

import json
from copy import copy, deepcopy
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from mcp import Client
from mcp.server.mcpserver.exceptions import ToolError

from mcp_pykingenie.mcp import mcp
from mcp_pykingenie.tools import _pykingenie as kg

DATA = Path(__file__).parent / "data" / "carterra_single_cycle"
DOSE = "[Analyte] (μM)"


@pytest.fixture
def injections():
    kg.import_binding_data(
        str(DATA / "carterra_rows.csv"),
        exp_name="carterra",
        info_sheet=str(DATA / "Example Data Info Sheet - Carterra.xlsx"),
        single_cycle=True,
    )
    kg.align_association("carterra")
    return [dict(row, Select=True) for row in kg.obtain_sample_info_table()]


@pytest.mark.asyncio
@pytest.mark.parametrize("explicit", [True, False])
@pytest.mark.parametrize("excluded,restarts", [({0}, (0,)), (set(range(5)), (0,)), ({4}, (4,))])
async def test_omitted_injections_match_direct_pykingenie(injections, explicit, excluded, restarts):
    for i, row in enumerate(injections):
        row["Select"] = i not in excluded
        if explicit:
            row["Cycle_ID"] = 0

    direct = copy(kg.PY_KINETICS)
    direct.generate_fittings(pd.DataFrame(injections))
    direct.submit_kinetics_fitting(shared_smax=True)
    reference = direct.fittings["AE.A244"]
    assert reference.initial_state_traces == restarts

    kg.initiate_fitting_datasets(injections)
    fit = kg.PY_KINETICS.fittings["AE.A244"]
    assert fit.initial_state_traces == restarts
    assert len(fit.assoc_lst) == len(injections) - len(excluded)
    await kg.run_kinetics_fitting(linked_smax=True)
    np.testing.assert_allclose(fit.params, reference.params, rtol=1e-8, atol=1e-12)
    pd.testing.assert_frame_equal(fit.fit_params_kinetics, reference.fit_params_kinetics)


@pytest.mark.asyncio
async def test_excluded_signals_do_not_contribute_to_fit(injections):
    for i, row in enumerate(injections):
        row.update(Select=i >= 5, Cycle_ID=1)
        del row["Experiment"]  # Resolve the experiment for the entire cycle.

    async def fit_parameters():
        kg.initiate_fitting_datasets(injections)
        await kg.run_kinetics_fitting(linked_smax=True)
        fit = kg.PY_KINETICS.fittings["AE.A244"]
        assert fit.initial_state_traces == (0,)
        assert len(fit.assoc_lst) == 8
        return fit.params.copy()

    before = await fit_parameters()
    experiment = kg.PY_KINETICS.experiments["carterra"]
    assert experiment.df_steps["Type"].tolist()[:11] == ["BASELINE"] + ["ASSOC", "DISASSOC"] * 5
    for step in range(1, 11):
        experiment.ys[0][step] = np.full_like(experiment.ys[0][step], 1e6)
    np.testing.assert_array_equal(await fit_parameters(), before)


@pytest.mark.parametrize("selected", [True, False])
def test_leading_reference_does_not_create_a_restart(injections, selected):
    injections[0][DOSE] = 0
    injections[0]["Select"] = selected
    kg.initiate_fitting_datasets(injections)
    fit = kg.PY_KINETICS.fittings["AE.A244"]
    assert len(fit.assoc_lst) == len(injections) - 1
    assert fit.initial_state_traces == ()
    assert injections[0]["Select"] is selected


@pytest.mark.parametrize("field,reference", [("SampleID", False), ("SampleID", True), ("Cycle_ID", False)])
def test_filtered_preparation_keeps_unlabelled_history_for_validation(injections, field, reference):
    for row in injections:
        row["Cycle_ID"] = 0
    rows = [dict(injections[0], SampleID="other", Select=False), *injections]
    if reference:
        rows[1][DOSE] = 0
    else:
        rows[1]["Select"] = False
    del rows[1][field]
    with pytest.raises(ToolError, match=rf"Sample row 2.*{field}"):
        kg.initiate_fitting_datasets(rows, datasets=["AE.A244"])


@pytest.mark.parametrize("selected", [False, True])
def test_filtered_preparation_ignores_unlabelled_rows_from_unrelated_cycles(injections, selected):
    for row in injections:
        row["Cycle_ID"] = 0
    unrelated = dict(injections[0], Cycle_ID=1, Select=selected, SampleID="")
    kg.initiate_fitting_datasets(injections)
    expected = kg.PY_KINETICS.fittings["AE.A244"]
    kg.initiate_fitting_datasets([unrelated, *injections], datasets=["AE.A244"])
    actual = kg.PY_KINETICS.fittings["AE.A244"]
    assert actual.initial_state_traces == expected.initial_state_traces
    assert actual.lig_conc_lst == expected.lig_conc_lst
    assert unrelated["Select"] is selected


@pytest.mark.asyncio
@pytest.mark.parametrize("explicit", [False, True])
async def test_selective_preparation_rejects_unidentified_selected_dose_before_replacing_results(injections, explicit):
    if explicit:
        for row in injections:
            row["Cycle_ID"] = 0
    kg.initiate_fitting_datasets(injections)
    await kg.run_kinetics_fitting(linked_smax=True)
    await kg.calc_leave_one_out_errors()
    await kg.calc_rss_errors()
    fit = kg.PY_KINETICS.fittings["AE.A244"]
    qc = kg.get_qc_results(detail="full")
    loo = kg.get_leave_one_out_results(detail="full")
    rss = kg.get_rss_results()
    assert qc and loo and rss and injections[0][DOSE] > 0

    rows = [dict(injections[0], SampleID="other", Sensor="stale"), *injections]
    del rows[1]["SampleID"]
    async with Client(mcp) as client:
        for table in (rows, json.dumps(rows)):
            result = await client.call_tool(
                "initiate_fitting_datasets", {"sample_info": table, "datasets": ["AE.A244"]}
            )
            assert result.is_error
            message = result.content[0].text
            assert "Sample row 2" in message and "SampleID" in message and "AE.A244" in message
            assert "excluded injection" not in message
            assert kg.PY_KINETICS.fittings["AE.A244"] is fit
            assert kg.get_qc_results(detail="full") == qc
            assert kg.get_leave_one_out_results(detail="full") == loo and kg.get_rss_results() == rss


@pytest.mark.parametrize("value", [None, "  ", 42])
def test_filtered_unidentified_selected_injection_keeps_its_original_position(injections, value):
    injections[3]["SampleID"] = value
    before = deepcopy(injections)
    with pytest.raises(ToolError, match=r"Sample row 4.*SampleID.*AE\.A244"):
        kg.initiate_fitting_datasets(injections, datasets=["AE.A244"])
    assert injections == before


def test_selective_regeneration_preserves_excluded_injection_history(injections):
    kg.initiate_fitting_datasets(injections)
    injections[0]["Select"] = False
    kg.initiate_fitting_datasets(injections, datasets=["AE.A244"])
    fit = kg.PY_KINETICS.fittings["AE.A244"]
    assert fit.initial_state_traces == (0,)
    assert len(fit.assoc_lst) == len(injections) - 1


@pytest.mark.parametrize("field", ["Experiment", DOSE])
def test_filtered_exclusion_error_identifies_original_row_and_sample(injections, field):
    rows = [dict(injections[0], SampleID="unrelated", Select=False), *injections]
    rows[1]["Select"] = False
    rows[1][field] = None
    with pytest.raises(ToolError, match=r"Sample row 2 \(AE\.A244\): .*selected cycle"):
        kg.initiate_fitting_datasets(rows, datasets=["AE.A244"])


@pytest.mark.parametrize("value,expected", [(0, ()), (0.244, (0,))])
def test_excluded_first_dose_in_nanomolar_preserves_cycle_history(injections, value, expected):
    for row in injections:
        row["Cycle_ID"] = 0
    injections[0]["Select"] = False
    del injections[0][DOSE]
    injections[0]["[Analyte] (nM)"] = value
    message = kg.initiate_fitting_datasets(injections)
    assert "nM to μM" in message and "1 row" in message
    assert kg.PY_KINETICS.fittings["AE.A244"].initial_state_traces == expected


def test_unsupported_excluded_unit_only_blocks_the_selected_cycle(injections):
    for row in injections:
        row["Cycle_ID"] = 0
    injections[0]["Select"] = False
    del injections[0][DOSE]
    injections[0]["[Analyte] (mg/mL)"] = 1
    with pytest.raises(ToolError, match="Sample row 1.*selected cycle.*nM"):
        kg.initiate_fitting_datasets(injections)
    injections[0]["Cycle_ID"] = 1
    assert "Converted" not in kg.initiate_fitting_datasets(injections)


def test_excluded_injection_can_lack_association_readings(injections):
    kg.load_octet_example()
    for row in injections:
        row["Cycle_ID"] = 1
        del row["Experiment"]
    injections[0]["Select"] = False
    experiment = kg.PY_KINETICS.experiments["carterra"]
    experiment.xs[0][1] = np.empty(0)
    experiment.ys[0][1] = np.empty(0)
    kg.initiate_fitting_datasets(injections)
    assert kg.PY_KINETICS.fittings["AE.A244"].initial_state_traces == (0,)


@pytest.mark.parametrize("same_cycle", [True, False])
def test_explicit_cycle_controls_history_across_sensors(injections, same_cycle):
    kg.align_association("carterra", sensor_names=["single_cycle"], in_place=False, new_names=True)
    other_sensor = kg.PY_KINETICS.experiments["carterra"].sensor_names[-1]
    for row in injections:
        row["Cycle_ID"] = 0
    injections[0].update(Sensor=other_sensor, Select=False, Cycle_ID=0 if same_cycle else 1)
    kg.initiate_fitting_datasets(injections)
    fit = kg.PY_KINETICS.fittings["AE.A244"]
    assert fit.initial_state_traces == ((0,) if same_cycle else ())

    kg.delete_sensors("carterra", [other_sensor])
    assert kg.PY_KINETICS.fittings_names == ([] if same_cycle else ["AE.A244"])


@pytest.mark.asyncio
async def test_missing_first_dose_rejected_through_mcp_before_replacing_fit(injections):
    for row in injections:
        row["Cycle_ID"] = 0
    kg.initiate_fitting_datasets(injections)
    await kg.run_kinetics_fitting(linked_smax=True)
    fit = kg.PY_KINETICS.fittings["AE.A244"]
    params = kg.get_fitting_parameters()
    assert params

    injections[0]["Select"] = False
    del injections[0][DOSE]
    async with Client(mcp) as client:
        result = await client.call_tool("initiate_fitting_datasets", {"sample_info": injections})
    assert result.is_error
    message = result.content[0].text
    assert "Sample row 1" in message and "selected cycle" in message
    assert "nonnegative analyte concentration" in message
    assert kg.PY_KINETICS.fittings["AE.A244"] is fit
    assert kg.get_fitting_parameters() == params


@pytest.mark.parametrize("value", [None, -1, np.nan, np.inf, False, "0.1"])
def test_invalid_omitted_dose_in_inferred_cycle(injections, value):
    injections[4]["Select"] = False
    injections[4][DOSE] = value
    del injections[4]["Experiment"]
    with pytest.raises(ToolError, match=r"Sample row 5 \(AE\.A244\): .*selected cycle"):
        kg.initiate_fitting_datasets(injections)


def test_invalid_omitted_dose_on_another_sensor_in_same_explicit_cycle(injections):
    kg.align_association("carterra", sensor_names=["single_cycle"], in_place=False, new_names=True)
    other = kg.PY_KINETICS.experiments["carterra"].sensor_names[-1]
    for row in injections:
        row["Cycle_ID"] = 0
    injections[0].update(Sensor=other, Select=False)
    injections[0][DOSE] = None
    with pytest.raises(ToolError, match=r"Sample row 1 \(AE\.A244\): .*selected cycle"):
        kg.initiate_fitting_datasets(injections)


@pytest.mark.parametrize("change", [{"Cycle_ID": 1}, {"SampleID": "other"}, {"Experiment": "other"}])
def test_invalid_omitted_dose_outside_selected_explicit_cycle_is_ignored(injections, change):
    if "Experiment" in change:
        kg.PY_KINETICS.add_experiment(copy(kg.PY_KINETICS.experiments["carterra"]), "other")
    for row in injections:
        row["Cycle_ID"] = 0
    injections[0].update(Select=False, **change)
    injections[0][DOSE] = None
    kg.initiate_fitting_datasets(injections)
    assert len(kg.PY_KINETICS.fittings["AE.A244"].assoc_lst) == len(injections) - 1


def test_invalid_omitted_dose_on_unrelated_sensor_is_ignored(injections):
    injections[0].update(Select=False, Sensor="unused")
    injections[0][DOSE] = None
    kg.initiate_fitting_datasets(injections)
    assert len(kg.PY_KINETICS.fittings["AE.A244"].assoc_lst) == len(injections) - 1


def test_invalid_omitted_dose_in_another_acquisition_on_same_sensor_is_ignored(injections):
    # A baseline between the second and third injections separates the cycles.
    experiment = kg.PY_KINETICS.experiments["carterra"]
    experiment.df_steps.at[4, "Type"] = "BASELINE"
    for row in injections[:2]:
        row["Select"] = False
        row[DOSE] = None
    kg.initiate_fitting_datasets(injections)
    fit = kg.PY_KINETICS.fittings["AE.A244"]
    assert len(fit.assoc_lst) == len(injections) - 2
    assert fit.initial_state_traces == ()


@pytest.mark.asyncio
async def test_excluded_first_experiment_validation_preserves_fit_through_mcp(injections):
    for row in injections:
        row["Cycle_ID"] = 0
    injections[0]["Select"] = False
    del injections[0]["Experiment"]  # Can be inferred unambiguously.
    kg.initiate_fitting_datasets(injections)
    await kg.run_kinetics_fitting(linked_smax=True)
    fit = kg.PY_KINETICS.fittings["AE.A244"]
    assert fit.initial_state_traces == (0,)
    params = kg.get_fitting_parameters()
    assert params

    async with Client(mcp) as client:
        for value in ("carterra_typo", None, "", "  ", 42, ["carterra"]):
            injections[0]["Experiment"] = value
            result = await client.call_tool("initiate_fitting_datasets", {"sample_info": injections})
            assert result.is_error, value
            message = result.content[0].text
            assert "Sample row 1" in message and "Experiment" in message and "selected cycle" in message
            assert kg.PY_KINETICS.fittings["AE.A244"] is fit
            assert kg.get_fitting_parameters() == params


@pytest.mark.parametrize("dose", [0, 0.1, None])
def test_invalid_experiment_on_excluded_injection_in_inferred_cycle(injections, dose):
    injections[4].update(Select=False, Experiment="typo")
    injections[4][DOSE] = dose
    with pytest.raises(ToolError, match=r"Sample row 5 \(AE\.A244\): .*Experiment"):
        kg.initiate_fitting_datasets(injections)


def test_invalid_experiment_on_excluded_injection_linked_across_sensors(injections):
    kg.align_association("carterra", sensor_names=["single_cycle"], in_place=False, new_names=True)
    other = kg.PY_KINETICS.experiments["carterra"].sensor_names[-1]
    for row in injections:
        row["Cycle_ID"] = 0
    injections[0].update(Sensor=other, Select=False, Experiment=None)
    with pytest.raises(ToolError, match=r"Sample row 1 \(AE\.A244\): .*Experiment"):
        kg.initiate_fitting_datasets(injections)


def test_ambiguous_excluded_experiment_requires_a_name_only_in_selected_cycle(injections):
    kg.PY_KINETICS.add_experiment(copy(kg.PY_KINETICS.experiments["carterra"]), "other")
    for row in injections:
        row["Cycle_ID"] = 0
    injections[0]["Select"] = False
    del injections[0]["Experiment"]
    with pytest.raises(ToolError, match=r"Sample row 1 \(AE\.A244\): .*Experiment"):
        kg.initiate_fitting_datasets(injections)
    injections[0]["Cycle_ID"] = 1
    kg.initiate_fitting_datasets(injections)
    assert kg.PY_KINETICS.fittings["AE.A244"].initial_state_traces == ()


@pytest.mark.parametrize("change", [{"Cycle_ID": 1}, {"SampleID": "other"}, {"Experiment": "other"}])
def test_excluded_experiment_outside_selected_explicit_cycle_is_ignored(injections, change):
    kg.PY_KINETICS.add_experiment(copy(kg.PY_KINETICS.experiments["carterra"]), "other")
    for row in injections:
        row["Cycle_ID"] = 0
    injections[0].update(Select=False, Experiment="typo")
    injections[0].update(change)
    kg.initiate_fitting_datasets(injections)
    assert kg.PY_KINETICS.fittings["AE.A244"].initial_state_traces == ()


def test_invalid_experiment_in_unrelated_acquisition_on_same_sensor_is_ignored(injections):
    kg.PY_KINETICS.experiments["carterra"].df_steps.at[4, "Type"] = "BASELINE"
    for row in injections[:2]:
        row.update(Select=False, Experiment="typo")
    kg.initiate_fitting_datasets(injections)
    assert kg.PY_KINETICS.fittings["AE.A244"].initial_state_traces == ()


@pytest.mark.parametrize("explicit", [False, True])
@pytest.mark.parametrize(
    "field,value",
    [
        ("Analyte_location", 2.9),
        ("Analyte_location", 99),
        ("Analyte_location", None),
        ("Analyte_location", "1"),
        ("Loading_location", False),
        ("Loading_location", -1),
        ("Loading_location", 99),
        ("Replicate", 0),
        ("Replicate", 1.5),
        ("Replicate", 2),
        ("Sensor", ""),
    ],
)
def test_excluded_injection_requires_a_real_step(injections, explicit, field, value):
    if explicit:
        for row in injections:
            row["Cycle_ID"] = 0
    injections[0].update(Select=False, **{field: value})
    with pytest.raises(ToolError) as exc:
        kg.initiate_fitting_datasets(injections)
    message = str(exc.value)
    assert "Sample row 1" in message and "AE.A244" in message and field in message


@pytest.mark.parametrize("field", ["Analyte_location", "Loading_location", "Replicate"])
def test_missing_location_on_one_exclusion_cannot_use_a_column_default(injections, field):
    for row in injections:
        row.update(Loading_location=0, Replicate=1)
    injections[4]["Select"] = False
    del injections[4][field]
    with pytest.raises(ToolError, match=rf"Sample row 5.*{field}.*missing"):
        kg.initiate_fitting_datasets(injections)


def test_column_used_only_by_relevant_exclusions_cannot_default_on_the_selected_trace(injections):
    for row in injections[:-1]:
        row["Select"] = False
    del injections[-1]["Analyte_location"]
    with pytest.raises(ToolError, match="Analyte_location.*missing"):
        kg.initiate_fitting_datasets(injections)


def test_linked_exclusion_requires_a_loaded_sensor_even_before_the_first_selected_trace(injections):
    for row in injections:
        row["Cycle_ID"] = 0
    injections[0].update(Select=False, Sensor="unknown")
    with pytest.raises(ToolError, match="Sample row 1.*Sensor.*unknown"):
        kg.initiate_fitting_datasets(injections)


@pytest.mark.parametrize("change", [{"Cycle_ID": 1}, {"Sensor": "other", "Cycle_ID": None}, {"SampleID": "other"}])
def test_bad_location_on_unrelated_exclusion_does_not_affect_preparation(injections, change):
    for row in injections:
        row["Cycle_ID"] = 0
    injections[0].update(Select=False, Analyte_location=None, Replicate="bad", **change)
    kg.initiate_fitting_datasets(injections)
    fit = kg.PY_KINETICS.fittings["AE.A244"]
    assert len(fit.assoc_lst) == len(injections) - 1
    assert fit.initial_state_traces == ()


@pytest.mark.asyncio
@pytest.mark.parametrize("explicit", [False, True])
async def test_conflicting_injection_selections_preserve_saved_fit_in_either_order(injections, explicit):
    if explicit:
        for row in injections:
            row["Cycle_ID"] = 0
    kg.initiate_fitting_datasets(injections)
    await kg.run_kinetics_fitting(linked_smax=True)
    analysis = kg.PY_KINETICS
    fit = analysis.fittings["AE.A244"]
    params = kg.get_fitting_parameters()
    qc = deepcopy(analysis.postfit_qc_results)
    assert params and qc and fit.initial_state_traces == ()

    excluded = dict(injections[0], Select=False)
    async with Client(mcp) as client:
        for rows, second in (([excluded, *injections], 2), ([*injections, excluded], len(injections) + 1)):
            result = await client.call_tool("initiate_fitting_datasets", {"sample_info": rows})
            assert result.is_error
            message = result.content[0].text
            assert f"rows 1 and {second}" in message and "conflicting" in message
            assert all(value in message for value in ("AE.A244", "carterra", "single_cycle"))
            assert analysis.fittings["AE.A244"] is fit
            assert kg.get_fitting_parameters() == params
            assert analysis.postfit_qc_results == qc


@pytest.mark.parametrize("dose", [0, 0.1])
def test_conflict_uses_resolved_step_for_excluded_injections_and_references(injections, dose):
    excluded = dict(injections[0], Select=False, Analyte_location=0, Smax_ID=2)
    excluded[DOSE] = dose
    del excluded["Experiment"]
    with pytest.raises(ToolError, match="rows 1 and 2.*conflicting"):
        kg.initiate_fitting_datasets([excluded, *injections])


def test_cycle_rename_cannot_hide_conflicting_selections(injections):
    for row in injections:
        row["Cycle_ID"] = 0
    duplicate = dict(injections[0], Select=False, Cycle_ID=1)
    kg.initiate_fitting_datasets(injections)
    fit = kg.PY_KINETICS.fittings["AE.A244"]
    with pytest.raises(ToolError, match="Sample rows 1 and 2.*conflicting selections"):
        kg.initiate_fitting_datasets([duplicate, *injections])
    assert kg.PY_KINETICS.fittings["AE.A244"] is fit


@pytest.mark.parametrize("explicit", [False, True])
@pytest.mark.parametrize("value", [None, "", "  ", 42])
def test_excluded_injection_needs_sample_id_in_selected_cycle(injections, explicit, value):
    if explicit:
        for row in injections:
            row["Cycle_ID"] = 0
    injections[4].update(Select=False, SampleID=value)
    del injections[4]["Experiment"]
    with pytest.raises(ToolError, match="Sample row 5.*SampleID"):
        kg.initiate_fitting_datasets(injections)


def test_missing_sample_on_zero_dose_reference_cannot_create_a_restart(injections):
    injections[0][DOSE] = 0
    del injections[0]["SampleID"]
    with pytest.raises(ToolError, match="Sample row 1.*SampleID"):
        kg.initiate_fitting_datasets(injections)


def test_missing_sample_on_explicitly_linked_sensor_is_rejected(injections):
    kg.align_association("carterra", sensor_names=["single_cycle"], in_place=False, new_names=True)
    for row in injections:
        row["Cycle_ID"] = "series"
    other = kg.PY_KINETICS.experiments["carterra"].sensor_names[-1]
    injections[0].update(Select=False, Sensor=other, SampleID="")
    with pytest.raises(ToolError, match="Sample row 1.*SampleID"):
        kg.initiate_fitting_datasets(injections)


@pytest.mark.parametrize("value", [None, "", "  ", np.nan])
def test_excluded_injection_needs_cycle_id_in_explicit_acquisition(injections, value):
    for row in injections:
        row["Cycle_ID"] = 0
    injections[0].update(Select=False, Cycle_ID=value)
    with pytest.raises(ToolError, match=r"Sample row 1.*AE\.A244.*Cycle_ID"):
        kg.initiate_fitting_datasets(injections)


@pytest.mark.asyncio
async def test_missing_identifier_rejected_through_mcp_before_replacing_fit(injections):
    for row in injections:
        row["Cycle_ID"] = 0
    kg.initiate_fitting_datasets(injections)
    await kg.run_kinetics_fitting(linked_smax=True)
    analysis = kg.PY_KINETICS
    fit = analysis.fittings["AE.A244"]
    params = kg.get_fitting_parameters()
    qc = deepcopy(analysis.postfit_qc_results)
    assert params and qc
    async with Client(mcp) as client:
        for field in ("SampleID", "Cycle_ID"):
            first = dict(injections[0], Select=False)
            del first[field]
            result = await client.call_tool("initiate_fitting_datasets", {"sample_info": [first, *injections[1:]]})
            assert result.is_error
            assert "Sample row 1" in result.content[0].text and field in result.content[0].text
            assert analysis.fittings["AE.A244"] is fit
            assert kg.get_fitting_parameters() == params
            assert analysis.postfit_qc_results == qc


@pytest.mark.parametrize("explicit", [False, True])
def test_missing_identifiers_in_different_acquisition_on_same_sensor_are_ignored(injections, explicit):
    kg.PY_KINETICS.experiments["carterra"].df_steps.at[4, "Type"] = "BASELINE"
    if explicit:
        for row in injections[2:]:
            row["Cycle_ID"] = 0
    for row in injections[:2]:
        row.update(Select=False, SampleID=None)
    kg.initiate_fitting_datasets(injections)
    fit = kg.PY_KINETICS.fittings["AE.A244"]
    assert len(fit.assoc_lst) == len(injections) - 2
    assert fit.initial_state_traces == ()


@pytest.mark.parametrize("change", [{"SampleID": None, "Cycle_ID": 1}, {"SampleID": "other"}, {"Sensor": "other"}])
def test_missing_identifier_outside_selected_cycle_is_ignored(injections, change):
    for row in injections[1:]:
        row["Cycle_ID"] = 0
    injections[0].update(Select=False, **change)
    kg.initiate_fitting_datasets(injections)
    assert kg.PY_KINETICS.fittings["AE.A244"].initial_state_traces == ()


def test_explicit_cycle_does_not_require_ids_in_another_inferred_series(injections):
    kg.PY_KINETICS.experiments["carterra"].df_steps.at[4, "Type"] = "BASELINE"
    for row in injections[:2]:
        row["Cycle_ID"] = 0
    injections[1]["Select"] = False  # Its dissociation was replaced by the separating baseline.
    injections[2]["Select"] = False
    kg.initiate_fitting_datasets(injections)
    fit = kg.PY_KINETICS.fittings["AE.A244"]
    assert len(fit.assoc_lst) == sum(row["Select"] for row in injections)


@pytest.mark.asyncio
async def test_bad_reference_location_through_mcp_preserves_valid_results(injections):
    injections[0][DOSE] = 0
    kg.initiate_fitting_datasets(injections)
    await kg.run_kinetics_fitting(linked_smax=True)
    fit = kg.PY_KINETICS.fittings["AE.A244"]
    assert fit.initial_state_traces == ()
    params = kg.get_fitting_parameters()
    assert params
    async with Client(mcp) as client:
        for selected, location in [(False, 2.9), (True, 99), (False, None)]:
            injections[0].update(Select=selected, Analyte_location=location)
            result = await client.call_tool("initiate_fitting_datasets", {"sample_info": injections})
            assert result.is_error
            error = result.content[0].text
            assert "Sample row 1" in error and "AE.A244" in error and "Analyte_location" in error
            assert kg.PY_KINETICS.fittings["AE.A244"] is fit
            assert kg.get_fitting_parameters() == params
