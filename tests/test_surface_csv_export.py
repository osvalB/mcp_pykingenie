"""Read exported CSVs with a fresh PyKinGenie analyzer and through MCP."""

import json
from pathlib import Path

import numpy as np
import pandas as pd
import pykingenie
import pytest
from mcp import Client
from mcp.server.mcpserver.exceptions import ToolError

from mcp_pykingenie.mcp import mcp
from mcp_pykingenie.tools import _pykingenie as kg
from mcp_pykingenie.tools import export_kingenie_surface_csv as export_csv

DATA = Path(__file__).parent / "data"
DOSE = "Analyte_concentration_micromolar_constant"


@pytest.fixture
def octet():
    kg.load_octet_example()
    kg.align_association()
    kg.align_dissociation()
    kg.subtract_reference(reference_sensor="H1")
    rows = kg.obtain_sample_info_table()[:8]
    kg.initiate_fitting_datasets(rows)
    return rows


def reload_csv(path):
    assert pykingenie.detect_file_format(path) == "kingenie_surface"
    fresh = pykingenie.KineticsAnalyzer()
    fresh.load([path])
    fresh.merge_ligand_conc_df()
    fresh.generate_fittings(fresh.combined_ligand_conc_df)
    return fresh.fittings["simulation"]


def assert_round_trip(original, loaded, fitted=False):
    assert loaded.cycle_id == original.cycle_id
    assert loaded.smax_id == original.smax_id
    np.testing.assert_allclose(loaded.lig_conc_lst, original.lig_conc_lst)
    for phase in ("assoc", "disso"):
        for field in (f"time_{phase}_lst", f"{phase}_lst"):
            source = f"signal_{phase}_fit" if fitted and not field.startswith("time") else field
            for expected, actual in zip(getattr(original, source), getattr(loaded, field), strict=True):
                np.testing.assert_allclose(actual, expected, rtol=1e-12, atol=1e-12)


@pytest.mark.asyncio
async def test_octet_observations_and_saved_kinetics_round_trip(octet):
    [raw] = export_csv()
    fit = kg.PY_KINETICS.fittings["wt - imd"]
    assert raw["traces"] == list(range(1, 8))
    assert not raw["warnings"]
    assert_round_trip(fit, reload_csv(raw["path"]))
    frame = pd.read_csv(raw["path"])
    trace = frame[frame.Trace == 1]
    assert set(trace[DOSE]) == {0, 0.13}
    assert set(trace["Injection_concentration_micromolar"]) == {0.13}

    await kg.run_kinetics_fitting()
    predictions = fit.signal_assoc_fit[0].copy()
    await kg.run_steady_state_fitting()
    active = fit.active_fit_result
    [fitted] = export_csv("fitted", dataset="wt - imd")
    assert fit.active_fit_result == active
    loaded = reload_csv(fitted["path"])
    np.testing.assert_allclose(loaded.assoc_lst[0], predictions, atol=1e-12)
    saved = kg.family_view(kg.PY_KINETICS, "kinetics").fittings["wt - imd"]
    assert_round_trip(saved, loaded, fitted=True)


def test_repeated_doses_and_multiple_capacity_groups_round_trip(octet):
    for i, row in enumerate(octet):
        row["Smax_ID"] = 5 if i < 4 else 7
        row["[Analyte] (μM)"] = 0.01
    kg.initiate_fitting_datasets(octet)
    [record] = export_csv()
    loaded = reload_csv(record["path"])
    assert loaded.smax_id == [0] * 4 + [1] * 4
    assert_round_trip(kg.PY_KINETICS.fittings["wt - imd"], loaded)


