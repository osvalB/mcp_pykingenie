"""Distinguish observations used by a fit from the QC verdict on that fit."""

import numpy as np
import pytest
from mcp import Client

from mcp_pykingenie.mcp import mcp
from mcp_pykingenie.tools import _pykingenie as kg


@pytest.mark.asyncio
@pytest.mark.parametrize("wash", ["missing", "zero", "trimmed"])
async def test_dissociation_exclusions_match_the_fit_and_survive_reclassification(prepared, wash):
    fit = prepared.fittings["wt - imd"]
    if wash == "missing":
        fit.disso_lst[2] = np.full_like(fit.disso_lst[2], np.nan)
    elif wash == "zero":
        fit.disso_lst[2] = np.zeros_like(fit.disso_lst[2])
    else:
        fit.trim_time = 5
        fit.time_disso_lst[2] = fit.time_disso_lst[2][:10]
        fit.disso_lst[2] = fit.disso_lst[2][:10]

    [outcome] = (await kg.run_kinetics_fitting(fitting_region="dissociation", structured=True))["datasets"]
    assert outcome["fit_status"] == "converged"
    assert outcome["postfit"] == prepared.postfit_qc_results["wt - imd"]
    assert outcome["postfit"]["flag"] == "pass"
    assert outcome["selected_curves"] == 7
    assert outcome["fitted_curves"] == 6
    assert outcome["excluded_curves"] == [3]
    [detail] = outcome["exclusion_details"]
    assert detail["trace"] == 3
    reason = {"zero": "zero", "trimmed": "after trimming", "missing": "No finite dissociation"}
    assert reason[wash] in detail["reason"]
    assert {row["Trace"] for row in kg.create_export_df("fit")} == {1, 2, 4, 5, 6, 7}

    await kg.run_steady_state_fitting()
    prepared.set_postfit_qc(False)
    for level in ("summary", "full"):
        [row] = kg.get_qc_results(stage="postfit", kind="kinetics", detail=level)
        assert row["postfit"]["flag"] == "disabled"
        for key in ("postfit", "selected_curves", "fitted_curves", "excluded_curves", "exclusion_details"):
            assert row["submission"][key] == outcome[key]


@pytest.mark.asyncio
async def test_failed_joint_fit_does_not_reuse_previous_exclusions(prepared):
    fit = prepared.fittings["wt - imd"]
    fit.disso_lst[2] = np.full_like(fit.disso_lst[2], np.nan)
    [first] = (await kg.run_kinetics_fitting(fitting_region="dissociation", structured=True))["datasets"]
    assert first["excluded_curves"] == [3]
    with pytest.warns(UserWarning, match="kinetics fit failed"):
        response = await kg.run_kinetics_fitting(structured=True)
    [failed] = response["datasets"]
    assert "Fit failed. Post-fit QC = not_evaluated" in response["message"]
    assert failed["reasons"][0] in response["message"]
    assert failed["fit_status"] == "failed"
    assert failed["fitted_curves"] is None
    assert failed["excluded_curves"] == failed["exclusion_details"] == []
    [row] = kg.get_qc_results(stage="postfit", kind="kinetics")
    assert row["submission"]["excluded_curves"] == []


@pytest.mark.asyncio
async def test_forced_steady_state_reports_missing_measurements_not_proposed_exclusions(prepared):
    fit = prepared.fittings["wt - imd"]
    fit.assoc_lst[2] = np.full_like(fit.assoc_lst[2], np.nan)
    prepared.set_prefit_qc(equilibrium_max_slope=0.25)
    [outcome] = (await kg.run_steady_state_fitting(force=True, structured=True))["datasets"]
    assert outcome["prefit"]["excluded_curves"] == [3, 4, 5, 6, 7]
    assert outcome["excluded_curves"] == [3]
    assert outcome["fitted_curves"] == 6
    assert "No finite association" in outcome["exclusion_details"][0]["reason"]
    assert outcome["postfit"] == prepared.postfit_qc_results["wt - imd"]
    assert np.flatnonzero(np.isnan(fit.signal_ss_fit[0])).tolist() == [2]


@pytest.mark.asyncio
async def test_octet_unevaluated_equilibrium_excludes_only_steady_state_points(prepared):
    with pytest.warns(UserWarning, match="curves left out"):
        result = await kg.run_steady_state_fitting(structured=True)
    [steady] = result["datasets"]
    assert steady["selected_curves"] == 7 and steady["fitted_curves"] == 4
    assert steady["excluded_curves"] == [5, 6, 7]
    assert steady["exclusion_details"] == [
        {"trace": trace, "reason": "Equilibrium could not be evaluated"} for trace in (5, 6, 7)
    ]
    assert steady["warnings"][0] not in result["message"]
    assert "Used 4 of 7 curves" in result["message"]
    [params] = kg.get_fitting_parameters()
    assert params["Kd [µM]"] == pytest.approx(0.0190291, rel=1e-4)
    [kinetic] = (await kg.run_kinetics_fitting(structured=True))["datasets"]
    assert kinetic["fitted_curves"] == 7 and kinetic["excluded_curves"] == []


