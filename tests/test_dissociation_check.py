"""Tests for check_dissociation_fraction."""

import json
from types import SimpleNamespace

import numpy as np
import pytest
from mcp import Client
from mcp.server.mcpserver.exceptions import ToolError

import mcp_pykingenie.tools._pykingenie as pykingenie_tools
from mcp_pykingenie.mcp import mcp
from mcp_pykingenie.tools._dissociation import check_dissociation_fraction


def value(result):
    """Return the Python value of an MCP tool result."""
    structured = result.structured_content
    if isinstance(structured, dict) and set(structured) == {"result"}:
        return structured["result"]
    return structured if structured is not None else json.loads(result.content[0].text)


def decay(fraction_lost, n=50, start=1.0):
    """A dissociation trace that loses ``fraction_lost`` of its start signal."""
    return np.linspace(start, start * (1 - fraction_lost), n)


def use_fittings(monkeypatch, **fittings):
    analyzer = SimpleNamespace(fittings=fittings, fittings_names=list(fittings))
    monkeypatch.setattr(pykingenie_tools, "PY_KINETICS", analyzer)


def test_check_dissociation_fraction_rejects_invalid_input():
    with pytest.raises(ToolError, match="initiate_fitting_datasets"):
        check_dissociation_fraction()
    for invalid in (0, 1, -0.1, float("nan")):
        with pytest.raises(ToolError, match="threshold"):
            check_dissociation_fraction(threshold=invalid)


def test_check_dissociation_fraction_flags_each_dataset(monkeypatch):
    """One curve above the threshold is enough to pass; no curve above it warns."""
    noisy_end = decay(0.02)
    noisy_end[-1] = 0.5  # a single outlier must not count as dissociation
    use_fittings(
        monkeypatch,
        measurable=SimpleNamespace(disso_lst=[decay(0.01), decay(0.10)], lig_conc_lst=np.array([0.1, 1.0])),
        slow=SimpleNamespace(disso_lst=[decay(0.01), decay(0.03), noisy_end], lig_conc_lst=np.array([0.1, 0.3, 1.0])),
        no_signal=SimpleNamespace(disso_lst=[decay(0.5, start=-1.0), [1.0], [np.nan] * 10], lig_conc_lst=None),
        no_traces=SimpleNamespace(disso_lst=None),
    )

    results = {r["Dataset"]: r for r in check_dissociation_fraction()}
    assert {name: r["Flag"] for name, r in results.items()} == {
        "measurable": "pass", "slow": "warn", "no_signal": "not_evaluated", "no_traces": "not_evaluated",
    }

    curve = results["measurable"]["Curves"][1]
    assert curve["Curve"] == 2 and curve["Concentration [µM]"] == 1.0 and curve["Above threshold"]
    assert curve["Dissociated fraction"] == pytest.approx(0.10, abs=0.01)
    assert results["slow"]["Curves"][2]["Dissociated fraction"] == pytest.approx(0.02, abs=0.01)
    assert all(c["Dissociated fraction"] is None for c in results["no_signal"]["Curves"])
    assert results["no_traces"]["Curves"] == []

    # A lower threshold makes the 3% curve count.
    assert check_dissociation_fraction(threshold=0.025)[1]["Flag"] == "pass"
    json.dumps(list(results.values()), allow_nan=False)


@pytest.mark.asyncio
async def test_check_dissociation_fraction_on_processed_octet_example():
    """After alignment and H1 subtraction every example dataset dissociates measurably."""
    async with Client(mcp) as client:
        await client.call_tool("load_octet_example", {})
        await client.call_tool("align_association", {"experiment_id": "Example Experiment"})
        await client.call_tool("subtract_reference", {"reference_sensor": "H1"})
        await client.call_tool("initiate_fitting_datasets", {})

        result = await client.call_tool("check_dissociation_fraction", {})
        assert not result.is_error, result.content
        records = value(result)
        assert [r["Dataset"] for r in records] == pykingenie_tools.PY_KINETICS.fittings_names
        assert all(r["Flag"] == "pass" for r in records)

        # No curve loses 99% of its signal, so every dataset warns.
        result = await client.call_tool("check_dissociation_fraction", {"threshold": 0.99})
        assert all(r["Flag"] == "warn" for r in value(result))
