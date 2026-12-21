"""Original post-error assessments belong to calculations on a particular fit."""

import json
from copy import deepcopy

import pytest
from mcp import Client

from mcp_pykingenie.mcp import mcp
from mcp_pykingenie.tools import _pykingenie as kg
from mcp_pykingenie.tools import reset_qc_config, update_qc_config


def report(kind="kinetics", detail="full"):
    [row] = kg.get_qc_results(stage="posterror", kind=kind, detail=detail)
    return row["posterror"]


@pytest.mark.asyncio
async def test_loo_and_rss_snapshots_keep_original_checks_and_settings_across_retries(prepared):
    await kg.run_kinetics_fitting()
    assert report()["snapshots"] == []
    update_qc_config("posterror", {"loo_cv_warn": 1, "loo_cv_fail": 2})
    [loo] = (await kg.calc_leave_one_out_errors(structured=True))["datasets"]
    assert loo["posterror"]["flag"] == "fail"
    [first] = report()["snapshots"]
    assert first["snapshot_id"] == loo["snapshot_id"] == 1
    assert first["method"] == "loo" and first["status"] == "completed"
    assert first["qc_config"]["settings"]["loo_cv_fail"] == 2
    assert first["posterror"]["methods"] == ["loo"]
    for key in ("flag", "reasons", "checks"):
        assert first["posterror"][key] == loo["posterror"][key]
    reset_qc_config("posterror")
    # The guide compares all three points in time in one MCP response.
    async with Client(mcp) as client:
        result = await client.call_tool("get_qc_results", {"kind": "kinetics", "detail": "full"})
        assert not result.is_error
        [row] = result.structured_content["result"]
    assert row["submission"]["qc_config"]["posterror"]["settings"]["loo_cv_fail"] == 60
    assert row["posterror"]["flag"] == "pass"
    assert row["posterror"]["snapshots"] == [first]
    assert "snapshots" not in report(detail="summary")
    [rss] = await kg.calc_rss_errors()
    one, two = report()["snapshots"]
    assert one == first
    assert two["snapshot_id"] == rss["snapshot_id"] == 2
    assert two["method"] == "rss"
    assert two["posterror"]["methods"] == ["loo", "rss"]
    assert two["posterror"]["checks"] == rss["posterror"]["checks"]
    assert two["qc_config"]["settings"]["loo_cv_fail"] == 60
    assert two["qc_config"]["rss_width_limits"]["plain_one_to_one"] == {"warn": 5, "fail": 20}
    assert "calculations" not in two["posterror"]
    await kg.calc_leave_one_out_errors()
    current = report()
    assert current["snapshots"][:2] == [first, two]
    third = current["snapshots"][2]
    assert third["method"] == "loo" and third["posterror"]["flag"] == "pass"
    assert current["calculations"]["loo"]["snapshot_id"] == third["snapshot_id"] == 3
    assert kg.get_leave_one_out_results(detail="full")[0]["snapshots"] == [first, third]
    assert kg.get_rss_results()[0]["snapshots"] == [two]
    assert "snapshots" not in kg.get_leave_one_out_results()[0]
    json.dumps(current, allow_nan=False)


@pytest.mark.asyncio
async def test_automatic_steady_state_and_disabled_kinetic_snapshots_are_independent(prepared):
    await kg.run_kinetics_fitting()
    update_qc_config("posterror", enabled=False)
    await kg.calc_leave_one_out_errors()
    [kinetic] = report()["snapshots"]
    assert kinetic["qc_config"] == {"enabled": False, "settings": None}
    assert kinetic["posterror"]["flag"] == "disabled" and kinetic["posterror"]["methods"] == []
    reset_qc_config("posterror")
    update_qc_config("posterror", {"rss_width_warn": 1.01, "rss_width_fail": 1.02})
    [row] = (await kg.run_steady_state_fitting(structured=True))["datasets"]
    assert row["posterror"]["flag"] == "fail"
    reset_qc_config("posterror")
    async with Client(mcp) as client:
        result = await client.call_tool("get_rss_results", {"kind": "steady_state"})
        assert not result.is_error
        [profiles] = result.structured_content["result"]
    [steady] = profiles["snapshots"]
    assert profiles["calculation"]["snapshot_id"] == steady["snapshot_id"] == 1
    assert steady["method"] == "rss" and steady["status"] == "recorded_during_fit"
    assert steady["posterror"]["flag"] == "fail" and steady["posterror"]["methods"] == ["rss"]
    assert steady["qc_config"]["rss_width_limits"]["plain_one_to_one"]["fail"] == 1.02
    assert report("steady_state")["flag"] == "pass"
    assert report("steady_state")["snapshots"] == [steady]
    assert report()["snapshots"] == [kinetic]
    await kg.run_kinetics_fitting()
    assert report()["snapshots"] == []
    assert report("steady_state")["snapshots"] == [steady]


@pytest.mark.asyncio
async def test_failed_retries_reference_retained_calculation_without_changing_it(prepared, monkeypatch):
    await kg.run_kinetics_fitting()
    await kg.calc_leave_one_out_errors()
    [original] = report()["snapshots"]
    update_qc_config("posterror", {"loo_cv_warn": 1, "loo_cv_fail": 2})

    def fail():
        raise RuntimeError("optimizer stopped")

    monkeypatch.setattr(prepared.fittings["wt - imd"], "calc_leave_one_out_errors", fail)
    for _ in range(2):
        [attempt] = (await kg.calc_leave_one_out_errors(structured=True))["datasets"]
        assert attempt["retained_snapshot_id"] == original["snapshot_id"]
    prior, *retries = report()["snapshots"]
    assert len(retries) == 2 and prior == original
    assert original["posterror"]["flag"] == "pass"
    for retry in retries:
        assert retry["status"] == "failed" and retry["reason"] == "optimizer stopped"
        assert retry["previous_evidence_retained"] and retry["retained_snapshot_id"] == 1
        assert retry["posterror"]["flag"] == "fail"
        assert retry["qc_config"]["settings"]["loo_cv_fail"] == 2


@pytest.mark.asyncio
async def test_snapshot_isolation_for_selected_datasets_and_qc_errors(batch_analyzer, monkeypatch):
    await kg.run_kinetics_fitting()

    def fail(self):
        raise ValueError("unavailable precision diagnostic")

    with monkeypatch.context() as patch:
        patch.setattr(type(batch_analyzer), "classify_posterror_qc", fail)
        await kg.calc_leave_one_out_errors(datasets=["other"])
    first, other = kg.get_qc_results(stage="posterror", kind="kinetics", detail="full")
    assert first["posterror"]["snapshots"] == []
    assert other["posterror"]["flag"] == "pass"
    [snapshot] = other["posterror"]["snapshots"]
    assert snapshot["status"] == "completed" and snapshot["posterror"]["flag"] == "not_evaluated"
    assert "unavailable precision diagnostic" in snapshot["posterror"]["reasons"][0]
    snapshot["posterror"]["reasons"].clear()
    snapshot["qc_config"]["settings"]["loo_cv_fail"] = -1
    [saved] = kg.get_leave_one_out_results(detail="full")[0]["snapshots"]
    assert saved["posterror"]["reasons"] and saved["qc_config"]["settings"]["loo_cv_fail"] == 60


@pytest.fixture
def batch_analyzer(prepared):
    prepared.add_fitting(deepcopy(prepared.fittings["wt - imd"]), "other")
    return prepared
