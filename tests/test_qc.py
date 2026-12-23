import json
from copy import deepcopy

import numpy as np
import pytest
from mcp import Client
from mcp.server.mcpserver.exceptions import ToolError

from mcp_pykingenie.mcp import mcp
from mcp_pykingenie.tools import _pykingenie as kg
from mcp_pykingenie.tools import (
    check_inter_step_correction,
    check_kinetics_fit_rmse,
    get_qc_config,
    reset_qc_config,
    update_qc_config,
)
from mcp_pykingenie.tools._results import json_value


def test_defaults_partial_changes_windows_nulls_and_reset():
    defaults = get_qc_config()
    assert set(defaults) == {"prefit", "postfit", "posterror"}
    for data in defaults.values():
        assert data["enabled"]
        assert data["settings"] == data["defaults"]
        assert data["fields"].keys() == data["settings"].keys()
        assert all(field["unit"] and field["description"] for field in data["fields"].values())
    assert defaults["posterror"]["rss_width_limits"]["other"] == {"warn": 2.5, "fail": 12.5}
    update_qc_config("postfit", {"rmse_warn_threshold_percent": 6})
    result = update_qc_config("postfit", {"rmse_fail_threshold_percent": None})
    assert result["changes"] == {"rmse_fail_threshold_percent": None}
    assert result["settings"]["rmse_warn_threshold_percent"] == 6
    window = {"below_baseline_window": [0.5, 0.8]}
    assert update_qc_config("prefit", window)["changes"] == window
    assert reset_qc_config("prefit")["prefit"] == defaults["prefit"]
    assert get_qc_config()["postfit"] != defaults["postfit"]
    assert reset_qc_config() == defaults
    json.dumps(defaults, allow_nan=False)


@pytest.mark.parametrize("stage", ["prefit", "postfit", "posterror"])
def test_independent_switches(stage):
    defaults = get_qc_config()
    disabled = update_qc_config(stage, enabled=False)
    assert not disabled["enabled"] and disabled["settings"] is None
    assert [name for name, cfg in get_qc_config().items() if not cfg["enabled"]] == [stage]
    update_qc_config(stage, enabled=True)
    assert defaults == get_qc_config()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("stage", "settings"),
    [
        ("prefit", {"association_min_points": 100000}),
        ("postfit", {"rmse_fail_threshold_percent": None}),
        ("posterror", {"loo_cv_warn": 2}),
    ],
)
async def test_disabled_stage_requires_explicit_enable_for_settings(stage, settings):
    update_qc_config(stage, enabled=False)
    disabled = get_qc_config()
    with pytest.raises(ToolError, match="enabled=True"):
        update_qc_config(stage, settings)
    async with Client(mcp) as client:
        payload = {"stage": stage, "settings": settings}
        for options in ({}, {"enabled": None}, {"enabled": False}, {"enabled": 1}, {"enabled": "true"}):
            result = await client.call_tool("update_qc_config", {**payload, **options})
            assert result.is_error, options
            assert "enabled" in result.content[0].text
            assert get_qc_config() == disabled

        result = await client.call_tool("update_qc_config", {**payload, "enabled": True})
        assert not result.is_error, result.content
        assert result.structured_content["changes"]["enabled"] is True
    current = get_qc_config()[stage]
    assert current["enabled"] is True
    assert current["settings"] == {**disabled[stage]["defaults"], **settings}


def test_invalid_reactivation_keeps_stage_disabled():
    update_qc_config("postfit", enabled=False)
    before = get_qc_config()
    with pytest.raises(ToolError):
        update_qc_config("postfit", {"rmse_warn_threshold_percent": 15}, enabled=True)
    assert get_qc_config() == before


@pytest.mark.parametrize(
    ("stage", "settings"),
    [
        ("prefit", {"rising_dissociation_late_window": [0.1, 0.5]}),
        ("prefit", {"unknown": 1}),
        ("postfit", {"rmse_warn_threshold_percent": 15}),
        ("postfit", {"rmse_min_response": float("inf")}),
        ("posterror", {"rss_width_warn": 13}),
        ("posterror", {"loo_cv_warn": 42, "loo_cv_fail": 40}),
    ],
)
def test_invalid_updates_are_atomic(stage, settings):
    before = get_qc_config()
    with pytest.raises(ToolError):
        update_qc_config(stage, settings)
    assert before == get_qc_config()


