"""Check the surface QC tables and the dose-order evidence shown through MCP."""

import json
from copy import deepcopy

import pytest
from mcp import Client
from mcp.server.mcpserver.exceptions import ToolError

from mcp_pykingenie.mcp import mcp
from mcp_pykingenie.tools import _pykingenie as kg
from mcp_pykingenie.tools import get_qc_config, get_surface_qc_flags, update_qc_config
from mcp_pykingenie.tools._results import json_value

SAMPLE = "wt - imd"


def test_empty_flags_and_invalid_requests():
    assert get_surface_qc_flags() == {"summary": []}
    assert get_surface_qc_flags(return_details=True) == {"summary": [], "details": []}
    with pytest.raises(ToolError, match="Unknown datasets"):
        get_surface_qc_flags(datasets=["missing"])
    with pytest.raises(ToolError, match="kinetics or steady_state"):
        get_surface_qc_flags(kind="all")


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["kinetics", "steady_state"])
async def test_mcp_flags_match_native_tables_and_leave_submissions_intact(prepared, kind):
    prepared.add_fitting(deepcopy(prepared.fittings[SAMPLE]), "unfitted")
    await kg.run_kinetics_fitting(datasets=[SAMPLE])
    await kg.calc_leave_one_out_errors(datasets=[SAMPLE])
    await kg.run_steady_state_fitting(datasets=[SAMPLE])
    original = kg.get_qc_results(detail="full")
    selection = ["unfitted", SAMPLE, "unfitted"]
    summary, details = prepared.get_surface_qc_flags(kind, datasets=selection, return_details=True)

    async with Client(mcp) as client:
        args = {"kind": kind, "datasets": selection}
        result = await client.call_tool("get_surface_qc_flags", args)
        assert not result.is_error, result.content
        assert result.structured_content == {"summary": json_value(summary)}
        first, second = result.structured_content["summary"]
        assert [first["SampleID"], second["SampleID"]] == ["unfitted", SAMPLE]
        assert first["fit_status"] == "not_submitted" and first["postfit_qc"] is None
        assert first["overall_qc"] == "pass"
        assert second["fit_status"] == "converged"
        assert second["posterror_qc"] == "pass"
        check = "loo_coverage" if kind == "kinetics" else "rss_precision"
        assert second[f"posterror_{check}"] == "pass"
        result = await client.call_tool("get_surface_qc_flags", {**args, "return_details": True})
        assert not result.is_error, result.content
        flags = result.structured_content
        assert flags == json_value({"summary": summary, "details": details})
        levels = {row["level"] for row in flags["details"]}
        assert {"smax_group", "curve", "parameter"} <= levels
        if kind == "kinetics":
            assert {"phase", "omission"} <= levels
        json.dumps(flags, allow_nan=False)
    assert get_surface_qc_flags(datasets=[]) == {"summary": []}
    assert kg.get_qc_results(detail="full") == original


def test_dose_order_settings_validate_together():
    defaults = get_qc_config("prefit")["prefit"]
    assert defaults["settings"]["dose_order_loss_fraction"] == 0.7
    assert defaults["settings"]["dose_order_fail_threshold"] == 0.3
    for field in ("dose_order_loss_fraction", "dose_order_fail_threshold"):
        assert defaults["fields"][field]["unit"] == "fraction"
    with pytest.raises(ToolError, match="greater than dose_order_response_tolerance"):
        update_qc_config("prefit", {"dose_order_loss_fraction": 0.8, "dose_order_fail_threshold": 0.12})
    assert get_qc_config("prefit")["prefit"] == defaults


@pytest.mark.asyncio
async def test_per_group_warning_survives_reclassification_and_failure_blocks_kinetics(prepared):
    # Put alternate sensors in separate groups. In group 1 the high dose
    # ends association higher, then drops 20% below the comparison dose.
    exp = prepared.experiments["Example Experiment"]
    rows = kg.obtain_sample_info_table()[:8]
    for index, row in enumerate(rows):
        row["Smax_ID"] = index % 2
    for sensor, response in (("B1 - H1", 0.16), ("D1 - H1", 0.20)):
        for step in exp.df_steps.index[exp.df_steps.Type == "DISASSOC"]:
            exp.ys[exp.sensor_names.index(sensor)][step][:] = response

    [preview] = kg.initiate_fitting_datasets(rows, structured=True)["datasets"]
    assert preview["prefit"]["dose_order_inversion"] == {"flag": "warn", "smax_id": 1}
    assert preview["prefit"]["kinetics"] == "possible"
    flags = get_surface_qc_flags(return_details=True)
    [summary] = flags["summary"]
    assert summary["prefit_dose_order_inversion"] == "warn"
    assert summary["overall_qc"] == "pass"
    groups = [row for row in flags["details"] if row["check"] == "dose_order_inversion"]
    assert [(row["item"], row["flag"]) for row in groups] == [(0, "pass"), (1, "warn")]

    result = await kg.run_kinetics_fitting(structured=True)
    assert result["message"].count("Dose-order QC for Smax group 1 = warn") == 1
    [fit] = result["datasets"]
    assert fit["fit_status"] == "converged"
    original = fit["prefit"]["dose_order_inversion"]
    assert original == json_value(prepared.check_dose_order_inversion()[SAMPLE])
    assert [group["flag"] for group in original["groups"]] == ["pass", "warn"]

    update_qc_config("prefit", {"dose_order_fail_threshold": 0.18, "dose_order_loss_fraction": 0.8})
    [report] = kg.get_qc_results(kind="kinetics", detail="full")
    assert report["submission"]["prefit"]["dose_order_inversion"] == original
    assert report["prefit"]["dose_order_inversion"]["flag"] == "fail"
    assert report["prefit"]["kinetics"] == "blocked"
    assert report["prefit"]["steady_state"] == "possible"
    [current] = get_surface_qc_flags()["summary"]
    assert current["fit_status"] == "converged" and current["overall_qc"] == "fail"
    with pytest.warns(UserWarning, match="Smax group 1"):
        [blocked] = (await kg.run_kinetics_fitting(structured=True))["datasets"]
    assert blocked["fit_status"] == "blocked"
    assert blocked["prefit"]["dose_order_inversion"] == report["prefit"]["dose_order_inversion"]
    assert "postfit_qc" not in get_surface_qc_flags()["summary"][0]
