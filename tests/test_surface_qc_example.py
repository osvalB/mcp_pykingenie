"""Run the Octet example through the real MCP client, including partial results."""

import runpy
from pathlib import Path

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from mcp_pykingenie.tools import _pykingenie as kg
from mcp_pykingenie.tools import _uncertainty

EXAMPLE = Path(__file__).parents[1] / "examples" / "surface_qc.py"


async def run_example(capsys):
    await runpy.run_path(str(EXAMPLE))["main"]()
    return capsys.readouterr().out


@pytest.mark.asyncio
async def test_example_reports_both_calculations_and_combined_verdict(capsys):
    output = await run_example(capsys)
    assert "LOO — completed." in output
    assert "RSS — completed." in output
    assert "Uncertainty QC — pass. Based on LOO and RSS." in output


@pytest.mark.asyncio
async def test_example_distinguishes_loo_coverage_from_estimates(monkeypatch, capsys):
    def failed_retry(fit):
        return {"status": "failed", "previous_evidence_retained": True, "retained_omissions_only": True}

    monkeypatch.setattr(_uncertainty, "_calculate_loo", failed_retry)
    output = await run_example(capsys)
    assert "Earlier LOO omission diagnostics were retained. No usable LOO estimates." in output
    assert "Earlier LOO estimates were retained" not in output
    assert "RSS — completed." in output


@pytest.mark.asyncio
async def test_example_reports_inapplicable_loo_and_incomplete_rss(monkeypatch, capsys):
    analyzer = type(kg.PY_KINETICS)
    profile = analyzer.calculate_asymmetric_error

    def incomplete(view):
        profile(view)
        [fit] = view.fittings.values()
        table = fit.df_fit_ci95_details
        table.loc[0, ["Upper status", "Upper reason"]] = ["target_not_reached", "No RSS crossing"]
        table.loc[0, "95% CI upper"] = float("nan")

    monkeypatch.setattr(_uncertainty, "_loo_applicable", lambda fit: False)
    monkeypatch.setattr(analyzer, "calculate_asymmetric_error", incomplete)
    output = await run_example(capsys)
    assert "LOO — not_applicable. LOO needs two fitted curves." in output
    assert "RSS — incomplete. Inspect endpoint statuses" in output
    assert "No RSS crossing" in output
    assert "Uncertainty QC — fail. Based on RSS." in output


@pytest.mark.asyncio
@pytest.mark.parametrize("persistent", [True, False])
async def test_example_runs_rss_even_when_loo_eligibility_is_unavailable(monkeypatch, capsys, persistent):
    applicable = _uncertainty._loo_applicable

    def unavailable(fit):
        if not persistent:
            monkeypatch.setattr(_uncertainty, "_loo_applicable", applicable)
        raise ValueError("missing trace mask")

    monkeypatch.setattr(_uncertainty, "_loo_applicable", unavailable)
    output = await run_example(capsys)
    assert "LOO — skipped. LOO eligibility could not be evaluated (missing trace mask)." in output
    assert "RSS — completed." in output
    assert kg.get_rss_results()[0]["intervals"]
    assert not kg.get_leave_one_out_results()
    if persistent:
        assert "Uncertainty QC — not_evaluated." in output
        assert "Uncertainty QC could not be evaluated (missing trace mask)." in output
    else:
        assert "Uncertainty QC — pass. Based on RSS." in output


@pytest.mark.asyncio
@pytest.mark.parametrize("failed, other", [("loo", "rss"), ("rss", "loo")])
async def test_example_reports_mcp_errors_separately_from_the_other_method(monkeypatch, capsys, failed, other):
    calculate = _uncertainty.calculate

    def fail_one(analysis, names, method):
        if method == failed:
            raise ToolError("calculation unavailable")
        return calculate(analysis, names, method)

    monkeypatch.setattr(_uncertainty, "calculate", fail_one)
    output = await run_example(capsys)
    assert f"{failed.upper()} — failed." in output and "calculation unavailable" in output
    assert f"{other.upper()} — completed." in output
    assert f"Uncertainty QC — pass. Based on {other.upper()}." in output
