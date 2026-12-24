import json
from copy import deepcopy

import numpy as np
import pytest
from mcp import Client
from mcp.server.mcpserver.exceptions import ToolError

from mcp_pykingenie.mcp import mcp
from mcp_pykingenie.tools import _pykingenie as kg
from mcp_pykingenie.tools import update_qc_config
from mcp_pykingenie.tools._results import json_value


def uncertainty(kind="kinetics", detail="summary"):
    [row] = kg.get_qc_results(stage="posterror", kind=kind, detail=detail)
    return row["posterror"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("tool", "options"),
    [("calc_leave_one_out_errors", {}), ("calc_leave_one_out_errors", {"structured": True}), ("calc_rss_errors", {})],
)
async def test_uncertainty_without_datasets_returns_actionable_error(tool, options):
    async with Client(mcp) as client:
        result = await client.call_tool(tool, options)
        assert result.is_error
        message = result.content[0].text
        assert "initiate_fitting_datasets" in message and "run_kinetics_fitting" in message
    assert kg.get_leave_one_out_results(detail="full") == []
    assert kg.get_rss_results() == []
    assert kg.get_qc_results(stage="posterror") == []


@pytest.mark.asyncio
async def test_empty_selection_does_not_calculate_or_suggest_rebuilding_datasets(prepared):
    await kg.run_kinetics_fitting()
    for tool in (kg.calc_leave_one_out_errors, kg.calc_rss_errors):
        with pytest.raises(ToolError, match="No datasets selected"):
            await tool(datasets=[])
    assert uncertainty(detail="full")["snapshots"] == []


@pytest.mark.asyncio
@pytest.mark.parametrize("tool", ["run_steady_state_fitting", "calc_leave_one_out_errors"])
@pytest.mark.parametrize("flag", ["pass", "warn", "fail", "disabled"])
async def test_uncertainty_verdict_and_reasons_in_mcp_messages(prepared, tool, flag):
    if flag == "disabled":
        update_qc_config("posterror", enabled=False)
    elif flag != "pass":
        limit = 1.00001 if flag == "fail" else 100
        update_qc_config(
            "posterror", {"loo_cv_warn": 1, "loo_cv_fail": limit, "rss_width_warn": 1, "rss_width_fail": limit}
        )
    if tool == "calc_leave_one_out_errors":
        await kg.run_kinetics_fitting()
    async with Client(mcp) as client:
        plain = await client.call_tool(tool, {})
        structured = await client.call_tool(tool, {"structured": True})
        assert not plain.is_error and not structured.is_error
        result = structured.structured_content
        if "result" in result:
            result = result["result"]
        [row] = result["datasets"]
        assert row["posterror"]["flag"] == flag
        for message in (plain.content[0].text, result["message"]):
            assert f"Uncertainty QC = {flag}." in message
            for reason in row["posterror"]["reasons"]:
                assert reason in message
            if tool == "run_steady_state_fitting":
                assert "Fit converged. Post-fit QC = pass." in message
            else:
                assert "wt - imd — LOO completed." in message


@pytest.mark.asyncio
async def test_kinetic_submission_and_skipped_calculations_have_no_uncertainty_yet(prepared):
    for enabled in (True, False):
        update_qc_config("posterror", enabled=enabled)
        flag = "not_evaluated" if enabled else "disabled"
        [rss] = await kg.calc_rss_errors()
        loo = await kg.calc_leave_one_out_errors(structured=True)
        assert rss["status"] == loo["datasets"][0]["status"] == "skipped"
        assert rss["posterror"]["flag"] == loo["datasets"][0]["posterror"]["flag"] == flag
        assert f"Uncertainty QC = {flag}." in loo["message"]
    update_qc_config("posterror", enabled=True)
    result = await kg.run_kinetics_fitting(structured=True)
    assert result["datasets"][0]["posterror"]["flag"] == "not_evaluated"
    assert "Uncertainty QC = not_evaluated." in result["message"]
    assert not kg.get_rss_results() and not kg.get_leave_one_out_results()


@pytest.mark.asyncio
async def test_failed_loo_shows_the_source_of_the_remaining_verdict(prepared, monkeypatch):
    fit = prepared.fittings["wt - imd"]
    prepared.add_fitting(deepcopy(fit), "other")
    await kg.run_kinetics_fitting()
    [rss] = await kg.calc_rss_errors(datasets=["wt - imd"])

    def fail():
        raise RuntimeError("optimizer stopped")

    monkeypatch.setattr(fit, "calc_leave_one_out_errors", fail)
    message = await kg.calc_leave_one_out_errors()
    assert f"wt - imd — LOO failed. Uncertainty QC = {rss['posterror']['flag']}." in message
    assert "The verdict uses RSS." in message
    assert "optimizer stopped" in message
    assert "other — LOO completed. Uncertainty QC = pass." in message
    fit.assoc_lst[0][0] += 1
    [invalid] = await kg.calc_rss_errors(datasets=["wt - imd"])
    assert invalid["status"] == "failed" and invalid["posterror"]["flag"] == "not_evaluated"


