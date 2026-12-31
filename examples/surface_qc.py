"""Run a complete Octet quality review through an in-process MCP client."""

import asyncio
import json

from mcp import Client

import mcp_pykingenie.tools  # noqa: F401 - register the server tools
from mcp_pykingenie.mcp import mcp


async def report_uncertainty(call, dataset):
    """Report each attempt before reading the verdict for all available evidence."""
    selection = [dataset]
    # The LOO tool checks eligibility itself. Both calculations use the same
    # saved fit, so run them in sequence even if the first tool returns an error.
    for method, tool, options in (
        ("LOO", "calc_leave_one_out_errors", {"structured": True}),
        ("RSS", "calc_rss_errors", {}),
    ):
        try:
            response = await call(tool, datasets=selection, **options)
        except RuntimeError as exc:
            print(f"{method} — failed. {exc}")
            continue
        [attempt] = response["datasets"] if method == "LOO" else response
        reason = attempt.get("reason")
        print(f"{method} — {attempt['status']}." + (f" {reason}" if reason else ""))
        if attempt.get("retained_omissions_only"):
            print("Earlier LOO omission diagnostics were retained. No usable LOO estimates.")
        elif attempt.get("previous_evidence_retained"):
            print(f"Earlier {method} estimates were retained.")

    [row] = await call("get_qc_results", kind="kinetics", stage="posterror", datasets=selection)
    qc = row["posterror"]
    methods = " and ".join(method.upper() for method in qc.get("methods", []))
    print(f"Uncertainty QC — {qc['flag']}." + (f" Based on {methods}." if methods else ""))
    print(json.dumps(qc, indent=2, ensure_ascii=False))
    print(json.dumps(await call("get_rss_results", datasets=selection), indent=2, ensure_ascii=False))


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

        await report_uncertainty(call, fit["Dataset"])
        flags = await call("get_surface_qc_flags", kind="kinetics", datasets=[fit["Dataset"]])
        [summary] = flags["summary"]
        print(f"{summary['SampleID']} — Fit {summary['fit_status']}. Overall QC — {summary['overall_qc']}.")


if __name__ == "__main__":
    asyncio.run(main())
