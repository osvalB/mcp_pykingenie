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
    submit = Mock(side_effect=AssertionError("invalid grid reached the optimizer"))
    monkeypatch.setattr(
        type(prepared.fittings["wt - imd"]), "fit_two_site_heterogeneous_ligand_assoc_and_disso", submit
    )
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
            ([10], None, "Kd1 < Kd2"),
            (None, [0.00001], "Kd1 < Kd2"),
            (None, [0.0005], "Kd2 >="),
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
    monkeypatch.setattr(
        type(prepared.fittings["wt - imd"]),
        "fit_two_site_heterogeneous_ligand_assoc_and_disso",
        lambda *a, **kw: pytest.fail("fit started"),
    )
    with pytest.raises(ToolError, match="Kd2_values"):
        await kg.run_kinetics_fitting(fitting_model=MODEL, Kd2_values=invalid)


@pytest.mark.asyncio
async def test_validate_all_datasets_before_starting_the_first_fit(prepared, monkeypatch):
    other = deepcopy(prepared.fittings["wt - imd"])
    other.lig_conc_lst = [10 * dose for dose in other.lig_conc_lst]
    prepared.add_fitting(other, "higher doses")
    await kg.run_kinetics_fitting()
    before = saved_results()
    monkeypatch.setattr(
        type(prepared.fittings["wt - imd"]),
        "fit_two_site_heterogeneous_ligand_assoc_and_disso",
        lambda *a, **kw: pytest.fail("fit started"),
    )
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
    monkeypatch.setattr(
        type(prepared.fittings["wt - imd"]), "fit_two_site_heterogeneous_ligand_assoc_and_disso", submit
    )
    async with Client(mcp) as client:
        result = await client.call_tool(
            "run_kinetics_fitting", {"fitting_model": MODEL, "Kd1_values": left, "Kd2_values": right}
        )
        assert not result.is_error, result.content
    submit.assert_called_once()
    assert submit.call_args.kwargs["Kd1_values"] == left
    assert submit.call_args.kwargs["Kd2_values"] == right


@pytest.mark.asyncio
async def test_automatic_grid_uses_each_dataset_and_rejects_whole_batch_before_submission(prepared, monkeypatch):
    other = deepcopy(prepared.fittings["wt - imd"])
    other.lig_conc_lst = [10 * dose for dose in other.lig_conc_lst]
    prepared.add_fitting(other, "higher doses")
    await kg.run_kinetics_fitting()
    await kg.calc_rss_errors()
    before = saved_results()
    submit = Mock()
    monkeypatch.setattr(
        type(prepared.fittings["wt - imd"]), "fit_two_site_heterogeneous_ligand_assoc_and_disso", submit
    )
    # 0.001 µM is feasible for the first sample, below the bound for the second.
    options = {"fitting_model": MODEL, "Kd2_values": [0.001]}
    with pytest.raises(ToolError, match="higher doses.*Kd2 >="):
        await kg.run_kinetics_fitting(**options)
    submit.assert_not_called()
    assert saved_results() == before
    await kg.run_kinetics_fitting(**options, datasets=["wt - imd"])
    submit.assert_called_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("linked", [False, True])
async def test_automatic_kd2_boundary_matches_pykingenie_initializer(prepared, monkeypatch, linked):
    # Read the native 1:1 estimate just before the two-site grid search.
    reference = deepcopy(prepared.fittings["wt - imd"])
    estimates = []

    def stop_before_search():
        estimates.append(reference.Kd)
        raise StopIteration

    monkeypatch.setattr(reference, "_grid_search_data", stop_before_search)
    with pytest.raises(StopIteration):
        reference.fit_two_site_heterogeneous_ligand_assoc_and_disso(shared_smax=linked, Kd1_values=[0.001])
    maximum = 100 * estimates[0]
    submit = Mock()
    monkeypatch.setattr(
        type(prepared.fittings["wt - imd"]), "fit_two_site_heterogeneous_ligand_assoc_and_disso", submit
    )
    options = {"fitting_model": MODEL, "linked_smax": linked}
    with pytest.raises(ToolError, match="wt - imd.*Kd1 < Kd2"):
        await kg.run_kinetics_fitting(**options, Kd1_values=[maximum])
    submit.assert_not_called()
    await kg.run_kinetics_fitting(**options, Kd1_values=[maximum * 0.999])
    submit.assert_called_once()
    assert submit.call_args.kwargs["Kd2_values"] is None


@pytest.mark.asyncio
async def test_automatic_grid_seed_failure_only_touches_copy(prepared, monkeypatch):
    await kg.run_kinetics_fitting()
    await kg.calc_leave_one_out_errors()
    fit = prepared.fittings["wt - imd"]
    before = saved_results()
    original = fit.assoc_lst[0].copy()

    def fail(probe, **kwargs):
        assert probe is not fit
        probe.assoc_lst[0][:] = 0
        probe.fit_results.clear()
        raise RuntimeError("preliminary solver stopped")

    monkeypatch.setattr(type(fit), "fit_one_site_assoc_and_disso", fail)
    monkeypatch.setattr(
        type(prepared.fittings["wt - imd"]),
        "fit_two_site_heterogeneous_ligand_assoc_and_disso",
        lambda *a, **kw: pytest.fail("fit started"),
    )
    with pytest.raises(ToolError, match="wt - imd.*preliminary solver stopped"):
        await kg.run_kinetics_fitting(fitting_model=MODEL, Kd1_values=[0.001])
    assert (fit.assoc_lst[0] == original).all()
    assert saved_results() == before


@pytest.mark.asyncio
async def test_automatic_grid_skips_blocked_datasets_unless_forced(prepared):
    update_qc_config("prefit", {"association_min_points": 100000})
    with pytest.warns(UserWarning, match="skipped"):
        result = await kg.run_kinetics_fitting(fitting_model=MODEL, Kd1_values=[10], structured=True)
    assert result["datasets"][0]["fit_status"] == "blocked"
    with pytest.raises(ToolError, match="wt - imd.*Kd1 < Kd2"):
        await kg.run_kinetics_fitting(fitting_model=MODEL, Kd1_values=[10], force=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("provided", ["Kd1_values", "Kd2_values"])
async def test_feasible_partial_grid_reaches_native_fit_and_preserves_automatic_setting(prepared, provided):
    result = await kg.run_kinetics_fitting(fitting_model=MODEL, structured=True, **{provided: [0.001]})
    [row] = result["datasets"]
    assert row["fit_status"] == "converged"
    automatic = "Kd2_values" if provided == "Kd1_values" else "Kd1_values"
    assert row["settings"][provided] == [0.001] and row["settings"][automatic] is None
    pairs = prepared.fittings["wt - imd"].heterogeneous_ligand_grid_search
    assert not pairs.empty and (pairs["Kd1_value"] < pairs["Kd2_value"]).all()
    assert (pairs[provided.removesuffix("s")] == 0.001).all()
