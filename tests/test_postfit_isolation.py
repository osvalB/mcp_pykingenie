"""A failed post-fit check belongs to one dataset and one fit family."""

from copy import deepcopy

import pytest
from mcp import Client

from mcp_pykingenie.mcp import mcp
from mcp_pykingenie.tools import _pykingenie as kg
from mcp_pykingenie.tools import update_qc_config


@pytest.fixture
def batch(prepared):
    prepared.add_fitting(deepcopy(prepared.fittings["wt - imd"]), "other")
    return prepared


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["kinetics", "steady_state"])
async def test_classifier_error_is_local_and_preserves_saved_fits(batch, monkeypatch, kind):
    await kg.run_kinetics_fitting()
    await kg.run_steady_state_fitting()
    before = kg.get_qc_results(detail="full")
    params = kg.get_fitting_parameters()
    method = f"classify_{kind}_fits"
    classify = getattr(type(batch), method)

    def fail_first(view):
        if "wt - imd" in view.fittings:
            raise ValueError("missing model diagnostic")
        return classify(view)

    with monkeypatch.context() as patch:
        patch.setattr(type(batch), method, fail_first)
        async with Client(mcp) as client:
            result = await client.call_tool("get_qc_results", {"detail": "full"})
            assert not result.is_error, result.content
            rows = result.structured_content["result"]
            assert len(rows) == len(before) == 4
            for row, original in zip(rows, before, strict=True):
                if row["kind"] != kind or row["Dataset"] != "wt - imd":
                    assert row == original
                    continue
                assert row["fit_status"] == "converged"
                assert row["submission"] == original["submission"]
                assert row["postfit"]["flag"] == "not_evaluated"
                reasons = row["postfit"]["reasons"]
                assert "missing model diagnostic" in reasons[0]

            result = await client.call_tool("get_fitting_parameters", {"include_qc": True})
            assert not result.is_error, result.content
            records = result.structured_content["result"]
            for record in records:
                qc = record.pop("QC")
                family = "kinetics" if record["Fit type"] == "Kinetics" else "steady_state"
                if family == kind and record["Dataset"] == "wt - imd":
                    assert qc["postfit"] == "not_evaluated"
                    assert qc["postfit_reasons"] == reasons
                else:
                    assert qc["postfit"] == "pass"
                    assert "postfit_reasons" not in qc
            assert records == params
    assert kg.get_qc_results(detail="full") == before


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["kinetics", "steady_state"])
async def test_optional_diagnostic_failure_keeps_overall_verdict(batch, monkeypatch, kind):
    submit = kg.run_kinetics_fitting if kind == "kinetics" else kg.run_steady_state_fitting
    await submit()
    before, other = kg.get_qc_results(kind=kind, stage="postfit", detail="full")
    bounds = type(batch).check_parameter_bounds

    def fail_detail(view, **options):
        # The native classifier requests bounds with an explicit selection.
        if "_fitting_names" not in options and "wt - imd" in view.fittings:
            raise RuntimeError("bounds table unavailable")
        return bounds(view, **options)

    monkeypatch.setattr(type(batch), "check_parameter_bounds", fail_detail)
    first, second = kg.get_qc_results(kind=kind, stage="postfit", detail="full")
    assert second == other
    failed = first["postfit"].pop("bounds")
    assert failed["flag"] == "not_evaluated"
    assert "bounds table unavailable" in failed["reasons"][0]
    del before["postfit"]["bounds"]
    assert first == before


@pytest.mark.asyncio
async def test_disabled_postfit_skips_checks_and_preserves_original_verdict(prepared, monkeypatch):
    await kg.run_kinetics_fitting()
    update_qc_config("postfit", enabled=False)
    monkeypatch.setattr(type(prepared), "classify_kinetics_fits", lambda self: pytest.fail("QC is disabled"))
    [row] = kg.get_qc_results(kind="kinetics", stage="postfit", detail="full")
    assert row["postfit"] == {"flag": "disabled", "reasons": []}
    assert row["submission"]["postfit"]["flag"] == "pass"
