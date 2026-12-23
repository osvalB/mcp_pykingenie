"""Rebuild and refit individual datasets without touching their neighbors."""

import json
from pathlib import Path

import pandas as pd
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
@pytest.mark.parametrize("kind", ["kinetics", "steady_state"])
@pytest.mark.parametrize("structured", [True, False])
async def test_stale_neighbor_warns_without_hiding_selective_refit(samples, kind, structured):
    analysis = kg.PY_KINETICS
    await kg.run_kinetics_fitting()
    await kg.calc_rss_errors(datasets=["second"])
    assert kg.get_rss_results(datasets=["second"])
    previous = analysis.get_fitting_results()
    first = analysis.fittings["first"]
    verdict = analysis.postfit_qc_results["first"]
    original = first.assoc_lst[0][0]
    first.assoc_lst[0][0] += 1

    options = {"datasets": ["second"], "structured": structured}
    if kind == "kinetics":
        options["fitting_region"] = "association"
    async with Client(mcp) as client:
        with pytest.warns(UserWarning, match="combined kinetic table.*first") as caught:
            result = await client.call_tool(f"run_{kind}_fitting", options)
            assert not result.is_error, result.content

    [warning] = [str(w.message) for w in caught if "combined kinetic table" in str(w.message)]
    assert "Previous combined kinetic table retained" in warning
    pd.testing.assert_frame_equal(analysis.fit_params_kinetics_all, previous)
    assert analysis.fittings["first"] is first and analysis.postfit_qc_results["first"] is verdict
    [current] = kg.get_qc_results(kind=kind, datasets=["second"], detail="full")
    assert current["fit_status"] == "converged"
    qc = current["submission"]["postfit"]
    assert qc == analysis.postfit_qc_results["second"]
    assert warning not in str(current)
    if kind == "kinetics":
        assert current["submission"]["settings"]["fitting_region"] == "association"
        assert not kg.get_rss_results(datasets=["second"])
    else:
        assert kg.get_rss_results(datasets=["second"], kind="steady_state")
        assert kg.get_rss_results(datasets=["second"], kind="kinetics")
    if structured:
        response = result.structured_content["result"]
        assert response["warnings"] == [warning]
        [row] = response["datasets"]
        assert row["Dataset"] == "second" and row["fit_status"] == "converged"
        assert row["postfit"] == qc
        message = response["message"]
    else:
        message = result.content[0].text
    assert message.count(warning) == 1
    assert f"second — Fit converged. Post-fit QC = {qc['flag']}" in message

    first.assoc_lst[0][0] = original
    recovered = await kg.run_steady_state_fitting(datasets=["second"], structured=True)
    assert "warnings" not in recovered and warning not in recovered["message"]
    assert set(analysis.fit_params_kinetics_all["Name"]) == {"first"}


@pytest.mark.asyncio
async def test_selective_refit_does_not_create_a_combined_table(samples):
    analysis = kg.PY_KINETICS
    await kg.run_kinetics_fitting()
    analysis.fittings["first"].assoc_lst[0][0] += 1
    result = await kg.run_kinetics_fitting(datasets=["second"], structured=True)
    assert result["datasets"][0]["fit_status"] == "converged"
    assert "warnings" not in result and not hasattr(analysis, "fit_params_kinetics_all")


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
async def test_mcp_validation_uses_original_sample_row_across_filters(prepared):
    rows = kg.obtain_sample_info_table()
    assert rows[24]["SampleID"] == "mut - imd"
    await kg.run_kinetics_fitting()
    before = saved("wt - imd")
    rows[24]["[Analyte] (μM)"] = -1
    async with Client(mcp) as client:
        for names in (None, ["mut - imd"], ["mut - imd", "wt - imd"]):
            for table in (rows, json.dumps(rows)):
                result = await client.call_tool("initiate_fitting_datasets", {"sample_info": table, "datasets": names})
                assert result.is_error
                message = result.content[0].text
                assert "Sample row 25 (mut - imd)" in message and "nonnegative" in message
                assert saved("wt - imd") == before


@pytest.mark.parametrize("field,value", [("Select", "yes"), ("Sensor", "missing"), ("Replicate", -1)])
def test_interleaved_sample_errors_use_input_position(samples, field, value):
    first = [dict(row, Select="invalid") for row in samples if row["SampleID"] == "first"]
    second = [row for row in samples if row["SampleID"] == "second"]
    rows = [row for pair in zip(first, second, strict=True) for row in pair]
    rows[3][field] = value
    with pytest.raises(ToolError, match=r"Sample row 4 \(second\)"):
        kg.initiate_fitting_datasets(rows, datasets=["second", "second"])


def test_unrelated_optional_columns_do_not_affect_validation(samples):
    for row in samples:
        if row["SampleID"] == "second":
            del row["Replicate"]
    original = kg.PY_KINETICS.fittings["second"]
    kg.initiate_fitting_datasets(samples, datasets=["second"])
    assert kg.PY_KINETICS.fittings["second"].lig_conc_lst == original.lig_conc_lst


def test_missing_sample_id_still_reports_the_original_row(samples):
    del samples[1]["SampleID"]
    with pytest.raises(ToolError, match="Sample row 2: SampleID must not be empty"):
        kg.initiate_fitting_datasets(samples)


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
