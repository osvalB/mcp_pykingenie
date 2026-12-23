"""Separate a failed LOO retry from the estimates that still support QC."""

import json
from unittest.mock import patch

import pandas as pd
import pykingenie.fitter_surface as surface
import pytest
from mcp import Client

from mcp_pykingenie.mcp import mcp
from mcp_pykingenie.tools import _pykingenie as kg


def refit_limit(usable):
    """Exercise PyKinGenie's own per-omission exception handling."""
    solve = surface.fit_one_site_association

    def refit(**options):
        nonlocal usable
        if usable == 0:
            raise RuntimeError("optimizer stopped")
        usable -= 1
        return solve(**options)

    return patch.object(surface, "fit_one_site_association", refit)


@pytest.mark.asyncio
async def test_silent_retry_retains_the_original_loo_snapshot_until_a_real_recalculation(prepared):
    await kg.run_kinetics_fitting()
    await kg.calc_leave_one_out_errors()
    [original] = kg.get_leave_one_out_results(detail="full")
    await kg.calc_rss_errors()
    profiles = kg.get_rss_results()
    fit = prepared.fittings["wt - imd"]
    key = fit.active_fit_result
    rates = list(fit.k_off_loo)
    [before] = kg.get_qc_results(stage="posterror", kind="kinetics")

    async with Client(mcp) as client:
        with patch.object(fit, "calc_leave_one_out_errors", return_value=None):
            result = await client.call_tool("calc_leave_one_out_errors", {"structured": True})
        assert not result.is_error, result.content
        response = result.structured_content["result"]
        [silent] = response["datasets"]
        assert silent["status"] == "failed" and silent["previous_evidence_retained"]
        assert silent["snapshot_id"] == 3 and silent["retained_snapshot_id"] == 1
        assert "No leave-one-out" in silent["reason"]
        assert "Previous LOO results retained" in response["message"]
        assert "retry_omissions" not in silent and "omission_counts" not in silent
        assert silent["posterror"]["checks"] == before["posterror"]["checks"]
        with patch.object(fit, "calc_leave_one_out_errors", side_effect=RuntimeError()):
            result = await client.call_tool("calc_leave_one_out_errors", {"structured": True})
        [failed] = result.structured_content["result"]["datasets"]
        assert failed["status"] == "failed" and failed["reason"] == "RuntimeError"
        assert failed["retained_snapshot_id"] == 1

    fit.restore_fit_result(key, shared_smax=False)
    assert fit.k_off_loo == rates
    [saved] = kg.get_leave_one_out_results(detail="full")
    assert saved["summary"] == original["summary"] and saved["omissions"] == original["omissions"]
    first, *retries = saved["snapshots"]
    assert first == original["snapshots"][0]
    assert [row["retained_snapshot_id"] for row in retries] == [1, 1]
    assert kg.get_rss_results() == profiles

    # A real rerun can produce identical values. Its new tables count as fresh evidence.
    [repeat] = (await kg.calc_leave_one_out_errors(structured=True))["datasets"]
    assert repeat["status"] == "completed" and repeat["snapshot_id"] == 5
    [current] = kg.get_leave_one_out_results(detail="full")
    assert current["summary"] == original["summary"]
    with patch.object(fit, "calc_leave_one_out_errors", return_value=None):
        [retry] = (await kg.calc_leave_one_out_errors(structured=True))["datasets"]
    assert retry["status"] == "failed" and retry["retained_snapshot_id"] == 5


@pytest.mark.asyncio
@pytest.mark.parametrize("output", ["empty", "details_only", "saved_then_raised"])
async def test_partial_loo_retry_keeps_only_fresh_retry_diagnostics(prepared, output):
    await kg.run_kinetics_fitting()
    await kg.calc_leave_one_out_errors()
    [before] = kg.get_leave_one_out_results(detail="full")
    fit = prepared.fittings["wt - imd"]
    rates = list(fit.k_off_loo)

    def incomplete():
        assert fit.df_fit_loo is None and fit.df_fit_loo_details is None
        assert fit.k_off_loo is None
        if output == "details_only":
            fit.df_fit_loo_details = pd.DataFrame([{"Status": "failed", "Reason": "new omission failed"}])
        else:
            fit.df_fit_loo = pd.DataFrame()
        fit.save_fit_result()
        if output == "saved_then_raised":
            raise RuntimeError("refits stopped")

    with patch.object(fit, "calc_leave_one_out_errors", incomplete):
        [retry] = (await kg.calc_leave_one_out_errors(structured=True))["datasets"]
    assert retry["status"] == "failed" and retry["retained_snapshot_id"] == 1
    if output == "details_only":
        assert retry["omission_counts"] == {"failed": 1}
        assert retry["retry_omissions"] == [{"Status": "failed", "Reason": "new omission failed"}]
    else:
        assert "retry_omissions" not in retry and "omission_counts" not in retry
        assert ("refits stopped" if output == "saved_then_raised" else "No leave-one-out") in retry["reason"]
    fit.restore_fit_result(fit.active_fit_result)
    assert fit.k_off_loo == rates
    [saved] = kg.get_leave_one_out_results(detail="full")
    assert saved["summary"] == before["summary"] and saved["omissions"] == before["omissions"]