@pytest.mark.asyncio
async def test_steady_state_rss_counts_only_passing_observations(prepared):
    # The four retained doses support a point estimate but no RSS interval for four parameters.
    with pytest.warns(UserWarning, match="curves left out"):
        result = await kg.run_steady_state_fitting("two_to_one", fit_sigma=True, structured=True)
    [row] = result["datasets"]
    assert row["fitted_curves"] == 4 and row["posterror"]["flag"] == "warn"
    [profile] = kg.get_rss_results("steady_state")
    assert len(profile["intervals"]) == 2
    for interval in profile["intervals"]:
        assert interval["Lower status"] == interval["Upper status"] == "invalid_reference"
        assert interval["95% CI lower"] is interval["95% CI upper"] is None


@pytest.mark.asyncio
async def test_steady_state_equilibrium_exclusion_and_blocked_resubmission(prepared):
    prepared.set_prefit_qc(equilibrium_max_slope=0.25)
    with pytest.warns(UserWarning, match="curves left out"):
        plain = await kg.run_steady_state_fitting()
    with pytest.warns(UserWarning, match="curves left out"):
        report = await kg.run_steady_state_fitting(structured=True)
    [outcome] = report["datasets"]
    [warning] = outcome["warnings"]
    assert "curves left out" in warning and "4" in warning
    for message in (plain, report["message"]):
        assert message.count("Excluded trace 4 (Association did not reach equilibrium)") == 1
        assert warning not in message
    [saved] = kg.get_qc_results(kind="steady_state", stage="postfit")
    assert saved["submission"]["warnings"] == [warning]
    assert saved["submission"]["postfit"] == outcome["postfit"]
    assert outcome["excluded_curves"] == [4, 5, 6, 7]
    assert "equilibrium" in outcome["exclusion_details"][0]["reason"]
    assert outcome["fitted_curves"] == 3
    prepared.set_prefit_qc(association_min_points=100000)
    with pytest.warns(UserWarning, match="skipped"):
        [blocked] = (await kg.run_steady_state_fitting(structured=True))["datasets"]
    assert blocked["fit_status"] == "blocked"
    assert blocked["fitted_curves"] is None
    assert blocked["excluded_curves"] == blocked["exclusion_details"] == []


@pytest.mark.asyncio
async def test_multiple_equilibrium_exclusions_keep_unrelated_warnings(prepared, monkeypatch):
    prepared.set_prefit_qc(association_min_signal_to_noise=0.1, equilibrium_max_slope=0.2)
    submit = prepared.submit_steady_state_fitting
    extra = "Independent diagnostic unavailable."

    def with_diagnostic(**kwargs):
        batch = submit(**kwargs)
        batch["datasets"]["wt - imd"]["warnings"].append(extra)
        return batch

    monkeypatch.setattr(prepared, "submit_steady_state_fitting", with_diagnostic)
    with pytest.warns(UserWarning, match="curves left out"):
        report = await kg.run_steady_state_fitting(structured=True)
    [row] = report["datasets"]
    assert row["excluded_curves"] == [4, 5, 6, 7]
    for trace in row["excluded_curves"]:
        assert report["message"].count(f"Excluded trace {trace} ") == 1
    assert row["warnings"][0] not in report["message"]
    assert report["message"].count(extra) == 1


@pytest.mark.asyncio
async def test_missing_points_or_unscored_curves_are_not_exclusions(prepared):
    fit = prepared.fittings["wt - imd"]
    fit.disso_lst[2][::3] = np.nan
    prepared.set_postfit_qc(rmse_min_response=10)
    [outcome] = (await kg.run_kinetics_fitting(fitting_region="dissociation", structured=True))["datasets"]
    assert outcome["selected_curves"] == outcome["fitted_curves"] == 7
    assert outcome["excluded_curves"] == []
    assert outcome["postfit"] == prepared.postfit_qc_results["wt - imd"]


@pytest.mark.asyncio
@pytest.mark.parametrize("region, excluded", [("association", [3]), ("association_dissociation", [])])
async def test_fully_trimmed_association_can_still_contribute_a_wash(prepared, region, excluded):
    fit = prepared.fittings["wt - imd"]
    fit.trim_time = 5
    fit.time_assoc_lst[2] = fit.time_assoc_lst[2][:10]
    fit.assoc_lst[2] = fit.assoc_lst[2][:10]
    [outcome] = (await kg.run_kinetics_fitting(fitting_region=region, force=True, structured=True))["datasets"]
    assert outcome["fit_status"] == "converged"
    assert outcome["excluded_curves"] == excluded
    assert outcome["fitted_curves"] == 7 - len(excluded)


@pytest.mark.asyncio
async def test_text_and_mcp_summary_report_omissions_with_qc_disabled(prepared):
    fit = prepared.fittings["wt - imd"]
    fit.disso_lst[2] = np.full_like(fit.disso_lst[2], np.nan)
    prepared.set_postfit_qc(False)
    async with Client(mcp) as client:
        result = await client.call_tool("run_kinetics_fitting", {"fitting_region": "dissociation"})
        assert not result.is_error
        text = result.content[0].text
        assert "6 of 7" in text and "trace 3" in text and "No finite dissociation" in text
        assert "Fit converged. Post-fit QC = disabled" in text
        result = await client.call_tool("get_qc_results", {"kind": "kinetics", "stage": "postfit"})
        [row] = result.structured_content["result"]
        assert row["postfit"]["flag"] == "disabled"
        assert row["submission"]["excluded_curves"] == [3]