@pytest.mark.asyncio
@pytest.mark.parametrize("tool", ["run_kinetics_fitting", "run_steady_state_fitting"])
@pytest.mark.parametrize("structured", [False, True])
async def test_empty_fitting_batch_returns_actionable_error(tool, structured):
    async with Client(mcp) as client:
        result = await client.call_tool(tool, {"structured": structured})
        assert result.is_error
        assert "initiate_fitting_datasets" in result.content[0].text


@pytest.mark.asyncio
@pytest.mark.parametrize("tool", ["run_kinetics_fitting", "run_steady_state_fitting"])
@pytest.mark.parametrize("flag", ["pass", "warn", "fail", "disabled"])
async def test_default_fit_text_reports_actual_postfit_qc_and_reasons(prepared, tool, flag):
    if flag == "disabled":
        update_qc_config("postfit", enabled=False)
    elif flag != "pass":
        update_qc_config(
            "postfit",
            {"rmse_warn_threshold_percent": 0.0001, "rmse_fail_threshold_percent": 0.0002 if flag == "fail" else None},
        )
    async with Client(mcp) as client:
        result = await client.call_tool(tool, {})
        assert not result.is_error
        text = result.content[0].text
    assert f"wt - imd — Fit converged. Post-fit QC = {flag}" in text
    kind = "kinetics" if tool == "run_kinetics_fitting" else "steady_state"
    [row] = kg.get_qc_results(kind=kind, stage="postfit")
    assert row["submission"]["native_postfit"] == prepared.postfit_qc_results.get("wt - imd")
    if flag != "disabled":
        verdict = prepared.postfit_qc_results["wt - imd"]
        assert verdict["flag"] == flag
        assert row["submission"]["postfit"] == verdict
        for reason in verdict["reasons"]:
            assert reason in text
    assert kg.get_fitting_parameters()


@pytest.mark.asyncio
@pytest.mark.parametrize("tool", ["run_kinetics_fitting", "run_steady_state_fitting"])
async def test_only_boolean_force_can_bypass_prefit_checks(prepared, tool):
    update_qc_config("prefit", {"association_min_points": 100000})
    async with Client(mcp) as client:
        with pytest.warns(UserWarning, match="skipped"):
            blocked = await client.call_tool(tool, {"force": False})
        assert not blocked.is_error and "Fit blocked" in blocked.content[0].text
        forced = await client.call_tool(tool, {"force": True, "structured": True})
        assert not forced.is_error
        [row] = forced.structured_content["result"]["datasets"]
        assert row["force"] is True and row["fit_status"] == "converged"
        before = kg.get_qc_results(kind=row["kind"], stage="postfit")

        for value in ("false", "true", "yes", 1, 0, None):
            with pytest.raises(ToolError, match="force"):
                await getattr(kg, tool)(force=value)
            result = await client.call_tool(tool, {"force": value})
            assert result.is_error and "force" in result.content[0].text
        assert kg.get_qc_results(kind=row["kind"], stage="postfit") == before


