"""Report disjoint RSS support without changing the native QC assessment."""

import json

import numpy as np
import pandas as pd
import pytest
from mcp import Client
from pykingenie import KineticsFitter

from mcp_pykingenie.mcp import mcp
from mcp_pykingenie.tools import _pykingenie as kg
from mcp_pykingenie.tools import update_qc_config


@pytest.fixture
def competing_minima():
    # PyKinGenie's two-site regression case, with the sixth trace omitted.
    doses = np.array([0.01, 0.03, 0.1, 0.3, 1, 3, 10, 30])
    theta = doses / (doses + 10)
    responses = 76 * theta * (1 - theta) + 100 * theta**2 + np.random.default_rng(482).normal(0, 0.01, len(doses))
    times = np.arange(51.0)
    traces = [np.full_like(times, value) for value in np.delete(responses, 5)]
    fit = KineticsFitter([times] * len(traces), traces, np.delete(doses, 5).tolist())
    kg.PY_KINETICS.add_fitting(fit, "sample")
    return fit


def check_verdict(qc):
    native = kg.PY_KINETICS.classify_posterror_qc()["sample"]
    assert qc["flag"] == native["flag"]
    assert qc["reasons"] == native["reasons"]
    assert qc["checks"]["rss_precision"] == native["checks"]["rss_precision"]["flag"]


@pytest.mark.asyncio
@pytest.mark.parametrize("strict", [False, True])
async def test_mcp_reports_each_region_even_when_width_controls_the_verdict(competing_minima, strict):
    if strict:
        update_qc_config("posterror", {"rss_width_warn": 1.1, "rss_width_fail": 1.5})
    async with Client(mcp) as client:
        result = await client.call_tool(
            "run_steady_state_fitting", {"steady_state_model": "two_to_one", "structured": True}
        )
        assert not result.is_error
        batch = result.structured_content
        batch = batch.get("result", batch)
        [fit] = batch["datasets"]
        result = await client.call_tool("get_rss_results", {"kind": "steady_state"})
        assert not result.is_error
        [profile] = result.structured_content["result"]

    qc = fit["posterror"]
    check_verdict(qc)
    assert qc["flag"] == ("fail" if strict else "warn")
    [interval] = profile["intervals"]
    assert interval["Lower status"] == interval["Upper status"] == "resolved"
    regions = interval["95% CI regions"]
    np.testing.assert_allclose(regions, [[9.923181, 10.185051], [17.496034, 18.286621]], rtol=1e-5)
    assert regions[0][0] == interval["95% CI lower"] and regions[1][1] == interval["95% CI upper"]
    [note] = qc["rss_region_notes"]
    assert note in batch["message"] and "Kd [µM]" in note and "gap" in note
    for lower, upper in regions:
        assert f"[{lower:.8g}, {upper:.8g}]" in note
    assert profile["rss_region_notes"] == [note]
    [snapshot] = profile["snapshots"]
    check_verdict(snapshot["posterror"])
    [current] = kg.get_qc_results(kind="steady_state", stage="posterror", detail="full")
    assert current["posterror"]["rss_region_notes"] == [note]
    assert current["posterror"]["endpoints"] == profile["intervals"]
    json.dumps(current, allow_nan=False)


@pytest.mark.asyncio
async def test_region_error_survives_a_stricter_verdict_without_claiming_continuous_support(
    competing_minima, monkeypatch
):
    error = "A response amplitude reached a bound at an inner crossing."
    calculate = competing_minima.fit_steady_state_two_site

    def unresolved(**kwargs):
        calculate(**kwargs)
        table = competing_minima.df_fit_ci95_details
        table["95% CI regions"] = [()]
        table["Region error"] = error

    monkeypatch.setattr(competing_minima, "fit_steady_state_two_site", unresolved)
    await kg.run_steady_state_fitting("two_to_one")
    [original] = kg.get_rss_results("steady_state")
    update_qc_config("posterror", {"rss_width_warn": 1.1, "rss_width_fail": 1.5})
    [current] = kg.get_qc_results(kind="steady_state", stage="posterror")
    qc = current["posterror"]
    check_verdict(qc)
    assert qc["flag"] == "fail" and error not in " ".join(qc["reasons"])
    [note] = qc["rss_region_notes"]
    assert error in note and "unresolved" in note
    [profile] = kg.get_rss_results("steady_state")
    assert profile["rss_region_notes"] == [note]
    assert profile["intervals"][0]["Region error"] == error
    assert profile["snapshots"] == original["snapshots"]


@pytest.mark.asyncio
async def test_connected_profile_needs_no_region_note(prepared):
    # The seven-dose control has a resolved, connected profile.
    [row] = (await kg.run_steady_state_fitting("two_to_one", force=True, structured=True))["datasets"]
    assert row["fitted_curves"] == 7
    [profile] = kg.get_rss_results("steady_state")
    assert len(profile["intervals"][0]["95% CI regions"]) == 1
    assert "rss_region_notes" not in profile and "rss_region_notes" not in row["posterror"]


@pytest.mark.asyncio
async def test_narrow_gap_remains_visible_with_qc_disabled(competing_minima, monkeypatch):
    calculate = competing_minima.fit_steady_state_two_site

    def narrow_gap(**kwargs):
        calculate(**kwargs)
        table = competing_minima.df_fit_ci95_details
        table["95% CI regions"] = [((9.923, 10.00000001), (10.00000002, 18.287))]

    monkeypatch.setattr(competing_minima, "fit_steady_state_two_site", narrow_gap)
    await kg.run_steady_state_fitting("two_to_one")
    update_qc_config("posterror", enabled=False)
    [current] = kg.get_qc_results(kind="steady_state", stage="posterror")
    qc = current["posterror"]
    assert qc["flag"] == "disabled" and qc["reasons"] == []
    [note] = qc["rss_region_notes"]
    assert "10.00000001] or [10.00000002" in note


def test_malformed_bounds_do_not_suggest_supported_ranges():
    from mcp_pykingenie.tools._uncertainty import region_notes

    table = pd.DataFrame([{"Parameter": "Kd", "95% CI regions": [(1, 2), (4, 3)]}])
    [note] = region_notes(table)["rss_region_notes"]
    assert "Kd" in note and "unresolved" in note
    assert "[" not in note