@pytest.mark.asyncio
async def test_silent_first_loo_after_refit_has_no_retained_estimates(prepared):
    await kg.run_kinetics_fitting()
    await kg.calc_leave_one_out_errors()
    await kg.run_kinetics_fitting(linked_smax=True)
    with patch.object(prepared.fittings["wt - imd"], "calc_leave_one_out_errors", return_value=None):
        [first] = (await kg.calc_leave_one_out_errors(structured=True))["datasets"]
    assert first["status"] == "failed" and not first["previous_evidence_retained"]
    assert "retained_snapshot_id" not in first and "No leave-one-out" in first["reason"]
    assert first["posterror"]["flag"] == "not_evaluated"
    [saved] = kg.get_leave_one_out_results(detail="full")
    assert saved["summary"] is None and saved["omissions"] is None


@pytest.mark.asyncio
@pytest.mark.parametrize("usable", [0, 1])
async def test_failed_loo_retry_preserves_active_and_archived_results(prepared, usable):
    await kg.run_kinetics_fitting(fitting_region="association")
    await kg.calc_leave_one_out_errors()
    await kg.calc_rss_errors()
    [previous] = kg.get_leave_one_out_results(detail="full")
    params = kg.get_kinetics_fitting_results()
    profiles = kg.get_rss_results()
    [before] = kg.get_qc_results(stage="posterror", kind="kinetics")
    fit = prepared.fittings["wt - imd"]
    key = fit.active_fit_result
    rates = list(fit.k_off_loo)
    with refit_limit(usable):
        response = await kg.calc_leave_one_out_errors(structured=True)
    [retry] = response["datasets"]
    assert retry["status"] == "failed" and retry["previous_evidence_retained"]
    assert f"{7 - usable} of 7 refits failed" in response["message"]
    assert "Previous LOO results retained" in response["message"]
    assert retry["posterror"]["flag"] == before["posterror"]["flag"]
    assert retry["posterror"]["checks"] == before["posterror"]["checks"]
    assert kg.get_rss_results() == profiles
    assert kg.get_kinetics_fitting_results() == params
    assert fit.k_off_loo == rates
    fit.restore_fit_result(key)
    assert fit.k_off_loo == rates
    fit.restore_fit_result(key, shared_smax=False)
    assert fit.k_off_loo == rates
    await kg.run_steady_state_fitting()
    [record] = kg.get_leave_one_out_results(detail="full")
    assert record["summary"] == previous["summary"]
    assert record["omissions"] == previous["omissions"]
    attempt = record["calculation"]
    assert attempt["status"] == "failed" and attempt["previous_evidence_retained"]
    assert attempt["omission_counts"]["failed"] == 7 - usable
    failed = attempt["retry_omissions"]
    assert [r["Status"] for r in failed] == ["success"] * usable + ["failed"] * (7 - usable)
    assert "optimizer stopped" in failed[-1]["Reason"]
    assert failed[-1]["k_off [1/s]"] is None
    [summary] = kg.get_qc_results(stage="posterror", kind="kinetics")
    assert "retry_omissions" not in summary["posterror"]["calculations"]["loo"]
    [full] = kg.get_qc_results(stage="posterror", kind="kinetics", detail="full")
    assert full["posterror"]["calculations"]["loo"] == attempt
    assert full["posterror"]["omissions"] == previous["omissions"]
    json.dumps(full, allow_nan=False)


