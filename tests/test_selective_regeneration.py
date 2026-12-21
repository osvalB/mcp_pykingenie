"""Rebuild and refit individual datasets without touching their neighbors."""

import json
from pathlib import Path

import pytest
from mcp import Client
from mcp.server.mcpserver.exceptions import ToolError

from mcp_pykingenie.mcp import mcp
from mcp_pykingenie.tools import _pykingenie as kg


@pytest.fixture
def samples():
    folder = str(Path(kg.EXAMPLE_DATA_DIR) / "test_bli_folder")
    for name in ("first", "second"):
        kg.import_octet_experiment_base(folder=folder, exp_name=name)
        kg.align_association(name)
        kg.align_dissociation(name)
        kg.subtract_reference(name, reference_sensor="H1")
    rows = [
        dict(row, SampleID=row["Experiment"]) for row in kg.obtain_sample_info_table() if row["SampleID"] == "wt - imd"
    ]
    kg.initiate_fitting_datasets(rows, trim_time=1)
    return rows


def saved(name):
    return (
        kg.get_qc_results(datasets=[name], detail="full"),
        kg.get_leave_one_out_results(datasets=[name], detail="full"),
        kg.get_rss_results(kind="all", datasets=[name]),
        [row for row in kg.get_fitting_parameters() if row["Dataset"] == name],
    )


@pytest.mark.asyncio
async def test_mcp_rebuild_and_refit_after_sensor_edit_preserves_other_results(samples):
    analysis = kg.PY_KINETICS
    await kg.run_steady_state_fitting()
    await kg.run_kinetics_fitting()
    await kg.calc_leave_one_out_errors()
    await kg.calc_rss_errors()
    analysis.get_fitting_results()
    retained = analysis.fittings["second"]
    verdict = analysis.postfit_qc_results["second"]
    before = saved("second")
    assert before[1] and len(before[2]) == 2

    async with Client(mcp) as client:

        async def call(tool, **kwargs):
            response = await client.call_tool(tool, kwargs)
            assert not response.is_error, response.content
            data = response.structured_content
            return data.get("result", data) if data else response.content[0].text

        message = await call("align_association", experiment_id="first", sensor_names=["A1 - H1"])
        assert "Fitting datasets were cleared (first)" in message
        assert analysis.fittings_names == ["second"]
        result = await call(
            "initiate_fitting_datasets", sample_info=samples, datasets=["first"], trim_time=2, structured=True
        )
        assert result["retained_datasets"] == ["second"]
        [preview] = result["datasets"]
        assert preview["Dataset"] == "first" and preview["prefit"]["kinetics"] == "possible"
        assert analysis.fittings["first"].trim_time == 2 and retained.trim_time == 1
        assert set(analysis.fit_params_kinetics_all["Name"]) == {"second"}
        assert saved("second") == before
        for tool in ("run_steady_state_fitting", "run_kinetics_fitting"):
            result = await call(tool, datasets=["first"], structured=True)
            [row] = result["datasets"]
            assert row["Dataset"] == "first" and row["fit_status"] == "converged"
            assert analysis.fittings["second"] is retained
            assert analysis.postfit_qc_results["second"] is verdict
            assert saved("second") == before
    assert set(analysis.fit_params_kinetics_all["Name"]) == {"first", "second"}
    assert kg.get_leave_one_out_results(datasets=["first"]) == []
    kg.delete_sensors("first", ["A1 - H1"])
    assert analysis.fittings_names == ["second"]


@pytest.mark.asyncio
async def test_selective_replacement_uses_only_requested_metadata(samples):
    await kg.run_kinetics_fitting()
    analysis = kg.PY_KINETICS
    first = analysis.fittings["first"]
    before = saved("second")
    for row in samples:
        if row["SampleID"] == "second":
            row["Sensor"] = "unrelated stale metadata"
        elif row["Sensor"] == "A1 - H1":
            row["Select"] = False
    message = kg.initiate_fitting_datasets(json.dumps(samples), datasets=["first", "first"])
    assert "first" in message and "second" in message
    assert analysis.fittings["first"] is not first
    assert "first" not in analysis.postfit_qc_results
    assert {row["Dataset"] for row in kg.get_fitting_parameters()} == {"second"}
    kg.delete_sensors("first", ["A1 - H1"])
    assert set(analysis.fittings_names) == {"first", "second"}
    assert saved("second") == before


@pytest.mark.asyncio
async def test_reject_empty_unknown_and_unselected_names_before_changing_any_fit(samples):
    await kg.run_kinetics_fitting()
    before = kg.get_qc_results(detail="full")
    for names in ([], ["first", "absent"]):
        with pytest.raises(ToolError):
            kg.initiate_fitting_datasets(samples, datasets=names)
        for tool in (kg.run_kinetics_fitting, kg.run_steady_state_fitting):
            with pytest.raises(ToolError):
                await tool(datasets=names)
    for row in samples:
        if row["SampleID"] == "second":
            row["Select"] = False
    with pytest.raises(ToolError, match="second"):
        kg.initiate_fitting_datasets(samples, datasets=["first", "second"])
    assert kg.get_qc_results(detail="full") == before


@pytest.mark.asyncio
async def test_selective_generation_from_current_table_and_legacy_full_replacement(prepared):
    await kg.run_kinetics_fitting()
    before = saved("wt - imd")
    result = kg.initiate_fitting_datasets(datasets=["mut - imd"], structured=True)
    assert result["retained_datasets"] == ["wt - imd"]
    assert saved("wt - imd") == before
    rows = [r for r in kg.obtain_sample_info_table() if r["SampleID"] == "mut - imd"]
    kg.initiate_fitting_datasets(rows)
    assert prepared.fittings_names == ["mut - imd"]
    assert not kg.get_fitting_parameters()


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["blocked", "failed"])
async def test_unsuccessful_selective_fit_clears_only_its_own_results(samples, monkeypatch, outcome):
    analysis = kg.PY_KINETICS
    await kg.run_kinetics_fitting()
    analysis.get_fitting_results()
    if outcome == "blocked":
        analysis.set_prefit_qc(association_min_points=100000)
    else:

        def fail(**options):
            raise RuntimeError("solver stopped")

        monkeypatch.setattr(analysis.fittings["first"], "fit_one_site_assoc_and_disso", fail)
    before = saved("second")
    with pytest.warns(UserWarning):
        result = await kg.run_kinetics_fitting(datasets=["first"], structured=True)
    [row] = result["datasets"]
    assert row["fit_status"] == outcome
    assert set(analysis.postfit_qc_results) == {"second"}
    assert set(analysis.fit_params_kinetics_all["Name"]) == {"second"}
    assert saved("second") == before
