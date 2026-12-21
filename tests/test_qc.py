import json
from copy import deepcopy

import numpy as np
import pandas as pd
import pytest
from mcp.server.mcpserver.exceptions import ToolError

from mcp_pykingenie.tools import _pykingenie as kg
from mcp_pykingenie.tools import check_kinetics_fit_rmse, get_qc_config, reset_qc_config, update_qc_config
from mcp_pykingenie.tools._qc import json_value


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
async def test_report_mixed_batch_and_reclassify_without_fitting(prepared, monkeypatch):
    other = deepcopy(next(iter(prepared.fittings.values())))
    other.assoc_lst = [y * 0 for y in other.assoc_lst]
    prepared.add_fitting(other, "flat")
    update_qc_config("postfit", {"rmse_warn_threshold_percent": 0.0001, "rmse_fail_threshold_percent": 0.0002})
    with pytest.warns(UserWarning, match="skipped"):
        good, blocked = (await kg.run_kinetics_fitting(structured=True))["datasets"]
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
    [row] = (await kg.run_kinetics_fitting(force=True, structured=True))["datasets"]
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


def test_json_preserves_nested_records_and_missing_values():
    source = {
        "table": pd.DataFrame({"Site": [np.int64(1)], "Value": [np.inf]}),
        "estimates": np.array([np.nan, 2.5]),
        "absent": pd.NA,
    }
    result = json_value(source)
    assert result == {"table": [{"Site": 1, "Value": None}], "estimates": [None, 2.5], "absent": None}
    json.dumps(result, allow_nan=False)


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
    assert outcome["excluded_curves"] == [4]
    reset_qc_config("prefit")
    await kg.run_kinetics_fitting()
    [row] = kg.get_qc_results(kind="steady_state", detail="full")
    assert row["prefit"]["excluded_curves"] == []
    assert row["submission"]["excluded_curves"] == [4]
    saved = kg.family_view(prepared, "steady_state").fittings[row["Dataset"]]
    assert saved.steady_state_excluded == [4]
    assert row["postfit"]["flag"] == outcome["postfit"]["flag"]
    assert kg.get_rss_results(kind="steady_state")
    update_qc_config("prefit", {"association_min_points": 10000})
    with pytest.warns(UserWarning, match="skipped"):
        [blocked] = (await kg.run_steady_state_fitting(structured=True))["datasets"]
    assert blocked["fit_status"] == "blocked"
    assert not kg.get_rss_results(kind="steady_state")
    assert {p["Fit type"] for p in kg.get_fitting_parameters()} == {"Kinetics"}
