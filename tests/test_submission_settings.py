"""Original fit and QC settings survive changes to the analyzer."""

import json
from copy import deepcopy

import pytest
from mcp import Client

from mcp_pykingenie.mcp import mcp
from mcp_pykingenie.tools import _pykingenie as kg
from mcp_pykingenie.tools import get_qc_config, reset_qc_config, update_qc_config


def saved(kind="kinetics", detail="full"):
    [row] = kg.get_qc_results(kind=kind, stage="postfit", detail=detail)
    return row["submission"]


@pytest.mark.asyncio
async def test_original_thresholds_survive_reclassification_and_a_different_fit(prepared):
    update_qc_config("prefit", {"below_baseline_window": [0.5, 0.8]})
    update_qc_config("postfit", {"rmse_warn_threshold_percent": 0.0001, "rmse_fail_threshold_percent": None})
    update_qc_config("posterror", {"rss_width_warn": 2.0})
    expected = {
        stage: {key: value for key, value in config.items() if key not in ("fields", "defaults")}
        for stage, config in get_qc_config().items()
    }
    await kg.run_kinetics_fitting()
    assert saved()["postfit"]["flag"] == "warn"
    reset_qc_config()
    await kg.run_steady_state_fitting(steady_state_model="two_to_one", fit_sigma=True)
    async with Client(mcp) as client:
        result = await client.call_tool("get_qc_results", {"kind": "kinetics", "detail": "full"})
        assert not result.is_error
        [row] = result.structured_content["result"]
    assert row["postfit"]["flag"] == "pass"
    assert row["submission"]["postfit"]["flag"] == "warn"
    assert row["submission"]["qc_config"] == expected
    assert "qc_config" not in saved(detail="summary")
    steady = saved("steady_state")
    assert steady["settings"] == {"fit_sigma": True}
    assert steady["qc_config"]["postfit"]["settings"] == get_qc_config("postfit")["postfit"]["settings"]
    assert steady["qc_config"]["posterror"]["rss_width_limits"]["other"]["warn"] == 2.5
    json.dumps(row, allow_nan=False)


@pytest.mark.asyncio
async def test_same_model_and_verdict_can_have_different_fit_settings(prepared):
    [joint] = (await kg.run_kinetics_fitting(structured=True))["datasets"]
    assert joint["settings"] == {
        "fitting_region": "association_dissociation",
        "linked_smax": False,
        "compute_k_obs": True,
        "trim_time": 0,
    }
    assert saved(detail="summary")["settings"] == joint["settings"]
    await kg.run_kinetics_fitting(fitting_region="dissociation")
    wash = saved()
    assert wash["postfit"] == joint["postfit"]
    assert wash["settings"] == {"fitting_region": "dissociation", "trim_time": 0}
    rows = kg.obtain_sample_info_table()[:8]
    for row in rows:
        row["Select"] = True
    kg.initiate_fitting_datasets(rows, trim_time=2)
    await kg.run_kinetics_fitting(fitting_region="association", linked_smax=True, compute_k_obs=False)
    assert saved()["settings"] == {
        "fitting_region": "association",
        "linked_smax": True,
        "compute_k_obs": False,
        "trim_time": 2,
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "model, options",
    [
        ("two_to_one", {"fit_sigma": True}),
        ("one_to_one_if", {"fit_signal_ratio": True}),
        ("two_to_one_heterogeneous_ligand", {"Kd1_values": [0.01, 0.02], "Kd2_values": None}),
    ],
)
async def test_blocked_submission_retains_only_applicable_options(prepared, model, options):
    update_qc_config("prefit", {"association_min_points": 100000})
    expected = {"fitting_region": "association_dissociation", "linked_smax": True, "trim_time": 0, **deepcopy(options)}
    with pytest.warns(UserWarning, match="skipped"):
        result = await kg.run_kinetics_fitting(fitting_model=model, linked_smax=True, structured=True, **options)
    [row] = result["datasets"]
    assert row["fit_status"] == "blocked"
    assert row["settings"] == expected
    if "Kd1_values" in options:
        options["Kd1_values"].append(1.0)
        row["settings"]["Kd1_values"].clear()
    reset_qc_config()
    assert saved()["settings"] == expected
    assert saved()["qc_config"]["prefit"]["settings"]["association_min_points"] == 100000


@pytest.mark.asyncio
async def test_failed_refit_records_its_own_settings_and_thresholds(prepared, monkeypatch):
    await kg.run_kinetics_fitting()
    update_qc_config("postfit", {"rmse_warn_threshold_percent": 8})

    def fail(**options):
        raise RuntimeError("solver failed")

    monkeypatch.setattr(prepared.fittings["wt - imd"], "fit_one_site_assoc_and_disso", fail)
    with pytest.warns(UserWarning, match="solver failed"):
        await kg.run_kinetics_fitting(linked_smax=True)
    reset_qc_config()
    failed = saved()
    assert failed["fit_status"] == "failed"
    assert failed["settings"]["linked_smax"] is True
    assert failed["qc_config"]["postfit"]["settings"]["rmse_warn_threshold_percent"] == 8
    assert failed["postfit"]["flag"] == "not_evaluated"


@pytest.mark.asyncio
async def test_disabled_stages_and_forced_preview_keep_their_own_settings(prepared):
    for stage in get_qc_config():
        update_qc_config(stage, enabled=False)
    await kg.run_steady_state_fitting()
    reset_qc_config()
    update_qc_config("prefit", {"association_min_points": 100000})
    await kg.run_kinetics_fitting(force=True, fitting_model="two_to_one", fit_sigma=True)
    original = saved()
    assert original["force"] and original["prefit"]["kinetics"] == "blocked"
    assert original["settings"]["fit_sigma"] is True
    assert original["prefit"]["fit_sigma"] is False
    original["qc_config"]["prefit"]["settings"]["association_min_points"] = 0
    assert saved()["qc_config"]["prefit"]["settings"]["association_min_points"] == 100000
    steady = saved("steady_state")
    assert steady["settings"] == {}
    assert steady["qc_config"] == {stage: {"enabled": False, "settings": None} for stage in get_qc_config()}
