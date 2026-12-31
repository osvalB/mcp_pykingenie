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
@pytest.mark.parametrize("failure", ["exception", "missing_bounds"])
async def test_submission_and_reclassification_agree_when_qc_is_unavailable(batch, monkeypatch, kind, failure):
    method = f"classify_{kind}_fits"
    classify = getattr(type(batch), method)
    calls = []

    def fail_first(view, *, fitting_names=None, **options):
        names = tuple(view.fittings if fitting_names is None else fitting_names)
        calls.append(names)
        if "wt - imd" in names:
            if failure == "exception":
                raise ValueError("missing model diagnostic")
            return {}  # PyKinGenie omits a fit with no bounds table.
        return classify(view, fitting_names=fitting_names, **options)

    with monkeypatch.context() as patch:
        patch.setattr(type(batch), method, fail_first)
        async with Client(mcp) as client:
            result = await client.call_tool(f"run_{kind}_fitting", {"structured": True})
            assert not result.is_error, result.content
            assert calls == [("wt - imd",), ("other",)]
            response = result.structured_content["result"]
            first, other = response["datasets"]
            assert first["fit_status"] == other["fit_status"] == "converged"
            assert other["postfit"]["flag"] == "pass"
            assert first["postfit"]["flag"] == "not_evaluated"
            [reason] = first["postfit"]["reasons"]
            assert ("missing model diagnostic" if failure == "exception" else "bounds") in reason
            assert "wt - imd — Fit converged. Post-fit QC = not_evaluated" in response["message"]
            assert reason in response["message"]
            native = deepcopy(batch.postfit_qc_results["wt - imd"])
            assert native["flag"] == "warn" and "could not be evaluated" in native["reasons"][0]

            result = await client.call_tool("get_qc_results", {"kind": kind, "stage": "postfit"})
            assert not result.is_error, result.content
            saved, unaffected = result.structured_content["result"]
            assert saved["postfit"] == saved["submission"]["postfit"] == first["postfit"]
            assert saved["submission"]["native_postfit"] == native
            assert unaffected["postfit"] == unaffected["submission"]["native_postfit"] == other["postfit"]
            params = kg.get_fitting_parameters(include_qc=True)
            assert next(row for row in params if row["Dataset"] == "wt - imd")["QC"]["postfit_reasons"] == [reason]

    # The submission is independent of both the analyzer's mutable verdict and a later successful read.
    batch.postfit_qc_results["wt - imd"]["reasons"].clear()
    recovered, _ = kg.get_qc_results(kind=kind, stage="postfit", detail="full")
    assert recovered["postfit"]["flag"] == "pass"
    assert recovered["submission"]["postfit"] == first["postfit"]
    assert recovered["submission"]["native_postfit"] == native


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["kinetics", "steady_state"])
async def test_classifier_error_is_local_and_preserves_saved_fits(batch, monkeypatch, kind):
    await kg.run_kinetics_fitting()
    await kg.run_steady_state_fitting()
    before = kg.get_qc_results(detail="full")
    params = kg.get_fitting_parameters()
    method = f"classify_{kind}_fits"
    classify = getattr(type(batch), method)

    def fail_first(view, **options):
        if "wt - imd" in view.fittings:
            raise ValueError("missing model diagnostic")
        return classify(view, **options)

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
async def test_missing_verdict_keeps_independent_diagnostics(batch, monkeypatch, kind):
    submit = kg.run_kinetics_fitting if kind == "kinetics" else kg.run_steady_state_fitting
    await submit()
    before, other = kg.get_qc_results(kind=kind, stage="postfit", detail="full")
    method = f"classify_{kind}_fits"
    classify = getattr(type(batch), method)

    def missing(view, **options):
        if "wt - imd" in view.fittings:
            return {}
        return classify(view, **options)

    monkeypatch.setattr(type(batch), method, missing)
    first, second = kg.get_qc_results(kind=kind, stage="postfit", detail="full")
    assert second == other
    assert first["postfit"]["flag"] == "not_evaluated"
    assert first["submission"] == before["submission"]
    assert first["postfit"]["bounds"]["flag"] == before["postfit"]["bounds"]["flag"]
    assert first["postfit"]["nrmse"] == before["postfit"]["nrmse"]
    if kind == "kinetics":
        assert first["postfit"]["dissociation"] == before["postfit"]["dissociation"]

    # A fallback diagnostic can also fail. The other evidence and the
    # verdict saved at submission must still be available.
    def unavailable(view, **options):
        raise RuntimeError("bounds table unavailable")

    monkeypatch.setattr(type(batch), "check_parameter_bounds", unavailable)
    [partial] = kg.get_qc_results(kind=kind, stage="postfit", datasets=["wt - imd"], detail="full")
    bounds = partial["postfit"].pop("bounds")
    assert bounds["flag"] == "not_evaluated" and "bounds table unavailable" in bounds["reasons"][0]
    del first["postfit"]["bounds"]
    assert partial == first


@pytest.mark.asyncio
async def test_disabled_postfit_skips_checks_and_preserves_original_verdict(prepared, monkeypatch):
    await kg.run_kinetics_fitting()
    update_qc_config("postfit", enabled=False)
    monkeypatch.setattr(type(prepared), "classify_kinetics_fits", lambda self: pytest.fail("QC is disabled"))
    [row] = kg.get_qc_results(kind="kinetics", stage="postfit", detail="full")
    assert row["postfit"] == {"flag": "disabled", "reasons": []}
    assert row["submission"]["postfit"]["flag"] == "pass"
