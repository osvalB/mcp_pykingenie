"""Preparation publishes a complete selection. QC reads can return partial evidence."""

from copy import deepcopy

import pytest
from mcp import Client
from mcp.server.mcpserver.exceptions import ToolError

from mcp_pykingenie.mcp import mcp
from mcp_pykingenie.tools import _pykingenie as kg
from mcp_pykingenie.tools import update_qc_config

FIRST, SECOND = "wt - imd", "mut - imd"


@pytest.fixture
def samples(prepared):
    rows = [row for row in kg.obtain_sample_info_table() if row["SampleID"] in (FIRST, SECOND)]
    kg.initiate_fitting_datasets(rows)
    return rows


def fail_one(monkeypatch, analyzer, name, error):
    classify = type(analyzer).classify_fittings

    def check(view, **options):
        if name in view.fittings:
            raise error
        return classify(view, **options)

    monkeypatch.setattr(type(analyzer), "classify_fittings", check)


@pytest.mark.asyncio
async def test_failed_preview_preserves_entire_selection_and_combined_table(prepared, samples, monkeypatch):
    await kg.run_steady_state_fitting()
    await kg.run_kinetics_fitting()
    await kg.calc_leave_one_out_errors()
    original = dict(prepared.fittings)
    params = kg.get_fitting_parameters()
    loo = kg.get_leave_one_out_results()
    saved = kg.get_qc_results(detail="full")
    verdicts = deepcopy(prepared.postfit_qc_results)
    table = prepared.get_fitting_results()
    assert {r["Dataset"] for r in params} == {FIRST, SECOND}
    assert {r["Fit type"] for r in params} == {"Kinetics", "Steady-state"}
    assert loo and verdicts and not table.empty

    with monkeypatch.context() as patch:
        fail_one(patch, prepared, SECOND, RuntimeError("missing pre-fit evidence"))
        async with Client(mcp) as client:
            result = await client.call_tool(
                "initiate_fitting_datasets", {"sample_info": samples, "structured": True, "trim_time": 2}
            )
        assert result.is_error
        assert SECOND in result.content[0].text and "missing pre-fit evidence" in result.content[0].text

    assert prepared.fittings_names == list(original)
    assert all(prepared.fittings[name] is fit for name, fit in original.items())
    assert prepared.fit_params_kinetics_all.equals(table)
    assert prepared.postfit_qc_results == verdicts
    assert kg.get_fitting_parameters() == params
    assert kg.get_leave_one_out_results() == loo
    assert kg.get_qc_results(detail="full") == saved

    # A successful evaluation can still rule out a kinetic fit.
    response = kg.initiate_fitting_datasets(samples, structured=True, trim_time=1e6)
    assert all(row["prefit"]["kinetics"] == "blocked" for row in response["datasets"])
    assert all(fit.trim_time == 1e6 for fit in prepared.fittings.values())
    assert prepared.fit_params_kinetics_all.empty and not prepared.postfit_qc_results
    assert not kg.get_fitting_parameters()


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [ValueError("bad curve"), RuntimeError()])
async def test_read_reports_prefit_error_only_for_affected_dataset(prepared, samples, monkeypatch, error):
    await kg.run_kinetics_fitting()
    options = {"detail": "full", "steady_state_model": "two_to_one", "fit_sigma": True}
    before = kg.get_qc_results(**options)
    with monkeypatch.context() as patch:
        fail_one(patch, prepared, FIRST, error)
        async with Client(mcp) as client:
            result = await client.call_tool("get_qc_results", options)
        assert not result.is_error, result.content
        rows = result.structured_content["result"]
        assert len(rows) == len(before) == 4
        for current, previous in zip(rows, before, strict=True):
            if current["Dataset"] == SECOND:
                assert current == previous
                continue
            preview = current["prefit"]
            assert preview["steady_state_model"] == "two_to_one" and preview["fit_sigma"]
            for kind in ("kinetics", "steady_state"):
                assert preview[kind] == "not_evaluated"
                assert (str(error) or type(error).__name__) in preview["reasons"][kind]
            assert {**current, "prefit": previous["prefit"]} == previous
        [row] = kg.get_qc_results(stage="prefit", kind="kinetics", datasets=[FIRST])
        assert row["prefit"]["kinetics"] == "not_evaluated"
        assert kg.get_qc_results(stage="prefit", datasets=[SECOND])[0]["prefit"]["kinetics"] == "possible"
    assert kg.get_qc_results(**options) == before


def test_invalid_preview_model_is_a_request_error(prepared):
    with pytest.raises(ToolError, match="Unknown steady-state fitting model"):
        kg.get_qc_results(stage="prefit", steady_state_model="unknown")


def test_disabled_prefit_and_plain_preparation_skip_classification(prepared, samples, monkeypatch):
    fail_one(monkeypatch, prepared, FIRST, RuntimeError("unexpected call"))
    assert FIRST in kg.initiate_fitting_datasets(samples)
    update_qc_config("prefit", enabled=False)
    response = kg.initiate_fitting_datasets(samples, structured=True)
    assert all(row["prefit"]["kinetics"] == "disabled" for row in response["datasets"])
    assert all(row["prefit"]["steady_state"] == "disabled" for row in kg.get_qc_results(stage="prefit"))
