"""Invalid heterogeneous-ligand grids must never start a new fitting batch."""

from copy import deepcopy
from unittest.mock import Mock

import pytest
from mcp import Client
from mcp.server.mcpserver.exceptions import ToolError

from mcp_pykingenie.mcp import mcp
from mcp_pykingenie.tools import _pykingenie as kg
from mcp_pykingenie.tools import update_qc_config

MODEL = "two_to_one_heterogeneous_ligand"


def saved_results():
    return (
        kg.get_fitting_parameters(),
        kg.get_qc_results(detail="full"),
        kg.get_leave_one_out_results(detail="full"),
        kg.get_rss_results(kind="all"),
    )


@pytest.mark.asyncio
async def test_invalid_mcp_grids_preserve_both_fits_and_uncertainty(prepared, monkeypatch):
    await kg.run_kinetics_fitting()
    await kg.calc_leave_one_out_errors()
    await kg.calc_rss_errors()
    await kg.run_steady_state_fitting()
    before = saved_results()
    assert before[2] and len(before[3]) == 2
    submit = Mock(side_effect=AssertionError("invalid grid reached the analyzer"))
    monkeypatch.setattr(prepared, "submit_kinetics_fitting", submit)
    async with Client(mcp) as client:
        for left, right, expected in [
            ([], None, "Kd1_values"),
            (None, [], "Kd2_values"),
            ([0, 1], [2], "Kd1_values"),
            ([1], [-2, 3], "Kd2_values"),
            ([True], [2], "Kd1_values"),
            ([1], ["NaN"], "Kd2_values"),
            (["0.1"], None, "Kd1_values"),
            ([2, 1], [1], "Kd1 < Kd2"),
            ([3], [1, 2], "Kd1 < Kd2"),
            ([0.0001], [0.0009], "wt - imd"),
        ]:
            result = await client.call_tool(
                "run_kinetics_fitting",
                {"fitting_model": MODEL, "Kd1_values": left, "Kd2_values": right, "force": True, "structured": True},
            )
            submit.assert_not_called()
            assert result.is_error and expected in result.content[0].text
    assert saved_results() == before


@pytest.mark.asyncio
@pytest.mark.parametrize("invalid", [[float("nan")], [float("inf")], [False], [None], "1"])
async def test_direct_calls_also_validate_grid_values(prepared, monkeypatch, invalid):
    monkeypatch.setattr(prepared, "submit_kinetics_fitting", lambda **kw: pytest.fail("submission started"))
    with pytest.raises(ToolError, match="Kd2_values"):
        await kg.run_kinetics_fitting(fitting_model=MODEL, Kd2_values=invalid)


@pytest.mark.asyncio
async def test_validate_all_datasets_before_starting_the_first_fit(prepared, monkeypatch):
    other = deepcopy(prepared.fittings["wt - imd"])
    other.lig_conc_lst = [10 * dose for dose in other.lig_conc_lst]
    prepared.add_fitting(other, "higher doses")
    await kg.run_kinetics_fitting()
    before = saved_results()
    monkeypatch.setattr(prepared, "submit_kinetics_fitting", lambda **kw: pytest.fail("submission started"))
    with pytest.raises(ToolError, match="higher doses"):
        await kg.run_kinetics_fitting(fitting_model=MODEL, Kd1_values=[0.0002], Kd2_values=[0.001])
    assert saved_results() == before


@pytest.mark.asyncio
async def test_dose_bound_only_applies_to_datasets_that_will_be_fitted(prepared):
    update_qc_config("prefit", {"association_min_points": 100000})
    options = {"fitting_model": MODEL, "Kd1_values": [0.0001], "Kd2_values": [0.0009]}
    with pytest.warns(UserWarning, match="skipped"):
        [row] = (await kg.run_kinetics_fitting(**options, structured=True))["datasets"]
    assert row["fit_status"] == "blocked"
    with pytest.raises(ToolError, match="wt - imd"):
        await kg.run_kinetics_fitting(**options, force=True)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "left, right",
    [([1, 0.0001], [0.0001, 0.001]), ([0.00001], [0.0001]), ([0.001], None), (None, [1]), (None, None)],
)
async def test_mcp_accepts_any_feasible_pair_or_automatic_grid(prepared, monkeypatch, left, right):
    submit = Mock()
    monkeypatch.setattr(prepared, "submit_kinetics_fitting", submit)
    async with Client(mcp) as client:
        result = await client.call_tool(
            "run_kinetics_fitting", {"fitting_model": MODEL, "Kd1_values": left, "Kd2_values": right}
        )
        assert not result.is_error, result.content
    submit.assert_called_once()
    assert submit.call_args.kwargs["Kd1_values"] == left
    assert submit.call_args.kwargs["Kd2_values"] == right