@pytest.mark.asyncio
async def test_retry_with_estimates_and_failing_qc_replaces_previous_results(prepared):
    await kg.run_kinetics_fitting(fitting_region="association")
    await kg.calc_leave_one_out_errors()
    with refit_limit(0):
        await kg.calc_leave_one_out_errors()
    with refit_limit(2):
        [retry] = (await kg.calc_leave_one_out_errors(structured=True))["datasets"]
    assert retry["status"] == "completed" and retry["posterror"]["flag"] == "fail"
    [record] = kg.get_leave_one_out_results(detail="full")
    assert record["calculation"]["status"] == "completed"
    assert "retry_omissions" not in record["calculation"]
    assert sum(row["Status"] == "success" for row in record["omissions"]) == 2
    assert record["summary"][0]["k_off [1/s]"] is not None


@pytest.mark.asyncio
async def test_first_failed_loo_keeps_diagnostics_and_never_restores_an_older_fit(prepared):
    await kg.run_kinetics_fitting(fitting_region="association")
    await kg.calc_leave_one_out_errors()
    await kg.run_kinetics_fitting(fitting_region="association", linked_smax=True)
    with refit_limit(0):
        [first] = (await kg.calc_leave_one_out_errors(structured=True))["datasets"]
    assert first["status"] == "failed" and not first["previous_evidence_retained"]
    assert first["posterror"]["flag"] == "fail"
    [record] = kg.get_leave_one_out_results(detail="full")
    assert record["summary"][0]["k_off [1/s]"] is None
    assert len(record["omissions"]) == 7
    assert all("optimizer stopped" in r["Reason"] for r in record["omissions"])


@pytest.mark.asyncio
@pytest.mark.parametrize("interrupted", [True, False])
async def test_loo_retry_without_records_identifies_retained_coverage(prepared, interrupted):
    await kg.run_kinetics_fitting(fitting_region="association")
    fit = prepared.fittings["wt - imd"]
    for usable in (0, 1):
        # New omission records replace old coverage when neither attempt
        # provided enough refits to estimate a parameter.
        with refit_limit(usable):
            [source] = (await kg.calc_leave_one_out_errors(structured=True))["datasets"]
        assert source["status"] == "failed" and not source["previous_evidence_retained"]
        assert "retained_snapshot_id" not in source
        [original] = kg.get_leave_one_out_results(detail="full")
        assert sum(row["Status"] == "success" for row in original["omissions"]) == usable
        for raises in (interrupted, not interrupted):
            error = RuntimeError("refits aborted") if raises else None
            with patch.object(fit, "calc_leave_one_out_errors", return_value=None, side_effect=error):
                response = await kg.calc_leave_one_out_errors(structured=True)
            [retry] = response["datasets"]
            assert retry["status"] == "failed" and retry["previous_evidence_retained"]
            assert retry["retained_omissions_only"] and retry["retained_snapshot_id"] == source["snapshot_id"]
            assert "Previous LOO omission diagnostics retained" in response["message"]
            assert "Previous LOO results retained" not in response["message"]
            assert "retry_omissions" not in retry and "omission_counts" not in retry
            assert retry["posterror"]["flag"] == source["posterror"]["flag"] == "fail"
            assert retry["posterror"]["checks"] == source["posterror"]["checks"]
            fit.restore_fit_result(fit.active_fit_result)
            [saved] = kg.get_leave_one_out_results(detail="full")
            assert saved["summary"] == original["summary"] and saved["omissions"] == original["omissions"]
            assert saved["calculation"]["retained_omissions_only"]
            assert saved["snapshots"][-1]["retained_snapshot_id"] == source["snapshot_id"]


@pytest.mark.asyncio
async def test_exception_after_failed_retry_does_not_reuse_old_failure_details(prepared):
    await kg.run_kinetics_fitting(fitting_region="association")
    await kg.calc_leave_one_out_errors()
    original = kg.get_leave_one_out_results()
    async with Client(mcp) as client:
        with refit_limit(0):
            result = await client.call_tool("calc_leave_one_out_errors", {"structured": True})
        assert not result.is_error
        result = await client.call_tool("get_leave_one_out_results", {"detail": "full"})
        [record] = result.structured_content["result"]
        assert len(record["calculation"]["retry_omissions"]) == 7
        assert record["omissions"][0]["Status"] == "success"
        fit = prepared.fittings["wt - imd"]
        with patch.object(fit, "calc_leave_one_out_errors", side_effect=RuntimeError("no calculation")):
            result = await client.call_tool("calc_leave_one_out_errors", {})
        assert "Previous LOO results retained" in result.content[0].text
    [record] = kg.get_leave_one_out_results(detail="full")
    assert record["calculation"]["reason"] == "no calculation"
    assert "retry_omissions" not in record["calculation"]
    assert kg.get_leave_one_out_results() == original