@pytest.mark.asyncio
async def test_completed_loo_can_fail_qc_under_default_thresholds(prepared):
    table = kg.obtain_sample_info_table()
    selected = [table[i] for i in (0, 1, 6)]
    for row in selected:
        row["Select"] = True
    kg.initiate_fitting_datasets(selected)
    await kg.run_kinetics_fitting(fitting_region="association")
    text = await kg.calc_leave_one_out_errors()
    assert "LOO completed. Uncertainty QC = fail." in text
    assert "LOO CV" in text
    assert uncertainty()["checks"]["loo_robustness"] == "fail"


@pytest.mark.asyncio
async def test_loo_then_rss_combines_only_saved_evidence(prepared, monkeypatch):
    assert kg.get_leave_one_out_results() == []
    await kg.run_kinetics_fitting(linked_smax=True)
    before = kg.get_kinetics_fitting_results()
    assert kg.get_leave_one_out_results() == []
    assert kg.get_rss_results() == []
    assert uncertainty()["flag"] == "not_evaluated"
    assert uncertainty()["checks"] == {}
    [loo] = (await kg.calc_leave_one_out_errors(structured=True))["datasets"]
    assert loo["status"] == "completed"
    assert set(loo["posterror"]["checks"]) == {"loo_coverage", "loo_robustness", "loo_influence"}
    omissions = kg.get_leave_one_out_results(detail="omissions")
    assert [row["Trace"] for row in omissions] == list(range(1, 8))
    assert {"Smax_ID", "Cycle_ID", "Status", "Reason"} <= omissions[0].keys()
    [rss] = await kg.calc_rss_errors()
    assert rss["status"] == "completed"
    assert len(rss["posterror"]["checks"]) == 4
    [profiles] = kg.get_rss_results()
    assert all(row["Bound factors"] for row in profiles["intervals"])
    [params] = kg.get_fitting_parameters(include_qc=True)
    assert params["QC"]["posterror"] == rss["posterror"]["flag"]
    [direct] = prepared.classify_posterror_qc().values()
    [steady] = (await kg.run_steady_state_fitting(structured=True))["datasets"]
    assert set(steady["posterror"]["checks"]) == {"rss_precision"}
    assert {row["kind"] for row in kg.get_rss_results(kind="all")} == {"kinetics", "steady_state"}

    def never(*args, **kwargs):
        pytest.fail("Reading diagnostics or changing thresholds must not run a calculation")

    fit = next(iter(prepared.fittings.values()))
    for attr in ("calculate_ci95", "calc_leave_one_out_errors", "fit_one_site_assoc_and_disso"):
        monkeypatch.setattr(type(fit), attr, never)
    data = uncertainty(detail="full")
    assert data["parameters"] == json_value(direct["parameters"])
    assert data["flag"] == direct["flag"]
    assert data["endpoints"] == profiles["intervals"]
    assert data["most_influential"] and data["omissions"]
    assert kg.get_leave_one_out_results(detail="omissions") == omissions
    assert kg.get_kinetics_fitting_results() == before
    json.dumps(data, allow_nan=False)
    update_qc_config("posterror", {"rss_width_warn": 1, "rss_width_fail": 1.00001})
    assert uncertainty()["checks"]["rss_precision"] == "fail"
    assert kg.get_rss_results() == [profiles]
    update_qc_config("posterror", enabled=False)
    assert uncertainty()["flag"] == "disabled"
    assert kg.get_rss_results() == [profiles]


@pytest.mark.asyncio
async def test_single_curve_uses_rss_only(prepared, monkeypatch):
    rows = kg.obtain_sample_info_table()[:1]
    rows[0]["Select"] = True
    kg.initiate_fitting_datasets(rows)
    await kg.run_kinetics_fitting()
    fit = next(iter(prepared.fittings.values()))
    monkeypatch.setattr(fit, "calc_leave_one_out_errors", lambda: pytest.fail("LOO unavailable"))
    result = await kg.calc_leave_one_out_errors(structured=True)
    [loo] = result["datasets"]
    assert loo["status"] == "not_applicable" and "calc_rss_errors" in loo["reason"]
    assert "LOO not_applicable. Uncertainty QC = not_evaluated." in result["message"]
    assert not loo["posterror"]["loo_applicable"]
    assert kg.get_leave_one_out_results() == []
    assert uncertainty(detail="full")["snapshots"] == []
    [rss] = await kg.calc_rss_errors()
    assert rss["status"] == "completed"
    assert set(uncertainty()["checks"]) == {"rss_precision"}
    assert f"Uncertainty QC = {rss['posterror']['flag']}. The verdict uses RSS." in await kg.calc_leave_one_out_errors()
    [snapshot] = uncertainty(detail="full")["snapshots"]
    assert snapshot["method"] == "rss" and snapshot["snapshot_id"] == 1


