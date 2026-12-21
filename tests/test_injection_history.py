"""Check single-cycle selection against PyKinGenie using the complete injection table."""

from copy import copy
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from mcp_pykingenie.tools import _pykingenie as kg

DATA = Path(__file__).parent / "data" / "carterra_single_cycle"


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


def test_leading_reference_does_not_create_a_restart(injections):
    injections[0]["[Analyte] (μM)"] = 0
    kg.initiate_fitting_datasets(injections)
    fit = kg.PY_KINETICS.fittings["AE.A244"]
    assert len(fit.assoc_lst) == len(injections) - 1
    assert fit.initial_state_traces == ()
    assert injections[0]["Select"] is True


def test_selective_regeneration_preserves_excluded_injection_history(injections):
    kg.initiate_fitting_datasets(injections)
    injections[0]["Select"] = False
    kg.initiate_fitting_datasets(injections, datasets=["AE.A244"])
    fit = kg.PY_KINETICS.fittings["AE.A244"]
    assert fit.initial_state_traces == (0,)
    assert len(fit.assoc_lst) == len(injections) - 1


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