@pytest.mark.asyncio
async def test_single_cycle_mcp_export_and_reimport():
    async with Client(mcp) as client:

        async def call(name, **args):
            response = await client.call_tool(name, args)
            assert not response.is_error, response.content
            return response.structured_content["result"]

        await call("import_binding_data", paths=str(DATA / "single_cycle_kingenie.csv"), exp_name="original")
        await call("initiate_fitting_datasets")
        fit = kg.PY_KINETICS.fittings["simulation"]
        [record] = await call("export_kingenie_surface_csv")
        assert set(pd.read_csv(record["path"])["Cycle"]) == set(range(1, 9))
        await call("delete_experiment", experiment_ids="original")
        await call("import_binding_data", paths=record["path"], exp_name="round trip")
        await call("initiate_fitting_datasets")
        assert_round_trip(fit, kg.PY_KINETICS.fittings["simulation"])


def test_omitted_injection_splits_linked_traces_without_fabricating_history():
    kg.import_binding_data(str(DATA / "single_cycle_kingenie.csv"))
    rows = kg.obtain_sample_info_table()
    rows[3]["Select"] = False
    kg.initiate_fitting_datasets(rows)
    first, second = export_csv()
    assert first["traces"] == [1, 2, 3]
    assert second["traces"] == [4, 5, 6, 7]
    assert not first["warnings"]
    assert "starting occupancy" in second["warnings"][0]
    doses = reload_csv(first["path"]).lig_conc_lst + reload_csv(second["path"]).lig_conc_lst
    np.testing.assert_allclose(doses, [r["[Analyte] (μM)"] for r in rows if r["Select"]])


@pytest.mark.parametrize("use_all", [True, False])
@pytest.mark.asyncio
async def test_carterra_refit_with_recorded_phase_timing(use_all):
    folder = DATA / "carterra_single_cycle"
    kg.import_binding_data(
        str(folder / "carterra_rows.csv"),
        info_sheet=str(folder / "Example Data Info Sheet - Carterra.xlsx"),
        single_cycle=True,
    )
    kg.align_association()
    rows = kg.obtain_sample_info_table()
    if use_all:
        for row in rows:
            row["Select"] = True
    kg.initiate_fitting_datasets(rows)
    [record] = export_csv()
    await kg.run_kinetics_fitting(linked_smax=True)
    original = kg.PY_KINETICS.fittings["AE.A244"]

    # Use only public PyKinGenie APIs and the recorded options in the CSV.
    loaded = reload_csv(record["path"])
    options = json.loads(pd.read_csv(record["path"], nrows=1).at[0, "KineticsFitter_options"])
    restored = pykingenie.KineticsFitter(
        loaded.time_assoc_lst,
        loaded.assoc_lst,
        loaded.lig_conc_lst,
        loaded.time_disso_lst,
        loaded.disso_lst,
        smax_id=loaded.smax_id,
        name_lst=loaded.names,
        cycle_id=loaded.cycle_id,
        **options,
    )
    restored.get_steady_state()
    fresh = pykingenie.KineticsAnalyzer()
    fresh.add_fitting(restored, "AE.A244")
    fresh.submit_kinetics_fitting(shared_smax=True)
    assert restored.initial_state_traces == original.initial_state_traces
    np.testing.assert_allclose(restored.params, original.params, rtol=1e-5, atol=1e-10)


def test_multiple_datasets_get_distinct_safe_files(octet):
    name = "../../other"
    kg.initiate_fitting_datasets(octet + [dict(row, SampleID=name) for row in octet])
    records = export_csv()
    assert {r["dataset"] for r in records} == {"wt - imd", name}
    [again] = export_csv(dataset=name)
    paths = {Path(r["path"]) for r in [*records, again]}
    assert len(paths) == 3
    assert all(path.is_file() and path.parent == Path(kg.DATA_DIR).resolve() for path in paths)


@pytest.mark.asyncio
async def test_incomplete_predictions_cannot_be_read_as_complete_injections(octet):
    with pytest.raises(ToolError, match="run_kinetics_fitting"):
        export_csv("fit")
    with pytest.raises(ToolError, match="Unknown fitting dataset"):
        export_csv(dataset="missing")
    await kg.run_kinetics_fitting(fitting_region="association")
    with pytest.raises(ToolError, match="both association and dissociation"):
        export_csv("fit")
    assert not list(Path(kg.DATA_DIR).glob("*.csv"))
