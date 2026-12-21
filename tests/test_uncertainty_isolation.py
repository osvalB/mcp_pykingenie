"""Classification errors must leave estimates and other datasets available."""

from copy import deepcopy

import pytest
from mcp import Client

from mcp_pykingenie.mcp import mcp
from mcp_pykingenie.tools import _pykingenie as kg
from mcp_pykingenie.tools import _uncertainty, update_qc_config


@pytest.fixture
def batch(prepared):
    prepared.add_fitting(deepcopy(prepared.fittings["wt - imd"]), "other")
    return prepared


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
    applicable = _uncertainty._loo_applicable

    def check(fit):
        if fit is batch.fittings["wt - imd"]:
            raise ValueError("unavailable trace mask")
        return applicable(fit)

    monkeypatch.setattr(_uncertainty, "_loo_applicable", check)
    first, second = (await kg.calc_leave_one_out_errors(structured=True))["datasets"]
    assert first["status"] == "skipped"
    assert first["posterror"]["flag"] == "not_evaluated"
    assert "unavailable trace mask" in first["posterror"]["reasons"][0]
    assert second["status"] == "completed" and second["posterror"]["flag"] == "pass"
    assert [row["Dataset"] for row in kg.get_leave_one_out_results(detail="full")] == ["other"]
