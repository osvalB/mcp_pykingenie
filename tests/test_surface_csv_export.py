"""Read exported CSVs with a fresh PyKinGenie analyzer and through MCP."""

from pathlib import Path

import numpy as np
import pandas as pd
import pykingenie
import pytest
from mcp import Client
from mcp.server.mcpserver.exceptions import ToolError

from mcp_pykingenie.mcp import mcp
from mcp_pykingenie.tools import _pykingenie as kg
from mcp_pykingenie.tools import check_kinetics_fit_rmse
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
    [restored] = fresh.fittings.values()
    return restored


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
        assert_round_trip(fit, kg.PY_KINETICS.fittings[Path(record["path"]).stem])


def test_explicit_split_series_exports_omitted_injection_without_fabricating_history():
    kg.import_binding_data(str(DATA / "single_cycle_kingenie.csv"))
    rows = kg.obtain_sample_info_table()
    rows[3]["Select"] = False
    kg.initiate_fitting_datasets(rows)
    first, second = export_csv(split_series=True)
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

    restored = pykingenie.read_surface_fitter(record["path"])
    assert restored.sample_id == "AE.A244"
    fresh = pykingenie.KineticsAnalyzer()
    fresh.add_fitting(restored, "AE.A244")
    fresh.submit_kinetics_fitting(shared_smax=True)
    assert restored.initial_state_traces == original.initial_state_traces
    assert restored.cycle_baselines == original.cycle_baselines
    np.testing.assert_array_equal(restored.params, original.params)


@pytest.mark.asyncio
async def test_cycle_baseline_survives_csv_without_the_final_wash():
    folder = DATA / "carterra_single_cycle"
    kg.import_binding_data(
        str(folder / "carterra_rows.csv"),
        info_sheet=str(folder / "Example Data Info Sheet - Carterra.xlsx"),
        single_cycle=True,
        exp_name="original",
    )
    kg.align_association()
    rows = kg.obtain_sample_info_table()
    for row in rows:
        row["Select"] = True
    rows[-1]["Select"] = False
    kg.initiate_fitting_datasets(rows)
    original = kg.PY_KINETICS.fittings["AE.A244"]
    assert not any(original.dissociation_baselines)
    assert all(recorded for _, recorded in original.cycle_baselines)
    await kg.run_kinetics_fitting(linked_smax=True)
    diagnostics = check_kinetics_fit_rmse()
    assert len(diagnostics[0]["Traces"]) == 2 * (len(rows) - 1)
    [record] = export_csv()
    kg.delete_experiment("original")
    kg.import_binding_data(record["path"], exp_name="restored")
    kg.initiate_fitting_datasets()
    restored = kg.PY_KINETICS.fittings["AE.A244"]
    assert restored.cycle_baselines == original.cycle_baselines
    assert restored.dissociation_baselines == original.dissociation_baselines
    await kg.run_kinetics_fitting(linked_smax=True)
    assert check_kinetics_fit_rmse() == diagnostics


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


@pytest.mark.asyncio
async def test_default_csv_reloads_one_joint_fit_with_saved_trim_and_restarts():
    kg.import_binding_data(str(DATA / "single_cycle_kingenie.csv"), exp_name="original")
    rows = kg.obtain_sample_info_table()
    for row in rows:
        row["SampleID"] = "001"
    rows[3]["Select"] = False
    kg.initiate_fitting_datasets(rows, trim_time=0.25)
    await kg.run_kinetics_fitting()
    before = kg.PY_KINETICS.fittings["001"]
    [record] = export_csv()
    assert record["traces"] == list(range(1, 8))
    kg.delete_experiment("original")
    kg.import_binding_data(record["path"], exp_name="restored")
    kg.initiate_fitting_datasets()
    await kg.run_kinetics_fitting()
    after = kg.PY_KINETICS.fittings["001"]
    assert after.trim_time == before.trim_time == 0.25
    assert after.initial_state_traces == before.initial_state_traces == (3,)
    assert before.params is not None
    np.testing.assert_array_equal(after.params, before.params)
    for field in ("signal_assoc_fit", "signal_disso_fit"):
        for left, right in zip(getattr(before, field), getattr(after, field), strict=True):
            np.testing.assert_array_equal(left, right)
    kg.initiate_fitting_datasets(trim_time=0)
    assert kg.PY_KINETICS.fittings["001"].trim_time == 0


def test_failed_batch_leaves_no_partial_csv_files(octet, monkeypatch):
    from mcp_pykingenie.tools import _surface_csv

    kg.initiate_fitting_datasets(octet + [dict(row, SampleID="second") for row in octet])
    [previous] = export_csv(dataset="second")
    original = _surface_csv.write_surface_csv
    written = []

    def fail_second(table, stream):
        written.append(stream.name)
        if len(written) == 2:
            raise OSError("write interrupted")
        original(table, stream)

    monkeypatch.setattr(_surface_csv, "write_surface_csv", fail_second)
    with pytest.raises(OSError, match="write interrupted"):
        export_csv()
    assert len(written) == 2
    assert all(not Path(path).exists() for path in written)
    assert Path(previous["path"]).is_file()


def test_export_requires_a_valid_type_and_prepared_measurements():
    with pytest.raises(ToolError, match="export_type"):
        export_csv("summary")
    with pytest.raises(ToolError, match="initiate_fitting_datasets"):
        export_csv()
    assert not list(Path(kg.DATA_DIR).glob("*.csv"))
