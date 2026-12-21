"""Run a complete Octet quality review through an in-process MCP client."""

import asyncio
import json

from mcp import Client

import mcp_pykingenie.tools  # noqa: F401 - register the server tools
from mcp_pykingenie.mcp import mcp


async def main():
    """Check a prepared Octet sample and print its fit and uncertainty evidence."""
    async with Client(mcp) as client:

        async def call(tool, **kwargs):
            result = await client.call_tool(tool, kwargs)
            if result.is_error:
                raise RuntimeError(result.content[0].text)
            data = result.structured_content
            return data["result"] if isinstance(data, dict) and set(data) == {"result"} else data

        await call("load_octet_example")
        await call("align_association")
        await call("align_dissociation")
        await call("subtract_reference", reference_sensor="H1")
        table = await call("obtain_sample_info_table")
        for row in table:
            row["Select"] = row["SampleID"] == "wt - imd"

        preview = await call("initiate_fitting_datasets", sample_info=table, structured=True)
        [sample] = preview["datasets"]
        print(json.dumps(sample, indent=2))
        if sample["prefit"]["kinetics"] != "possible":
            return

        batch = await call("run_kinetics_fitting", structured=True)
        [fit] = batch["datasets"]
        print(json.dumps(fit, indent=2))
        if fit["fit_status"] != "converged" or fit["postfit"]["flag"] not in ("pass", "warn"):
            return

        selection = [fit["Dataset"]]
        [qc] = await call("get_qc_results", kind="kinetics", stage="posterror", datasets=selection)
        if qc["posterror"]["loo_applicable"]:
            await call("calc_leave_one_out_errors", datasets=selection, structured=True)
        await call("calc_rss_errors", datasets=selection)
        [qc] = await call("get_qc_results", kind="kinetics", datasets=selection)
        print(json.dumps(qc["posterror"], indent=2))
        print(json.dumps(await call("get_rss_results", datasets=selection), indent=2, ensure_ascii=False))


if __name__ == "__main__":
    asyncio.run(main())
