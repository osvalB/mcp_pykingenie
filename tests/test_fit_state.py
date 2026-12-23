"""Exercise the two independent fit families on a real Octet selection."""

import json

import numpy as np
import pandas as pd
import pytest
from mcp.server.mcpserver.exceptions import ToolError

from mcp_pykingenie.tools import _exports as exports
from mcp_pykingenie.tools import _pykingenie as kg
from mcp_pykingenie.tools._results import json_value


@pytest.fixture
def prepared():
    kg.load_octet_example()
    kg.align_association()
    kg.align_dissociation()
    kg.subtract_reference(reference_sensor="H1")
    rows = kg.obtain_sample_info_table()[:8]
    for row in rows:
        row["Select"] = True
    kg.initiate_fitting_datasets(rows)
    return kg.PY_KINETICS


@pytest.mark.asyncio
async def test_direct_kinetics_and_saved_uncertainty(prepared, monkeypatch):
    with monkeypatch.context() as patch:
        patch.setattr(prepared, "submit_steady_state_fitting", lambda **kw: pytest.fail("Unexpected steady-state fit"))
        await kg.run_kinetics_fitting(linked_smax=True)
    before = kg.get_kinetics_fitting_results()
    await kg.run_steady_state_fitting()
    await kg.calc_leave_one_out_errors()
    loo = kg.get_leave_one_out_results()
    assert loo
    await kg.run_steady_state_fitting()
    fit = next(iter(prepared.fittings.values()))
    active = fit.active_fit_result
    assert kg.get_leave_one_out_results() == loo
    assert kg.get_kinetics_fitting_results() == before
    assert all(exports.get_export_availability().values())
    assert fit.active_fit_result == active


@pytest.mark.parametrize("blocked", [False, True])
@pytest.mark.asyncio
async def test_unsuccessful_batch_does_not_reuse_older_fit(prepared, monkeypatch, blocked):
    await kg.run_steady_state_fitting()
    await kg.run_kinetics_fitting()
    fit = next(iter(prepared.fittings.values()))
    key = fit.active_fit_result
    if blocked:
        prepared.set_prefit_qc(association_min_points=100000)
    else:

        def fail(**kwargs):
            raise ValueError("solver failed")

        monkeypatch.setattr(fit, "fit_one_site_assoc_and_disso", fail)
    with pytest.warns(UserWarning, match="skipped|solver failed"):
        await kg.run_kinetics_fitting()
    assert exports.get_export_data("kinetic-curves") == []
    assert {row["Fit type"] for row in kg.get_fitting_parameters()} == {"Steady-state"}
    assert fit.validate_fit_result(key)
    fit.restore_fit_result(key)
    assert fit.fit_params_kinetics is not None


@pytest.mark.asyncio
async def test_edited_inputs_invalidate_archived_results(prepared):
    await kg.run_kinetics_fitting()
    await kg.run_steady_state_fitting()
    fit = next(iter(prepared.fittings.values()))
    fit.assoc_lst[0][0] += 1
    for read in (
        kg.get_fitting_parameters,
        kg.get_correlation_matrices,
        kg.get_leave_one_out_results,
        kg.get_kinetics_fitting_results,
        lambda: exports.get_export_data("kinetic-curves"),
    ):
        with pytest.raises(ToolError, match="changed"):
            read()
    kg.align_association()
    assert not prepared.fittings
    assert not kg.get_fitting_parameters()


@pytest.mark.asyncio
async def test_new_selection_replaces_fitter_even_with_same_dataset_name(prepared):
    await kg.run_kinetics_fitting()
    old = next(iter(prepared.fittings.values()))
    rows = kg.obtain_sample_info_table()[:4]
    for row in rows:
        row["Select"] = True
    kg.initiate_fitting_datasets(rows)
    assert old not in prepared.fittings.values()
    assert kg.get_fitting_parameters() == []
    assert not prepared.postfit_qc_results


@pytest.mark.asyncio
async def test_saved_midpoints_come_from_each_submission(prepared):
    await kg.run_kinetics_fitting()
    fit = prepared.fittings["wt - imd"]
    kinetic = fit.C50
    await kg.run_steady_state_fitting()
    steady = fit.C50
    assert kinetic and steady and kinetic != steady
    active = fit.active_fit_result
    rows = kg.get_fitting_parameters()
    expected = {"Kinetics": kinetic, "Steady-state": steady}
    assert {row["Fit type"] for row in rows} == set(expected)
    for row in rows:
        assert row["C50 (derived) [µM]"] == expected[row["Fit type"]]
        assert row["C50_surface (derived) [µM]"] is None
    assert all(row["C50 (derived) [µM]"] == kinetic for row in kg.get_kinetics_fitting_results())
    assert fit.active_fit_result == active


@pytest.mark.asyncio
async def test_dissociation_has_no_midpoints_and_both_tools_allow_opt_out(prepared):
    await kg.run_kinetics_fitting(fitting_region="dissociation")
    for tool in (kg.get_fitting_parameters, kg.get_kinetics_fitting_results):
        rows = tool()
        assert rows
        for row in rows:
            assert row.pop("C50 (derived) [µM]") is None
            assert row.pop("C50_surface (derived) [µM]") is None
        assert tool(include_midpoints=False) == rows


def test_json_preserves_nested_records_and_missing_values():
    source = {
        "table": pd.DataFrame({"Site": [np.int64(1)], "Value": [np.inf]}),
        "estimates": np.array([np.nan, 2.5]),
        "absent": pd.NA,
    }
    result = json_value(source)
    assert result == {"table": [{"Site": 1, "Value": None}], "estimates": [None, 2.5], "absent": None}
    json.dumps(result, allow_nan=False)