@pytest.mark.asyncio
@pytest.mark.parametrize("force", [False, True])
async def test_k_obs_warning_is_separate_from_fit_and_qc(prepared, monkeypatch, force):
    fit = prepared.fittings["wt - imd"]
    prepared.add_fitting(deepcopy(fit), "other")

    def fail_rates():
        raise RuntimeError("observed rates unavailable")

    monkeypatch.setattr(fit, "fit_single_exponentials", fail_rates)
    async with Client(mcp) as client:
        with pytest.warns(UserWarning, match="wt - imd: k_obs"):
            plain = await client.call_tool("run_kinetics_fitting", {"force": force})
        with pytest.warns(UserWarning, match="wt - imd: k_obs"):
            result = await client.call_tool("run_kinetics_fitting", {"force": force, "structured": True})
        assert not plain.is_error and not result.is_error
        report = result.structured_content["result"]
    affected, other = report["datasets"]
    [warning] = affected["reasons"]
    assert "k_obs" in warning and "observed rates unavailable" in warning
    for text in (plain.content[0].text, report["message"]):
        assert f"Warning for wt - imd — {warning}" in text.splitlines()
        assert text.count(warning) == 1
        assert "Post-fit QC = pass" in text
    assert affected["warnings"] == [warning]
    assert affected["fit_status"] == "converged"
    assert affected["postfit"] == {"flag": "pass", "reasons": []}
    assert other["warnings"] == other["reasons"] == []
    assert "warnings" not in report
    saved = kg.get_qc_results(kind="kinetics", stage="postfit", detail="full")[0]["submission"]
    assert saved["warnings"] == [warning]
    assert saved["postfit"] == saved["native_postfit"] == affected["postfit"]

    skipped = await kg.run_kinetics_fitting(compute_k_obs=False, structured=True)
    assert "k_obs" not in skipped["message"] and not skipped["datasets"][0]["warnings"]


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["kinetics", "steady_state"])
async def test_warning_belongs_only_to_longest_matching_dataset(prepared, kind):
    rows = kg.obtain_sample_info_table()[:8]
    for i, row in enumerate(rows):
        row["Select"] = True
        # Give the prefix dataset only the four traces that pass equilibrium.
        row["SampleID"] = "Sample" if i < 4 else "Sample: control"
    kg.initiate_fitting_datasets(rows)
    submit = kg.run_kinetics_fitting if kind == "kinetics" else kg.run_steady_state_fitting
    with pytest.warns(UserWarning, match="Sample: control: .*fit skipped") as caught:
        response = await submit(structured=True)
    good, control = response["datasets"]
    assert good["Dataset"] == "Sample" and good["fit_status"] == "converged"
    assert good["reasons"] == []
    assert control["Dataset"] == "Sample: control" and control["fit_status"] == "blocked"
    [reason] = control["reasons"]
    assert reason in str(caught[0].message)
    assert response["message"].count(control["reasons"][0]) == 1
    saved = kg.get_qc_results(kind=kind, stage="postfit")
    assert [row["submission"]["reasons"] for row in saved] == [[], control["reasons"]]
    assert saved[1]["submission"]["native_postfit"] is None


@pytest.mark.asyncio
async def test_report_mixed_batch_and_reclassify_without_fitting(prepared, monkeypatch):
    other = deepcopy(next(iter(prepared.fittings.values())))
    other.assoc_lst = [y * 0 for y in other.assoc_lst]
    prepared.add_fitting(other, "flat")
    update_qc_config("postfit", {"rmse_warn_threshold_percent": 0.0001, "rmse_fail_threshold_percent": 0.0002})
    with pytest.warns(UserWarning, match="skipped"):
        response = await kg.run_kinetics_fitting(structured=True)
    good, blocked = response["datasets"]
    assert "wt - imd — Fit converged. Post-fit QC = fail" in response["message"]
    assert good["postfit"]["reasons"][0] in response["message"]
    assert "flat — Fit blocked. Post-fit QC = not_evaluated" in response["message"]
    assert blocked["reasons"][0] in response["message"]
    assert good["fit_status"] == "converged" and good["postfit"]["flag"] == "fail"
    assert blocked["fit_status"] == "blocked" and blocked["reasons"]
    assert blocked["postfit"]["flag"] == "not_evaluated"
    assert kg.get_fitting_parameters(include_qc=True)[0]["QC"]["postfit"] == "fail"
    assert kg.get_kinetics_fitting_results()
    monkeypatch.setattr(type(prepared), "submit_kinetics_fitting", lambda *a, **kw: pytest.fail("refit"))
    reset_qc_config("postfit")
    assert not prepared.postfit_qc_results
    [row] = kg.get_qc_results(kind="kinetics", datasets=[good["Dataset"]], detail="full")
    assert row["submission"]["postfit"] == good["postfit"]
    assert row["postfit"]["flag"] == "pass"
    assert row["postfit"]["bounds"]["parameters"]
    assert row["postfit"]["nrmse"]["traces"] == check_kinetics_fit_rmse()[0]["Traces"]
    assert row["postfit"]["dissociation"]["curves"]
    assert row["prefit"]["curves"][0]["Curve"] == 1
    assert kg.get_qc_results(datasets=[]) == []
    with pytest.raises(ToolError, match="Unknown datasets"):
        kg.get_qc_results(datasets=["gone"])
    json.dumps(row, allow_nan=False)


