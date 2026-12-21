"""Verify sample-table units against the same physical Octet concentrations."""

import json
from copy import deepcopy

import numpy as np
import pytest
from mcp import Client
from mcp.server.mcpserver.exceptions import ToolError

from mcp_pykingenie.mcp import mcp
from mcp_pykingenie.tools import _pykingenie as kg

DOSE = "[Analyte] (μM)"
SAMPLE = "wt - imd"


@pytest.fixture
def samples():
    kg.load_octet_example()
    kg.align_association()
    kg.align_dissociation()
    kg.subtract_reference(reference_sensor="H1")
    return kg.obtain_sample_info_table()[:8]


@pytest.mark.parametrize(
    ("unit", "amount", "factor"),
    [("M", 1.3e-7, "1000000"), ("mM", 0.00013, "1000"), ("nM", 130, "0.001"), ("pM", 130000, "0.000001")],
)
def test_mixed_units_are_normalized_once_and_reported_per_sample(samples, unit, amount, factor):
    row = samples[0]
    del row[DOSE]
    row[f"[Analyte] ({unit})"] = amount
    before = deepcopy(samples)
    for _ in range(2):
        message = kg.initiate_fitting_datasets(samples)
        assert SAMPLE in message and f"{unit} to μM" in message and f"×{factor}" in message
        assert kg.PY_KINETICS.fittings[SAMPLE].lig_conc_lst[0] == pytest.approx(0.13)
        assert samples == before


def test_micromolar_spellings_share_one_column_without_rescaling(samples):
    for row, spelling in zip(samples[:3], ["uM", "µM", "μM"], strict=True):
        row[f"[Analyte] ({spelling})"] = row.pop(DOSE)
    prepared = kg.prepare_sample_rows(samples)
    assert all([key for key in row if "[Analyte]" in key] == [DOSE] for row in prepared)
    assert "Converted" not in kg.initiate_fitting_datasets(samples)
    assert kg.PY_KINETICS.fittings[SAMPLE].lig_conc_lst[0] == pytest.approx(0.13)


def test_equivalent_mixed_doses_remain_one_distinct_concentration_for_qc(samples):
    doses = [("M", 1.3e-7), ("mM", 0.00013), ("uM", 0.13), ("nM", 130), ("pM", 130000)]
    rows = samples[: len(doses)]
    for row, (unit, amount) in zip(rows, doses, strict=True):
        del row[DOSE]
        row[f"[Analyte] ({unit})"] = amount
    message = kg.initiate_fitting_datasets(rows)
    assert set(kg.PY_KINETICS.fittings[SAMPLE].lig_conc_lst) == {0.13}
    assert message.count("Converted") == 4
    for unit in ("M", "mM", "nM", "pM"):
        assert f"Converted {unit} to μM" in message


@pytest.mark.asyncio
async def test_nanomolar_input_matches_micromolar_fit_through_mcp(samples):
    kg.initiate_fitting_datasets(samples)
    await kg.run_kinetics_fitting()
    reference = kg.get_kinetics_fitting_results()
    assert reference
    for row in samples:
        row["[Analyte] (nM)"] = row.pop(DOSE) * 1000
    async with Client(mcp) as client:
        result = await client.call_tool("initiate_fitting_datasets", {"sample_info": json.dumps(samples)})
        assert not result.is_error, result.content
        message = result.content[0].text
        assert "nM to μM" in message and "×0.001" in message and "8 rows" in message
    await kg.run_kinetics_fitting()
    fitted = kg.get_kinetics_fitting_results()
    for key in ("Concentration [µM]", "Kd [µM]", "(Derived) k_on [1/µM/s]", "k_off [1/s]", "Smax"):
        np.testing.assert_allclose([r[key] for r in fitted], [r[key] for r in reference], rtol=1e-8)


@pytest.mark.asyncio
async def test_invalid_units_or_unrepresentable_values_leave_both_fits_and_loo_unchanged(samples):
    kg.initiate_fitting_datasets(samples)
    await kg.run_kinetics_fitting()
    await kg.calc_leave_one_out_errors()
    await kg.run_steady_state_fitting()
    fit = kg.PY_KINETICS.fittings[SAMPLE]
    before = kg.get_fitting_parameters(), kg.get_leave_one_out_results()
    assert all(before)
    for change in (
        {"[Analyte]": 1},
        {"[Analyte] (mg/mL)": 1},
        {"[Analyte] (NM)": 1},
        {DOSE: 1, "[Analyte] (nM)": 1000},
        {"[Analyte] (M)": 1e308},
        {"[Analyte] (pM)": 5e-324},
        {"[Analyte] (nM)": False},
        {"[Analyte] (nM)": "130"},
    ):
        bad = deepcopy(samples)
        del bad[0][DOSE]
        bad[0].update(change)
        with pytest.raises(ToolError, match=r"Sample row 1.*[Aa]nalyte"):
            kg.initiate_fitting_datasets(bad)
        assert kg.PY_KINETICS.fittings[SAMPLE] is fit
        assert (kg.get_fitting_parameters(), kg.get_leave_one_out_results()) == before
