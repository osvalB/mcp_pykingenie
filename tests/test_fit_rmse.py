from types import SimpleNamespace

import numpy as np
import pytest
from mcp import Client
from mcp.server.mcpserver.exceptions import ToolError

from mcp_pykingenie.mcp import mcp
from mcp_pykingenie.tools import _pykingenie, check_kinetics_fit_rmse


def test_residuals_use_only_fitted_points_and_share_one_response_scale():
    fitting = SimpleNamespace(
        trim_time=3,
        lig_conc_lst=[np.float64(0.1)],
        time_assoc_lst=[np.arange(8)],
        assoc_lst=[[100, 0, 0, 4, 4, 4, 4, 4]],
        signal_assoc_fit=[[np.nan, -100, -100, 4, 4, 4, 4, 4]],
        time_disso_lst=[100 + np.arange(8)],
        disso_lst=[[0, 0, 0, 4, 4, 4, 4, 4]],
        signal_disso_fit=[[np.nan, -100, -100, 3.5, 3.5, 3.5, 3.5, 3.5]],
    )
    _pykingenie.PY_KINETICS.add_fitting(fitting, "sample")

    [report] = check_kinetics_fit_rmse(threshold_percent=12.6, fail_threshold_percent=None)
    assert report["Flag"] == "pass"
    association, dissociation = report["Traces"]
    assert [row["Fitted points"] for row in (association, dissociation)] == [5, 5]
    assert [row["Association response span"] for row in (association, dissociation)] == [4, 4]
    assert association["RMSE"] == 0
    assert dissociation["RMSE"] == 0.5
    assert dissociation["Analyte_concentration_micromolar"] == 0.1
    assert dissociation["Normalised RMSE (%)"] == 12.5

    [report] = check_kinetics_fit_rmse(threshold_percent=12.5, fail_threshold_percent=None)
    assert report["Flag"] == "warn"
    assert [row["Flag"] for row in report["Traces"]] == ["pass", "warn"]


def test_low_response_and_partial_fits_preserve_available_raw_rmse():
    time = np.arange(5)
    fitting = SimpleNamespace(
        time_assoc_lst=[time, time],
        assoc_lst=[[2] * 5, [0, 0, 0, 1, 2]],
        signal_assoc_fit=[[1.9] * 5, None],
    )
    _pykingenie.PY_KINETICS.add_fitting(fitting, "sample")
    _pykingenie.PY_KINETICS.add_fitting(SimpleNamespace(), "before fit")

    report, unfitted = check_kinetics_fit_rmse(min_response=0.01)
    assert report["Flag"] == unfitted["Flag"] == "not_evaluated"
    assert unfitted["Traces"] == []
    weak, missing = report["Traces"]
    assert weak["RMSE"] == pytest.approx(0.1)
    assert weak["Normalised RMSE (%)"] is None
    assert missing["RMSE"] is None
    assert [row["Flag"] for row in report["Traces"]] == ["low_signal", "not_evaluated"]


def test_inclusive_warning_exclusive_failure_and_flagged_curve_summary():
    time = np.arange(8)
    response = np.array([0, 0, 0, 10, 10, 10, 10, 10], dtype=float)
    fitting = SimpleNamespace(
        lig_conc_lst=[0.13, 0.01],
        time_assoc_lst=[time, time],
        assoc_lst=[response, response],
        signal_assoc_fit=[response + 0.5, response + 1],
        time_disso_lst=[time, time],
        disso_lst=[response, response],
        signal_disso_fit=[response + 1.25, response + 0.25],
    )
    _pykingenie.PY_KINETICS.add_fitting(fitting, "sample")

    [report] = check_kinetics_fit_rmse()
    assert report["Flag"] == "fail"
    assert [(row["Normalised RMSE (%)"], row["Flag"]) for row in report["Traces"]] == [
        (5, "warn"), (10, "warn"), (12.5, "fail"), (2.5, "pass"),
    ]
    assert report["Flagged curves"] == [
        {
            "Trace": 1, "Analyte_concentration_micromolar": 0.13, "Flag": "fail",
            "Phases": [
                {"Phase": "Association", "Flag": "warn", "Normalised RMSE (%)": 5},
                {"Phase": "Dissociation", "Flag": "fail", "Normalised RMSE (%)": 12.5},
            ],
        },
        {
            "Trace": 2, "Analyte_concentration_micromolar": 0.01, "Flag": "warn",
            "Phases": [{"Phase": "Association", "Flag": "warn", "Normalised RMSE (%)": 10}],
        },
    ]


