import numpy as np
import pytest
from mcp import Client

from mcp_pykingenie.mcp import mcp
from mcp_pykingenie.tools import _pykingenie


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
