import os
from datetime import datetime

from .paths import get_example_data_root, get_user_data_root

SKIP_USER_DATA_INIT = os.environ.get("MCP_PYKINGENIE_SKIP_USER_DATA_INIT") == "1"

# Define the paths to the project data directories.
DATA_DIR_NO_DATE = str(get_user_data_root())
EXAMPLE_DATA_DIR = str(get_example_data_root())

# Create the base data directory if it doesn't exist.
if not SKIP_USER_DATA_INIT:
    os.makedirs(DATA_DIR_NO_DATE, exist_ok=True)

# Create a dated output directory.
today = datetime.today().strftime("%Y-%m-%d")
DATA_DIR = os.path.join(DATA_DIR_NO_DATE, today)

if not SKIP_USER_DATA_INIT:
    os.makedirs(DATA_DIR, exist_ok=True)


def build_server_instructions(data_dir: str) -> str:
    """Return MCP server instructions including the active output folder."""
    return (
        "This server provides tools for analysing surface-based binding kinetics "
        "data only.\n"
        "You can import Octet and Gator BLI experiments, Biacore .blr files, SPR "
        "text exports, Carterra CSVs and generic steps/traces files "
        "(import_binding_data detects the format), align sensorgrams, subtract "
        "reference sensors, prepare fitting datasets, run either steady-state or "
        "kinetic fits, and plot results.\n"
        "Use structured=true when initiating datasets and submitting fits. Preview "
        "prefit eligibility with the requested steady_state_model and fit_sigma. "
        "Explain blocked datasets and excluded curves. Proceed with eligible fits. "
        "Report dose-order warnings by Smax group. A warning alone permits kinetic "
        "fitting. A failure in any group blocks kinetics. "
        "The prefit excluded_curves list applies only to steady-state fits. Report "
        "warn and not_evaluated equilibrium exclusions separately using the fit's "
        "exclusion_details. Use each submission's fitted_curves for actual counts. "
        "Single-cycle data support kinetics only. After a sensor edit, report which "
        "datasets were cleared. Keep unaffected results. To rebuild cleared samples, "
        "pass their exact SampleID names in datasets to initiate_fitting_datasets, "
        "reapplying custom sample_info, omitted injections and trim_time. Use the same "
        "datasets filter for fitting and uncertainty. Omitting it replaces the entire "
        "selection during preparation or runs a calculation on every prepared dataset.\n"
        "Report fit_status separately from postfit QC for each dataset. A converged "
        "fit can fail QC and remains inspectable. Investigate failures before interpreting "
        "parameters. For batch review use get_surface_qc_flags for one row per SampleID. "
        "Read overall_qc alongside fit_status. Before fitting, pass means eligible only. "
        "Use get_qc_results for current verdicts and reasons, requesting detail "
        "only as needed. Missing evidence (not_evaluated) and disabled checks never mean pass. "
        "Never relax thresholds, disable checks or use force=true without an explicit request.\n"
        "Single-cycle kinetic nRMSE uses total response relative to the cycle baseline. "
        "Incremental association nRMSE is diagnostic only.\n"
        "To change thresholds on a disabled stage, include enabled=true in the same update_qc_config call "
        "only if the user requests reactivation.\n"
        "For a quick review, report existing evidence. For kinetic robustness use "
        "calc_leave_one_out_errors with structured=true. For full uncertainty run "
        "calc_rss_errors even if LOO is skipped, inapplicable or fails. With one fitted "
        "curve use RSS alone. Steady-state fits already include RSS profiles. Report "
        "each method's status and reason from its response, then the combined QC flag "
        "and contributing posterror.methods from get_qc_results. Report units and "
        "limitations alongside estimates.\n"
        "For QC history use get_qc_results(stage='all', detail='full'). Compare "
        "submission.qc_config and submission.postfit at fit time with each entry in "
        "posterror.snapshots (method, status, qc_config and combined posterror verdict) "
        "and the current postfit and posterror.flag. Changing thresholds can change "
        "a verdict without a new calculation or snapshot. Report failed retries "
        "separately. Follow retained_snapshot_id to the evidence still in use. "
        "When retained_omissions_only is true, report LOO coverage without quoting estimates. "
        "Snapshot IDs are local to a dataset and fit family. A new submission replaces "
        "that family's history. Rebuilding the dataset clears both families.\n"
        "To repeat a fit, export raw data with export_kingenie_surface_csv. Keep one "
        "file per dataset. When reloading, skip any preprocessing already applied, "
        "omit trim_time to reuse the saved trim and apply the original fit settings. "
        "For bivalent fits, report the derived C50 for first-arm binding and each "
        "Rmax row's derived C50_surface including surface avidity. Both parameter "
        "tools return these midpoints in µM by default.\n"
        "Before quoting 95% RSS intervals, check endpoint statuses, 95% CI regions "
        "and Region error in get_rss_results. Report disconnected regions separately "
        "with units and explain that gaps are unsupported. Report any region error "
        "and avoid claiming continuous support from the outer limits. Preserve the "
        "PyKinGenie QC verdict and reasons.\n"
        f"Plots and generated files for this session are saved in: {data_dir}"
    )


SERVER_INSTRUCTIONS = build_server_instructions(DATA_DIR)