@pytest.mark.asyncio
async def test_preview_model_forced_and_disabled_stages(prepared):
    rows = kg.obtain_sample_info_table()[:8]
    for row in rows:
        row["Select"] = True
    result = kg.initiate_fitting_datasets(
        rows, trim_time=2, steady_state_model="two_to_one", fit_sigma=True, structured=True
    )
    [preview] = result["datasets"]
    expected = prepared.classify_fittings(steady_state_model="two_to_one", fit_sigma=True)
    assert preview["prefit"]["fit_sigma"]
    assert preview["prefit"]["reasons"] == expected[preview["Dataset"]]["reasons"]
    update_qc_config("prefit", {"association_min_points": 100000})
    with pytest.warns(UserWarning, match="skipped"):
        assert "blocked" in await kg.run_kinetics_fitting()
    forced = await kg.run_kinetics_fitting(force=True, structured=True)
    [row] = forced["datasets"]
    assert f"Fit converged (force=True). Post-fit QC = {row['postfit']['flag']}" in forced["message"]
    assert row["force"] and row["fit_status"] == "converged"
    assert row["prefit"]["kinetics"] == "blocked"
    assert row["postfit"]["flag"] in {"pass", "warn", "fail"}
    update_qc_config("prefit", enabled=False)
    update_qc_config("postfit", enabled=False)
    [row] = (await kg.run_steady_state_fitting(structured=True))["datasets"]
    assert row["prefit"]["steady_state"] == "disabled"
    assert row["postfit"]["flag"] == "disabled"
    assert row["fit_status"] == "converged"
    reset_qc_config()
    [row] = kg.get_qc_results(kind="steady_state", detail="full")
    assert row["postfit"]["nrmse"]["groups"]
    assert row["submission"]["postfit"]["flag"] == "disabled"
    assert row["postfit"]["flag"] == prepared.classify_steady_state_fits()[row["Dataset"]]["flag"]


def test_trimmed_missing_observations_and_batch_summary_match_direct_analyzer(prepared):
    fit = next(iter(prepared.fittings.values()))
    fit.trim_time = 5
    fit.assoc_lst[0][::3] = np.nan
    for i in range(24):
        prepared.add_fitting(deepcopy(fit), f"Sample {i}")
    direct = prepared.classify_fittings()
    results = kg.get_qc_results(stage="prefit", kind="kinetics")
    assert len(results) == len(direct) == 25
    for row in results:
        check = direct[row["Dataset"]]
        assert row["prefit"]["reasons"] == check["reasons"]
        assert row["prefit"]["excluded_curves"] == check["excluded_curves"]
        assert "curves" not in row["prefit"]
    [selected] = kg.get_qc_results(stage="prefit", kind="kinetics", detail="curves", datasets=["Sample 2"])
    assert selected["prefit"]["curves"] == json_value(direct["Sample 2"]["curves"])
    json.dumps(selected, allow_nan=False)


@pytest.mark.asyncio
async def test_steady_exclusions_belong_to_saved_fit_until_new_submission(prepared):
    update_qc_config("prefit", {"equilibrium_max_slope": 0.25})
    with pytest.warns(UserWarning, match="curves left out"):
        [outcome] = (await kg.run_steady_state_fitting(structured=True))["datasets"]
    assert outcome["excluded_curves"] == [4, 5, 6, 7]
    reset_qc_config("prefit")
    await kg.run_kinetics_fitting()
    [row] = kg.get_qc_results(kind="steady_state", detail="full")
    assert row["prefit"]["excluded_curves"] == [5, 6, 7]
    assert row["submission"]["excluded_curves"] == [4, 5, 6, 7]
    saved = kg.family_view(prepared, "steady_state").fittings[row["Dataset"]]
    assert saved.steady_state_excluded == [4, 5, 6, 7]
    assert row["postfit"]["flag"] == outcome["postfit"]["flag"]
    assert kg.get_rss_results(kind="steady_state")
    update_qc_config("prefit", {"association_min_points": 10000})
    with pytest.warns(UserWarning, match="skipped"):
        [blocked] = (await kg.run_steady_state_fitting(structured=True))["datasets"]
    assert blocked["fit_status"] == "blocked"
    assert not kg.get_rss_results(kind="steady_state")
    assert {p["Fit type"] for p in kg.get_fitting_parameters()} == {"Kinetics"}


