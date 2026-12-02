from types import SimpleNamespace

import numpy as np
import pytest
from mcp import Client
from mcp.server.mcpserver.exceptions import ToolError

from mcp_pykingenie.mcp import mcp
from mcp_pykingenie.tools import _inter_step, _pykingenie


def _set_fittings(monkeypatch, **fittings):
    analyzer = SimpleNamespace(fittings=fittings, fittings_names=list(fittings))
    monkeypatch.setattr(_pykingenie, "PY_KINETICS", analyzer)


@pytest.mark.parametrize(
    ("parameter", "value"),
    [
        ("threshold", -0.05),
        ("threshold", float("nan")),
        ("noise_multiplier", 0),
        ("noise_multiplier", float("inf")),
        ("noise_window_seconds", 0),
        ("correction_npoints", 0),
        ("correction_npoints", 1.5),
    ],
)
def test_rejects_invalid_inputs(parameter, value):
    with pytest.raises(ToolError, match=parameter):
        _inter_step.check_inter_step_correction(**{parameter: value})


def test_requires_fitting_datasets():
    with pytest.raises(ToolError, match="initiate_fitting_datasets"):
        _inter_step.check_inter_step_correction()


def test_relative_cutoff_and_unavailable_noise(monkeypatch):
    _set_fittings(
        monkeypatch,
        mixed=SimpleNamespace(
            assoc_lst=[[10.0, 1.0], [-200.0, -100.0], [np.nan]],
            disso_lst=[[1.05, 5.0], [-90.0, -200.0], []],
        ),
        zero=SimpleNamespace(assoc_lst=[[0.0], [0.0]], disso_lst=[[0.0], [0.01]]),
    )

    [mixed, zero] = _inter_step.check_inter_step_correction()
    assert [mixed["Flag"], zero["Flag"]] == ["not_evaluated", "not_evaluated"]
    assert [trace["Flag"] for trace in mixed["Traces"]] == ["pass", "not_evaluated", "not_evaluated"]
    assert mixed["Traces"][1]["Local noise"] is None
    assert mixed["Traces"][2]["Association end"] is None
    assert mixed["Traces"][2]["Dissociation start"] is None

    [mixed, zero] = _inter_step.check_inter_step_correction(noise_multiplier=None)
    assert [mixed["Flag"], zero["Flag"]] == ["warn", "warn"]
    assert mixed["Traces"][1]["Flag"] == "warn"
    assert mixed["Traces"][1]["Jump"] == 10.0
    assert mixed["Traces"][1]["Relative jump"] == 0.1
    assert [trace["Flag"] for trace in zero["Traces"]] == ["pass", "warn"]
    assert all(trace["Relative jump"] is None for trace in zero["Traces"])
    relaxed = _inter_step.check_inter_step_correction(threshold=0.11, noise_multiplier=None)
    assert relaxed[0]["Traces"][1]["Flag"] == "pass"


def test_warns_only_above_both_cutoffs(monkeypatch):
    _set_fittings(
        monkeypatch,
        fitting=SimpleNamespace(assoc_lst=[[4.0], [4.0], [4.0]], disso_lst=[[4.125], [4.375], [4.5]]),
    )
    monkeypatch.setattr(_inter_step, "_local_jump_noise", lambda *args: 0.125)

    [dataset] = _inter_step.check_inter_step_correction()
    assert dataset["Flag"] == "warn"
    assert [trace["Flag"] for trace in dataset["Traces"]] == ["pass", "pass", "warn"]
    assert [trace["Jump / noise"] for trace in dataset["Traces"]] == [1.0, 3.0, 4.0]
    [dataset] = _inter_step.check_inter_step_correction(noise_multiplier=4)
    assert dataset["Flag"] == "pass"


def test_one_point_correction_has_zero_residual_noise(monkeypatch):
    _set_fittings(
        monkeypatch,
        fitting=SimpleNamespace(
            assoc_lst=[[0.2]],
            disso_lst=[[0.2]],
            time_assoc_lst=[[0.0]],
            time_disso_lst=[[1.0]],
        ),
    )
    [dataset] = _inter_step.check_inter_step_correction(correction_npoints=1)
    [trace] = dataset["Traces"]
    assert dataset["Flag"] == "pass"
    assert trace["Local noise"] == 0.0
    assert trace["Jump"] == 0.0
    assert trace["Jump / noise"] is None


@pytest.mark.asyncio
async def test_octet_bundle_flags_before_and_after_correction_through_mcp():
    async with Client(mcp) as client:

        async def call(name, arguments=None):
            result = await client.call_tool(name, arguments or {})
            assert not result.is_error, result.content
            data = result.structured_content
            return data["result"] if isinstance(data, dict) and "result" in data else data

        experiment = {"experiment_id": "Example Experiment"}

        async def assess(arguments=None):
            await call("initiate_fitting_datasets", {"trim_time": 5})
            datasets = await call("check_inter_step_correction", arguments)
            traces = [trace for dataset in datasets for trace in dataset["Traces"]]
            assert len(datasets) == 6 and len(traces) == 63
            assert all(trace["Local noise"] > 0 for trace in traces)
            assert all(fitting.signal_assoc_fit is None for fitting in _pykingenie.PY_KINETICS.fittings.values())
            return datasets, traces

        await call("load_octet_example")
        raw, raw_traces = await assess()
        await call("align_association", experiment)
        aligned, aligned_traces = await assess()
        await call("inter_step_correction", experiment)
        corrected, corrected_traces = await assess({"correction_npoints": 2})

    for datasets, traces, warned_datasets, warned_traces, relative_warnings in (
        (raw, raw_traces, 0, 0, 0),
        (aligned, aligned_traces, 5, 18, 36),
        (corrected, corrected_traces, 0, 0, 11),
    ):
        assert sum(dataset["Flag"] == "warn" for dataset in datasets) == warned_datasets
        assert sum(trace["Flag"] == "warn" for trace in traces) == warned_traces
        assert sum(trace["Relative jump"] > 0.05 for trace in traces) == relative_warnings

    np.testing.assert_allclose(
        [trace["Jump"] for trace in raw_traces], [trace["Jump"] for trace in aligned_traces], atol=1e-7
    )
    assert max(trace["Jump / noise"] for trace in corrected_traces) == pytest.approx(2.0165, rel=1e-3)
    for dataset in corrected:
        fit = _pykingenie.PY_KINETICS.fittings[dataset["Dataset"]]
        for trace, association, dissociation in zip(dataset["Traces"], fit.assoc_lst, fit.disso_lst, strict=True):
            assert trace["Association end"] == association[-1]
            assert trace["Dissociation start"] == dissociation[0]
