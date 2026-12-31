"""Carterra single-cycle example analysed only through MCP tool calls.

Reproduces pyKinGenie's notebook ``16_carterra_global_smax.ipynb``: 13
injections on one sensor, imported with an info sheet, fitted with a one-site
model and one global Smax. Data sources and license: data/carterra_single_cycle.
"""

import json
from pathlib import Path

import pytest
from mcp import Client

from mcp_pykingenie.mcp import mcp

DATA = Path(__file__).parent / "data" / "carterra_single_cycle"
CSV = str(DATA / "carterra_rows.csv")
INFO_SHEET = str(DATA / "Example Data Info Sheet - Carterra.xlsx")

# Reference values from direct PyKinGenie 1.1.0 with global Smax.
REFERENCE_KD_UM = 0.02245897
REFERENCE_KOFF = 8.60352e-5
REFERENCE_SMAX = 223.86753
REFERENCE_LOO = {"Kd [µM]": "2.20e-02 ± 1.16e-03", "k_off [1/s]": "8.52e-05 ± 1.47e-06"}


def value(result):
    """Return the Python value of an MCP tool result."""
    structured = result.structured_content
    if isinstance(structured, dict) and set(structured) == {"result"}:
        return structured["result"]
    if structured is not None:
        return structured
    text = result.content[0].text
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return text


@pytest.mark.asyncio
async def test_carterra_single_cycle_global_smax_with_tools_only():
    async with Client(mcp) as client:

        async def call(name, args=None):
            result = await client.call_tool(name, args or {})
            assert not result.is_error, result.content
            return value(result)

        formats = await call("detect_data_format", {"paths": [CSV, INFO_SHEET]})
        assert [row["format"] for row in formats] == ["carterra_csv", "unknown"]

        sheet = await call("read_info_sheet", {"path": INFO_SHEET})
        included = [row for row in sheet if row["Included"]]
        assert [row["Position"] for row in included] == ["A1", "A5", "A9"]
        assert {(row["Baseline_s"], row["Association_s"], row["Dissociation_s"]) for row in included} == {
            (120.0, 300.0, 720.0)
        }

        message = await call("import_binding_data", {
            "paths": CSV, "exp_name": "carterra", "info_sheet": INFO_SHEET, "single_cycle": True,
        })
        assert "Experiment 'carterra' imported (carterra_csv)" in message
        assert "Step types: ASSOC x13, DISASSOC x13, BASELINE x1." in message
        assert "Association traces: 13." in message
        assert "without concentration" not in message

        assert Path((await call("plot_traces_with_all_steps")).split(": ", 1)[1].strip()).is_file()
        await call("align_association", {"experiment_id": "carterra"})

        # The info sheet selects its five included concentrations; fit all 13.
        table = await call("obtain_sample_info_table")
        concentrations = [row["[Analyte] (μM)"] for row in table]
        assert len(table) == 13
        assert concentrations[0] == pytest.approx(0.000244)
        assert concentrations[-1] == pytest.approx(1.0)
        assert {row["SampleID"] for row in table} == {"AE.A244"}
        assert sum(row["Select"] for row in table) == 5
        for row in table:
            row["Select"] = True
        result = await call("initiate_fitting_datasets", {"sample_info": table, "structured": True})
        [preview] = result["datasets"]
        assert preview["Dataset"] == "AE.A244"
        assert preview["prefit"]["steady_state"] == "blocked"
        assert preview["prefit"]["kinetics"] == "possible"
        result = await call("run_steady_state_fitting", {"force": True, "structured": True})
        [steady] = result["datasets"]
        assert steady["force"] and steady["fit_status"] == "blocked"
        assert not await call("get_rss_results", {"kind": "steady_state"})

        result = await call("run_kinetics_fitting", {
            "structured": True,
            "fitting_model": "one_to_one", "fitting_region": "association_dissociation", "linked_smax": True,
        })
        [outcome] = result["datasets"]
        assert outcome["fit_status"] == "converged"
        assert outcome["postfit"] == {"flag": "pass", "reasons": []}
        [params] = await call("get_kinetics_fitting_results")
        assert params["Kd [µM]"] == pytest.approx(REFERENCE_KD_UM, rel=1e-3)
        assert params["k_off [1/s]"] == pytest.approx(REFERENCE_KOFF, rel=1e-3)
        assert params["Smax"] == pytest.approx(REFERENCE_SMAX, rel=1e-3)

        message = await call("calc_leave_one_out_errors")
        assert "Successful fits: AE.A244. Failed fits: none." in message
        [loo] = await call("get_leave_one_out_results")
        assert {key: loo[key] for key in REFERENCE_LOO} == REFERENCE_LOO

        [rss] = await call("calc_rss_errors", {"datasets": ["AE.A244"]})
        assert rss["status"] == "completed"
        [intervals] = await call("get_rss_results")
        for interval in intervals["intervals"]:
            assert interval["Lower status"] == interval["Upper status"] == "resolved"
            assert interval["95% CI lower"] <= params[interval["Parameter"]] <= interval["95% CI upper"]
        [report] = await call("get_qc_results", {"kind": "kinetics", "detail": "full"})
        assert report["postfit"]["flag"] == report["postfit"]["checks"]["nrmse"] == "pass"
        [diagnostic] = await call("check_kinetics_fit_rmse")
        traces = diagnostic["Traces"]
        assert traces == report["postfit"]["nrmse"]["traces"]
        # Trace 10 adds little signal to the previous injections. Only the
        # total response relative to the cycle baseline determines its flag.
        association, wash = [row for row in traces if row["Trace"] == 10]
        assert "recorded baseline" in association["Normalisation source"]
        assert "recorded baseline" in wash["Normalisation source"]
        assert association["Normalised RMSE (%)"] == pytest.approx(6.09, abs=0.02)
        assert association["Incremental nRMSE (%)"] == pytest.approx(12.12, abs=0.02)
        assert association["Flag"] == "warn"
        assert wash["Flag"] == "pass" and wash["Incremental nRMSE (%)"] is None
        assert report["posterror"]["flag"] == "pass"
        assert set(report["posterror"]["checks"]) == {"loo_coverage", "loo_robustness", "loo_influence", "rss_precision"}
        assert len(report["posterror"]["omissions"]) == 13
        json.dumps(report, allow_nan=False)

        for plot in ("plot_kinetic_traces", "plot_kinetics_residuals"):
            assert Path((await call(plot)).split(": ", 1)[1].strip()).is_file()