def test_invalid_review_options_preserve_configuration():
    before = get_qc_config()
    for tool in (get_qc_config, update_qc_config):
        with pytest.raises(ToolError, match="Unknown QC stage"):
            tool("missing")
    with pytest.raises(ToolError, match="settings or enabled"):
        update_qc_config("postfit")
    with pytest.raises(ToolError, match="stage or fit kind"):
        kg.get_qc_results(kind="missing")
    with pytest.raises(ToolError, match="detail"):
        kg.get_qc_results(detail="missing")
    with pytest.raises(ToolError, match="steady-state fitting model"):
        kg.get_qc_results(stage="prefit", steady_state_model="missing")
    with pytest.raises(ToolError, match="steady-state fitting model"):
        kg.initiate_fitting_datasets(steady_state_model="missing")
    assert get_qc_config() == before


def test_diagnostics_explain_how_to_prepare_data():
    for tool in (check_inter_step_correction, check_kinetics_fit_rmse):
        with pytest.raises(ToolError, match="initiate_fitting_datasets"):
            tool()


@pytest.mark.asyncio
async def test_postfit_detail_filters_and_invalid_diagnostics_preserve_fit(prepared):
    await kg.run_kinetics_fitting()
    before = kg.get_fitting_parameters()
    with pytest.raises(ToolError, match="correction_npoints"):
        check_inter_step_correction(correction_npoints=-1)
    with pytest.raises(ToolError, match="threshold"):
        check_kinetics_fit_rmse(threshold_percent=-1)
    options = {"stage": "postfit", "kind": "kinetics"}
    [params] = kg.get_qc_results(**options, detail="parameters")
    [curves] = kg.get_qc_results(**options, detail="curves")
    diagnostics = {"dissociation", "nrmse", "bounds"}
    assert diagnostics.intersection(params["postfit"]) == {"bounds"}
    assert diagnostics.intersection(curves["postfit"]) == {"nrmse", "dissociation"}
    assert params["postfit"]["flag"] == curves["postfit"]["flag"]
    assert kg.get_fitting_parameters() == before


@pytest.mark.asyncio
async def test_skipped_fit_explains_the_block_when_postfit_checks_are_off(prepared):
    update_qc_config("prefit", {"association_min_points": 100000})
    update_qc_config("postfit", enabled=False)
    with pytest.warns(UserWarning, match="skipped"):
        response = await kg.run_kinetics_fitting(structured=True)
    [row] = response["datasets"]
    assert row["fit_status"] == "blocked"
    assert row["postfit"]["flag"] == "disabled"
    assert row["reasons"] and row["reasons"][0] in response["message"]


@pytest.mark.asyncio
async def test_infeasible_doses_do_not_replace_a_previous_submission(prepared):
    await kg.run_kinetics_fitting()
    before = kg.get_fitting_parameters()
    with pytest.raises(ToolError, match="Kd1 < Kd2"):
        await kg.run_kinetics_fitting(
            fitting_model="two_to_one_heterogeneous_ligand", Kd1_values=[2.0], Kd2_values=[1.0]
        )
    assert before and kg.get_fitting_parameters() == before


@pytest.mark.asyncio
async def test_batch_refresh_warning_is_separate_from_dataset_qc(prepared, monkeypatch):
    warning = "Previous combined kinetic table retained."
    submit = prepared.submit_kinetics_fitting

    def with_warning(**kwargs):
        batch = submit(**kwargs)
        batch["warnings"] = [warning]
        return batch

    monkeypatch.setattr(prepared, "submit_kinetics_fitting", with_warning)
    response = await kg.run_kinetics_fitting(structured=True)
    [row] = response["datasets"]
    assert row["fit_status"] == "converged"
    assert response["warnings"] == [warning]
    assert warning in response["message"]
    assert warning not in row["reasons"] and warning not in row["postfit"]["reasons"]