def test_low_signal_does_not_fail_or_hide_passes():
    time = np.arange(9)
    weak = np.array([0, 0, 0, 0.05, 0.05, 0.05, 0.05, 0.05, 0.05])
    weak_fit = weak + 0.02 * (-1.0) ** time
    strong = 200 * weak
    _pykingenie.PY_KINETICS.add_fitting(SimpleNamespace(
        time_assoc_lst=[time, time],
        assoc_lst=[weak, strong],
        signal_assoc_fit=[weak_fit, strong + 0.25],
    ), "mixed")
    _pykingenie.PY_KINETICS.add_fitting(SimpleNamespace(
        time_assoc_lst=[time], assoc_lst=[weak], signal_assoc_fit=[weak_fit],
    ), "weak only")

    mixed, weak_only = check_kinetics_fit_rmse()
    assert mixed["Flag"] == "pass"
    assert weak_only["Flag"] == "not_evaluated"
    assert mixed["Flagged curves"] == weak_only["Flagged curves"] == []
    weak_row, passed_row = mixed["Traces"]
    expected_noise = 0.04 / (0.6744897501960817 * np.sqrt(2))
    assert weak_row["Estimated noise"] == pytest.approx(expected_noise)
    assert weak_row["Signal / noise"] == pytest.approx(0.05 / expected_noise)
    assert weak_row["RMSE"] == pytest.approx(0.02)
    assert weak_row["Normalised RMSE (%)"] is None
    assert weak_row["Flag"] == "low_signal"
    assert passed_row["Flag"] == "pass"


def test_dissociation_only_time_limit_survives_a_subsequent_steady_state_fit():
    _pykingenie.load_octet_example()
    _pykingenie.initiate_fitting_datasets(_pykingenie.obtain_sample_info_table(), trim_time=4)
    analyzer = _pykingenie.PY_KINETICS
    for fitter in analyzer.fittings.values():
        fitter.fit_one_site_dissociation(time_limit=20)

    reports = check_kinetics_fit_rmse()
    assert reports
    for report in reports:
        fitter = analyzer.fittings[report["Dataset"]]
        for row, time in zip(report["Traces"], fitter.time_disso_lst_subset, strict=True):
            assert row["Phase"] == "Dissociation"
            assert row["Fitted points"] == np.count_nonzero(time - time[0] >= 4)
            assert row["Flag"] == "low_signal" or row["Normalised RMSE (%)"] is not None

    with _pykingenie.keep_fit_results("kinetics"):
        analyzer.submit_steady_state_fitting()
    assert check_kinetics_fit_rmse() == reports


@pytest.mark.parametrize(
    ("argument", "value"),
    [
        ("threshold_percent", 0), ("threshold_percent", np.nan),
        ("min_response", -1), ("min_response", np.inf),
        ("fail_threshold_percent", 0), ("fail_threshold_percent", np.nan),
        ("min_signal_to_noise", -1), ("min_signal_to_noise", np.inf),
    ],
)
def test_rejects_invalid_thresholds(argument, value):
    with pytest.raises(ToolError, match=argument):
        check_kinetics_fit_rmse(**{argument: value})


@pytest.mark.asyncio
async def test_fit_rmse_is_available_through_mcp():
    _pykingenie.load_octet_example()
    _pykingenie.initiate_fitting_datasets(_pykingenie.obtain_sample_info_table(), trim_time=4)
    await _pykingenie.run_kinetics_fitting()

    async with Client(mcp) as client:
        result = await client.call_tool("check_kinetics_fit_rmse")

    assert not result.is_error
    reports = result.structured_content["result"]
    assert len(reports) == len(_pykingenie.PY_KINETICS.fittings_names)
    flagged = []
    for report in reports:
        assert {row["Phase"] for row in report["Traces"]} == {"Association", "Dissociation"}
        assert all(row["Fitted points"] > 0 for row in report["Traces"])
        for row in report["Traces"]:
            assert row["Estimated noise"] is not None
            assert row["Flag"] == "low_signal" or row["Normalised RMSE (%)"] is not None
        flagged.extend(report["Flagged curves"])
    assert flagged
    assert all(curve["Flag"] in {"warn", "fail"} and curve["Phases"] for curve in flagged)
