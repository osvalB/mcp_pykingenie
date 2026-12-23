"""Classification errors must leave estimates and other datasets available."""

from copy import deepcopy
from unittest.mock import patch

import pandas as pd
import pytest
from mcp import Client
from pykingenie import surface_uncertainty

from mcp_pykingenie.mcp import mcp
from mcp_pykingenie.tools import _pykingenie as kg
from mcp_pykingenie.tools import update_qc_config


@pytest.fixture
def batch(prepared):
    prepared.add_fitting(deepcopy(prepared.fittings["wt - imd"]), "other")
    return prepared


@pytest.mark.asyncio
@pytest.mark.parametrize("tool", ["calc_leave_one_out_errors", "calc_rss_errors"])
async def test_uncertainty_refreshes_only_an_existing_table_after_each_batch(batch, tool):
    await kg.run_kinetics_fitting()
    await kg.run_steady_state_fitting()
    async with Client(mcp) as client:
        first = await client.call_tool(tool, {"datasets": ["wt - imd"]})
        assert not first.is_error
        assert not hasattr(batch, "fit_params_kinetics_all")
        assert set(batch.get_fitting_results()["Name"]) == {"wt - imd"}

        # Re-activating the other fit must include both active datasets.
        with patch.object(batch, "get_fitting_results", wraps=batch.get_fitting_results) as refresh:
            second = await client.call_tool(tool, {"datasets": ["other"]})
            assert not second.is_error
            refresh.assert_called_once_with()
        assert set(batch.fit_params_kinetics_all["Name"]) == {"wt - imd", "other"}
        if tool == "calc_leave_one_out_errors":
            assert "Warning —" not in second.content[0].text
        cached = batch.fit_params_kinetics_all.copy()
        pd.testing.assert_frame_equal(cached, batch.get_fitting_results())


@pytest.mark.asyncio
async def test_failed_and_skipped_loo_still_refresh_the_table_once(batch):
    await kg.run_kinetics_fitting()
    expected = batch.get_fitting_results()
    await kg.run_steady_state_fitting()
    assert batch.fit_params_kinetics_all.empty

    def applicable(fit):
        if fit is batch.fittings["wt - imd"]:
            raise ValueError("bad mask")
        return True

    with (
        patch.object(batch, "get_fitting_results", wraps=batch.get_fitting_results) as refresh,
        patch.object(surface_uncertainty, "_loo_applicable", applicable),
        patch.object(batch.fittings["other"], "calc_leave_one_out_errors", side_effect=RuntimeError("refit failed")),
    ):
        rows = (await kg.calc_leave_one_out_errors(structured=True))["datasets"]
    assert [row["status"] for row in rows] == ["skipped", "failed"]
    refresh.assert_called_once_with()
    pd.testing.assert_frame_equal(batch.fit_params_kinetics_all, expected)


@pytest.mark.asyncio
async def test_invalid_active_fit_does_not_hide_other_results_during_table_refresh(batch):
    await kg.run_kinetics_fitting()
    before = batch.get_fitting_results()
    batch.fittings["wt - imd"].assoc_lst[0][0] += 1
    with pytest.warns(UserWarning, match="combined.*wt - imd"):
        first, other = await kg.calc_rss_errors()
    assert first["status"] == "failed" and other["status"] == "completed"
    pd.testing.assert_frame_equal(batch.fit_params_kinetics_all, before)


@pytest.mark.asyncio
async def test_loo_refresh_warning_appears_once_after_all_dataset_verdicts(batch):
    batch.add_fitting(deepcopy(batch.fittings["wt - imd"]), "stale")
    await kg.run_kinetics_fitting()
    before = batch.get_fitting_results().copy()
    batch.fittings["stale"].assoc_lst[0][0] += 1
    selection = {"datasets": ["wt - imd", "other"]}
    async with Client(mcp) as client:
        with pytest.warns(UserWarning, match="combined.*stale"):
            plain = await client.call_tool("calc_leave_one_out_errors", selection)
        with pytest.warns(UserWarning, match="combined.*stale"):
            structured = await client.call_tool("calc_leave_one_out_errors", {**selection, "structured": True})
    assert not plain.is_error and not structured.is_error
    report = structured.structured_content["result"]
    first, second = report["datasets"]
    [warning] = first["warnings"]
    assert "Previous combined kinetic table retained" in warning and "stale" in warning
    assert second["warnings"] == [warning]
    for message in (plain.content[0].text, report["message"]):
        assert message.endswith(f"\nWarning — {warning}")
        assert message.count(warning) == 1
        for row in (first, second):
            assert f"{row['Dataset']} — LOO completed. Uncertainty QC = pass." in message
            assert row["status"] == "completed" and row["posterror"]["flag"] == "pass"
            assert warning not in row["posterror"]["reasons"]
    pd.testing.assert_frame_equal(batch.fit_params_kinetics_all, before)


def break_first_classifier(monkeypatch, analysis):
    classify = type(analysis).classify_posterror_qc

    def classify_with_error(view):
        if "wt - imd" in view.fittings:
            raise ValueError("missing precision diagnostic")
        return classify(view)

    monkeypatch.setattr(type(analysis), "classify_posterror_qc", classify_with_error)