@pytest.mark.asyncio
async def test_failed_profile_is_isolated_and_preserves_original_fit(prepared, monkeypatch):
    fit = next(iter(prepared.fittings.values()))
    prepared.add_fitting(deepcopy(fit), "other")
    await kg.run_kinetics_fitting(linked_smax=True)
    params = kg.get_fitting_parameters()
    quality = kg.get_qc_results(stage="postfit")
    with pytest.raises(ToolError, match="Unknown datasets"):
        await kg.calc_rss_errors(datasets=["other", "absent"])
    assert not kg.get_rss_results()

    def fail(**kwargs):
        raise RuntimeError("optimizer stopped")

    monkeypatch.setattr(fit, "calculate_ci95", fail)
    failed, good = await kg.calc_rss_errors()
    assert failed["status"] == "failed" and "optimizer stopped" in failed["reason"]
    assert failed["posterror"]["flag"] == "not_evaluated"
    assert good["status"] == "completed"
    [previous] = kg.get_rss_results(datasets=["other"])
    monkeypatch.setattr(prepared.fittings["other"], "calculate_ci95", fail)
    [retry] = await kg.calc_rss_errors(datasets=["other"])
    assert retry["status"] == "failed" and retry["previous_evidence_retained"]
    [retained] = kg.get_rss_results(datasets=["other"])
    assert retained["intervals"] == previous["intervals"]
    assert retained["calculation"]["status"] == "failed"
    assert kg.get_fitting_parameters() == params
    assert kg.get_qc_results(stage="postfit") == quality


@pytest.mark.asyncio
async def test_missing_endpoints_secondary_roles_and_bound_retries(prepared, monkeypatch):
    fit = next(iter(prepared.fittings.values()))
    calculate = fit.fit_steady_state_two_site

    def simulate(**kwargs):
        calculate(**kwargs)
        # Keep the model's real roles and make endpoint conditions deterministic across solvers.
        data = fit.df_fit_ci95_details
        data.loc[0, ["95% CI lower", "95% CI upper"]] = [fit.params[0] * 0.9, fit.params[0] * 1.1]
        data.loc[0, ["Lower status", "Upper status"]] = "resolved"
        data.loc[1, ["Lower status", "Lower reason"]] = ["target_not_reached", "No RSS crossing"]
        data.loc[1, "95% CI lower"] = np.nan

    monkeypatch.setattr(fit, "fit_steady_state_two_site", simulate)
    # Keep all seven observations so the four-parameter profile can attempt bound retries.
    await kg.run_steady_state_fitting("two_to_one", fit_sigma=True, force=True)
    report = uncertainty("steady_state", "full")
    assert report["flag"] == "warn"
    sigma = report["diagnostics"]["rss_precision"]["parameters"][1]
    assert sigma["Role"] == "secondary" and sigma["Flag"] == "fail"
    endpoint = report["endpoints"][1]
    assert endpoint["95% CI lower"] is None
    assert endpoint["Lower reason"] == "No RSS crossing" and endpoint["Bound factors"]
    json.dumps(report, allow_nan=False)


@pytest.mark.asyncio
async def test_failed_omission_keeps_trace_and_reason(prepared, monkeypatch):
    await kg.run_kinetics_fitting()
    fit = next(iter(prepared.fittings.values()))
    calculate = fit.calc_leave_one_out_errors

    def simulate(**kwargs):
        calculate(**kwargs)
        table = fit.df_fit_loo_details
        table.loc[0, ["Status", "Reason"]] = ["failed", "No convergence"]
        table.loc[0, ["Kd [µM]", "k_off [1/s]"]] = np.nan

    monkeypatch.setattr(fit, "calc_leave_one_out_errors", simulate)
    await kg.calc_leave_one_out_errors()
    [data] = kg.get_leave_one_out_results(detail="full")
    first = data["omissions"][0]
    assert first["Status"] == "failed" and first["Trace"] == 1 and first["Reason"] == "No convergence"
    assert first["Kd [µM]"] is None
    await kg.run_kinetics_fitting()
    assert not kg.get_leave_one_out_results(detail="full")
    assert uncertainty()["flag"] == "not_evaluated"


def test_invalid_evidence_requests_are_explicit():
    with pytest.raises(ToolError, match="detail"):
        kg.get_leave_one_out_results(detail="unknown")
    with pytest.raises(ToolError, match="fit kind"):
        kg.get_rss_results(kind="unknown")
