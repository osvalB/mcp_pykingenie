"""Keep the last RSS profile separate from the outcome of a failed retry."""

from unittest.mock import patch

import pandas as pd
import pytest
from mcp import Client

from mcp_pykingenie.mcp import mcp
from mcp_pykingenie.tools import _pykingenie as kg
from mcp_pykingenie.tools import update_qc_config


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["missing", "empty", "no_output", "saved_then_raised"])
async def test_failed_rss_retries_retain_intervals_and_link_to_original_snapshot(prepared, failure):
    await kg.run_kinetics_fitting()
    [original] = await kg.calc_rss_errors()
    assert original["status"] == "completed"
    [before] = kg.get_rss_results()
    fit = prepared.fittings["wt - imd"]
    key = fit.active_fit_result
    limits = fit.fit_params_kinetics_ci95.copy()
    await kg.calc_leave_one_out_errors()
    loo = kg.get_leave_one_out_results(detail="full")
    params = kg.get_fitting_parameters()
    update_qc_config("posterror", {"rss_width_warn": 1, "rss_width_fail": 1.00001})

    def failed_profile(**options):
        if failure == "no_output":
            return
        fit.df_fit_ci95_details = pd.DataFrame() if failure == "empty" else None
        fit.fit_params_kinetics_ci95 = None
        if failure == "saved_then_raised":
            fit.save_fit_result()
            raise RuntimeError("profiling stopped")

    async with Client(mcp) as client:
        with patch.object(fit, "calculate_ci95", failed_profile):
            for attempt_id in (3, 4):
                result = await client.call_tool("calc_rss_errors", {})
                assert not result.is_error, result.content
                [attempt] = result.structured_content["result"]
                assert attempt["status"] == "failed" and attempt["previous_evidence_retained"]
                assert attempt["snapshot_id"] == attempt_id
                assert attempt["retained_snapshot_id"] == original["snapshot_id"]
                reason = "profiling stopped" if failure == "saved_then_raised" else "No RSS profile endpoints"
                assert reason in attempt["reason"]
                assert attempt["posterror"]["checks"]["rss_precision"] == "fail"
        result = await client.call_tool("get_rss_results", {})
        assert not result.is_error, result.content
        [after] = result.structured_content["result"]

    assert after["intervals"] == before["intervals"]
    assert after["calculation"] == attempt["posterror"]["calculations"]["rss"]
    first, *retries = after["snapshots"]
    assert first == before["snapshots"][0] and first["posterror"]["flag"] == "pass"
    assert [r["snapshot_id"] for r in retries] == [3, 4]
    assert all(r["status"] == "failed" and r["retained_snapshot_id"] == 1 for r in retries)
    assert kg.get_leave_one_out_results(detail="full") == loo
    assert kg.get_fitting_parameters() == params
    pd.testing.assert_frame_equal(fit.fit_params_kinetics_ci95, limits)
    fit.restore_fit_result(key, shared_smax=False)
    pd.testing.assert_frame_equal(fit.fit_params_kinetics_ci95, limits)
    await kg.run_steady_state_fitting()
    assert kg.get_rss_results() == [after]


@pytest.mark.asyncio
async def test_first_empty_rss_after_refit_does_not_reuse_an_older_fit(prepared):
    await kg.run_kinetics_fitting()
    await kg.calc_rss_errors()
    await kg.run_kinetics_fitting(linked_smax=True)
    fit = prepared.fittings["wt - imd"]

    def empty(**options):
        fit.df_fit_ci95_details = pd.DataFrame()

    with patch.object(fit, "calculate_ci95", empty):
        [attempt] = await kg.calc_rss_errors()
    assert attempt["status"] == "failed" and not attempt["previous_evidence_retained"]
    assert "retained_snapshot_id" not in attempt
    assert attempt["posterror"]["flag"] == "not_evaluated"
    [record] = kg.get_rss_results()
    assert not record["intervals"]
    assert len(record["snapshots"]) == 1 and record["calculation"]["snapshot_id"] == 1


@pytest.mark.asyncio
async def test_incomplete_rss_is_current_until_replaced_by_new_profile(prepared):
    await kg.run_kinetics_fitting()
    await kg.calc_rss_errors()
    fit = prepared.fittings["wt - imd"]
    calculate = fit.calculate_ci95

    def partial(**options):
        calculate(**options)
        fit.df_fit_ci95_details.loc[0, ["Lower status", "Lower reason"]] = ["target_not_reached", "No crossing"]
        fit.df_fit_ci95_details.loc[0, "95% CI lower"] = float("nan")
        fit.fit_params_kinetics_ci95.loc[0, "95% CI lower"] = float("nan")

    with patch.object(fit, "calculate_ci95", partial):
        [attempt] = await kg.calc_rss_errors()
    assert attempt["status"] == "incomplete"
    [record] = kg.get_rss_results()
    assert record["intervals"][0]["Lower reason"] == "No crossing"
    assert record["intervals"][0]["95% CI lower"] is None
    with patch.object(fit, "calculate_ci95", return_value=None):
        [failed] = await kg.calc_rss_errors()
    assert failed["retained_snapshot_id"] == attempt["snapshot_id"]
    assert kg.get_rss_results()[0]["intervals"] == record["intervals"]
    [completed] = await kg.calc_rss_errors()
    assert completed["status"] == "completed" and "retained_snapshot_id" not in completed
    assert kg.get_rss_results()[0]["intervals"][0]["Lower status"] == "resolved"


@pytest.mark.asyncio
async def test_resaving_live_fitter_does_not_replace_submitted_endpoints(prepared):
    await kg.run_kinetics_fitting()
    await kg.calc_rss_errors()
    before = kg.get_rss_results()
    fit = prepared.fittings["wt - imd"]
    fit.df_fit_ci95_details.loc[0, "Upper reason"] = "local edit"
    fit.save_fit_result()
    assert before and kg.get_rss_results() == before