def check_verdict_pair(first, second):
    assert first["Dataset"] == "wt - imd"
    assert first["posterror"]["flag"] == "not_evaluated"
    assert "missing precision diagnostic" in first["posterror"]["reasons"][0]
    assert first["posterror"]["checks"] == {}
    assert second["Dataset"] == "other"
    assert second["posterror"]["flag"] == "pass"
    assert second["posterror"]["checks"]


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["loo", "rss"])
async def test_classifier_exception_does_not_abort_an_uncertainty_batch(batch, monkeypatch, method):
    await kg.run_kinetics_fitting()
    params = kg.get_kinetics_fitting_results()
    with monkeypatch.context() as patch:
        break_first_classifier(patch, batch)
        if method == "loo":
            response = await kg.calc_leave_one_out_errors(structured=True)
            first, second = response["datasets"]
            assert "LOO completed. Uncertainty QC = not_evaluated." in response["message"]
            assert "missing precision diagnostic" in response["message"]
            assert "other — LOO completed. Uncertainty QC = pass." in response["message"]
            evidence = kg.get_leave_one_out_results(detail="full")
            field, table = "omissions", "omissions"
        else:
            first, second = await kg.calc_rss_errors()
            evidence = kg.get_rss_results()
            field, table = "endpoints", "intervals"
        assert first["status"] == second["status"] == "completed"
        check_verdict_pair(first, second)
        assert [row["Dataset"] for row in evidence] == ["wt - imd", "other"]
        assert all(row[table] for row in evidence)
        full = kg.get_qc_results(kind="kinetics", detail="full")
        check_verdict_pair(*full)
        assert full[0]["posterror"]["parameters"] == []
        assert full[0]["posterror"]["diagnostics"] == {}
        for row, stored in zip(full, evidence, strict=True):
            assert row["posterror"][field] == stored[table]
            assert row["posterror"]["calculations"][method]["status"] == "completed"
        flags = {row["Dataset"]: row["QC"] for row in kg.get_fitting_parameters(include_qc=True)}
        assert flags["wt - imd"]["posterror"] == "not_evaluated"
        assert flags["wt - imd"]["posterror_reasons"] == first["posterror"]["reasons"]
        assert flags["other"]["posterror"] == "pass"
    assert kg.get_kinetics_fitting_results() == params
    restored = kg.get_qc_results(kind="kinetics", stage="posterror")
    assert [row["posterror"]["flag"] for row in restored] == ["pass", "pass"]


@pytest.mark.asyncio
async def test_steady_state_submission_and_reads_survive_classifier_error(batch, monkeypatch):
    break_first_classifier(monkeypatch, batch)
    async with Client(mcp) as client:
        result = await client.call_tool("run_steady_state_fitting", {})
        assert not result.is_error
        message = result.content[0].text
        assert "wt - imd — Fit converged. Post-fit QC = pass. Uncertainty QC = not_evaluated." in message
        assert "missing precision diagnostic" in message
        assert "other — Fit converged. Post-fit QC = pass. Uncertainty QC = pass." in message
        result = await client.call_tool("get_qc_results", {"kind": "steady_state", "detail": "full"})
        assert not result.is_error
        rows = result.structured_content["result"]
        check_verdict_pair(*rows)
        assert all(row["posterror"]["endpoints"] for row in rows)
    assert len(kg.get_rss_results(kind="steady_state")) == 2
    assert {row["Dataset"] for row in kg.get_fitting_parameters()} == {"wt - imd", "other"}


@pytest.mark.asyncio
async def test_disabled_uncertainty_checks_stay_disabled(batch, monkeypatch):
    update_qc_config("posterror", enabled=False)
    monkeypatch.setattr(type(batch), "classify_posterror_qc", lambda self: pytest.fail("QC is disabled"))
    await kg.run_kinetics_fitting()
    rows = (await kg.calc_leave_one_out_errors(structured=True))["datasets"]
    assert all(row["status"] == "completed" and row["posterror"]["flag"] == "disabled" for row in rows)


@pytest.mark.asyncio
async def test_loo_eligibility_error_only_skips_the_affected_dataset(batch, monkeypatch):
    await kg.run_kinetics_fitting()
    applicable = surface_uncertainty._loo_applicable

    def check(fit):
        if fit is batch.fittings["wt - imd"]:
            raise ValueError("unavailable trace mask")
        return applicable(fit)

    monkeypatch.setattr(surface_uncertainty, "_loo_applicable", check)
    first, second = (await kg.calc_leave_one_out_errors(structured=True))["datasets"]
    assert first["status"] == "skipped"
    assert first["posterror"]["flag"] == "not_evaluated"
    assert "unavailable trace mask" in first["posterror"]["reasons"][0]
    assert second["status"] == "completed" and second["posterror"]["flag"] == "pass"
    assert [row["Dataset"] for row in kg.get_leave_one_out_results(detail="full")] == ["other"]
