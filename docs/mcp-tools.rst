MCP Tools Reference
===================

``mcp_pykingenie`` exposes the following tools to your AI assistant. These
tools are intended only for surface-based binding data: Octet and Gator BLI
experiments, Biacore result files, SPR text exports, Carterra CSV exports and
generic steps/traces tables.

Data Import
-----------

Import tools accept absolute paths, or paths relative to the active MCP data
directory shown by ``print_data_dir``. Imported experiments are kept in memory
for the current MCP session and can be checked with ``list_experiment_names``.

.. list-table::
   :header-rows: 1

   * - Tool
     - Description
   * - ``detect_data_format``
     - Report the format of each file (or of each file in a folder) without importing it.
   * - ``import_binding_data``
     - Import one experiment of any supported format, detected from file content: Octet, Gator, Biacore ``.blr``, paired-column SPR text, Carterra CSV, generic steps + traces files, KinGenie CSV.
   * - ``read_info_sheet``
     - Read an info sheet (``.xlsx``, CSV or TSV) with SPR timing and concentrations.
   * - ``load_octet_example``
     - Load the bundled Octet BLI example dataset.
   * - ``import_octet_experiment``
     - Import an Octet experiment from a folder of ``.frd`` sensor files and sample plate metadata.
   * - ``import_gator_experiment``
     - Import a Gator experiment from a folder or ``.zip`` file containing channel CSV files, ``Setting.ini``, and ``ExperimentStep.ini``.
   * - ``import_kingenie_surface_csv``
     - Import a KinGenie surface-simulation CSV file with trace and concentration columns.

Import Notes
^^^^^^^^^^^^

``import_binding_data``
   Pass files and/or folders of one experiment; folders are reduced to their
   files of a known format. Octet, Gator, Biacore and KinGenie files carry their
   own timing and concentrations. SPR text and Carterra exports need
   ``association_start``/``association_end`` (seconds), ``concentrations`` (or,
   for Carterra, ``top_concentration`` and ``dilution_factor``) and
   ``sample_id``, or an ``info_sheet`` that supplies them. Set
   ``single_cycle=True`` for single-cycle kinetics. Missing concentrations
   appear as JSON ``null`` in ``obtain_sample_info_table``. Fill in known doses
   before fitting. Octet records with both concentration fields set to
   ``-1`` have a missing dose. Explicit zero remains a known zero dose.

``import_octet_experiment``
   Pass a folder path. The folder should contain the Octet ``.frd`` files and
   sample plate files exported by the Octet software. If the path is not
   absolute, it is resolved inside the active MCP data directory.

``import_gator_experiment``
   Pass either a folder path or a ``.zip`` archive. The input should include the
   assay channel CSV files plus ``Setting.ini`` and ``ExperimentStep.ini``. Zip
   archives are extracted into the active MCP data directory, then loaded from
   the extracted folder.

``import_kingenie_surface_csv``
   Pass a CSV file path. The file is expected to describe surface-based traces,
   with columns such as ``Time``, ``Signal``, ``Smax``, and
   ``Analyte_concentration_micromolar_constant``.

``load_octet_example``
   Loads the packaged example as ``Example Experiment``. This is useful for
   verifying that plotting, preprocessing, and fitting tools are working before
   importing your own data. Download the raw example files as
   :download:`octet_bli_example_data.zip
   <_static/downloads/octet_bli_example_data.zip>`.

File Utilities
--------------

.. list-table::
   :header-rows: 1

   * - Tool
     - Description
   * - ``print_data_dir``
     - Print the current output data directory path.
   * - ``list_files_in_folder``
     - List all files in a specified folder.

Experiment Inspection
---------------------

.. list-table::
   :header-rows: 1

   * - Tool
     - Description
   * - ``list_experiment_names``
     - List all loaded experiment names.
   * - ``delete_experiment``
     - Remove loaded experiments by name or 1-based index. Only datasets that use a removed experiment are cleared.
   * - ``list_experiment_properties``
     - Get a property, such as ``sensor_names``, across experiments.
   * - ``list_experiment_attributes``
     - List all attributes of a single experiment.
   * - ``obtain_sample_info_table``
     - Get analyte concentration and sensor metadata as JSON, including the experiment each row belongs to.

Data Processing
---------------

Experiment and reference sensor selectors match exact names first.
Positions start at 1. Zero and negative positions cannot select a sensor
or experiment from the end of the list.

Editing or deleting a sensor clears each fitting dataset that uses it, including
both fit types, uncertainty estimates and QC results. This includes joint fits
across experiments and sensors linked by explicit single-cycle injection history.
Replacing an experiment clears fits that used its original sensors. Adding a
copy or an average preserves the existing fits.

If a stale fit prevents PyKinGenie from refreshing a previously requested
combined kinetic table after an edit, the server clears the table so it
cannot show deleted results. The response identifies the affected datasets
and the stale fit. Other fits and their QC history remain available.

Select each physical measurement only once within a ``SampleID``. The
server identifies it by experiment, sensor and acquisition step. Changing
the dose, ``Smax_ID`` or ``Cycle_ID`` still refers to the same measurement.
Distinct injections and replicates can share a dose. You can also reuse
a measurement in a different dataset. To exclude an injection, change
``Select`` on the original row. An excluded copy in a selected cycle can
make the model interpret the same injection as an earlier dose. The server
rejects both duplicate selections and conflicting selections before any
results change. The error identifies both input rows, the dataset,
experiment and sensor.

When editing the sample table, give each row one concentration column
named ``[Analyte] (unit)``. Replace ``unit`` with ``M``, ``mM``, ``μM``, ``µM``,
``uM``, ``nM`` or ``pM``. Units are case sensitive and may differ between
rows. For example, 130 in ``[Analyte] (nM)`` becomes 0.13 μM. The
preparation message lists the source unit, conversion factor and number
of input rows rescaled for each sample, including excluded injections.
The three spellings of micromolar require no rescaling. Missing, ambiguous
or unsupported units on a required row stop preparation and preserve existing fits.

By default the saved CSV trim applies, or zero for new data. Set ``trim_time``
to a finite, nonnegative number of seconds to override it. Zero keeps
all points. A boolean, negative value, NaN or infinity stops preparation before
any existing fits or uncertainty results are replaced.

To omit an injection from a single-cycle fit, keep its row in the sample table
and set ``Select`` to false. This preserves the injection order while excluding
its measured signals from the fit. Every injection in a selected cycle needs
a finite, nonnegative concentration, including the first injection and any
linked by ``Cycle_ID`` across sensors. Use zero only for a known zero dose.

Keep ``SampleID`` on every injection, including excluded rows and zero-dose
references. When rebuilding specific samples, the server also checks
unidentified rows that could belong to a requested cycle. If the
recorded series uses explicit ``Cycle_ID`` values, keep those identifiers
on its excluded rows too. A missing or blank identifier could hide the
first dose or reference and change the starting occupancy. Preparation
stops and identifies the row so you can correct it without losing existing
results. You can still omit ``Cycle_ID`` throughout a series to let
PyKinGenie identify the cycle from the recorded steps.

For every injection in a selected cycle, ``Experiment`` must name a loaded
experiment. Omit the field only if the server can identify the experiment
unambiguously. A blank, null or unknown name on an excluded row could hide
a previous injection and make the fit assume an empty start. The server
rejects these names before replacing any fits. Correct the reported row
and retry preparation. Unrelated cycles do not block preparation.

Excluded injections in a selected cycle must identify a recorded sensor
and association step, even when signal readings are missing. This includes
zero-dose references. Use nonnegative integers for ``Analyte_location``
and ``Loading_location`` and a positive integer for ``Replicate``. When
PyKinGenie omits an entire column, its default is 0 for either location
and 1 for the replicate. A value missing from an individual row or a
combination that cannot locate a step stops preparation and preserves
previous results.

.. list-table::
   :header-rows: 1

   * - Tool
     - Description
   * - ``align_association``
     - Align the association phase of sensors.
   * - ``align_dissociation``
     - Align the dissociation phase of sensors.
   * - ``subtract_reference``
     - Subtract a reference sensor from other sensors.
   * - ``subtract_experiment``
     - Subtract paired sensors or one common reference. Set ``interpolate_baselines=false`` to require matching baseline times.
   * - ``subtract_sensor_columns``
     - Subtract paired sensor columns within one surface-based experiment.
   * - ``inter_step_correction``
     - Align the association and dissociation endpoints over the requested number of points.
   * - ``average_sensors``
     - Average sensors with matching samples and ligand densities. At each injection, doses must agree or all be missing.
   * - ``delete_sensors``
     - Delete selected sensor traces from an experiment.

Reference sensors and baseline timing
^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^

For buffer references with unset concentrations, use ``average_sensors``
and pass the resulting sensor name to ``subtract_reference``. The mean
retains a missing dose wherever every selected sensor lacks a dose.
Mixing a missing dose with a known value, including zero, stops averaging.

``subtract_experiment`` first checks whether all steps match. If necessary,
it compares the interaction steps and their preceding baselines using
elapsed times. By default, ``interpolate_baselines=true`` allows linear
interpolation when paired baselines have the same number of readings
and timing differences stay within 10% of the smaller median sampling
interval. For example, a 0.2 s interval allows up to 0.02 s of jitter.
Overlap and gap checks still apply. Set the option to ``false`` to require
baseline times to match within 1e-8 s. The same option applies to the
compatibility check and the subtraction. Other phases retain their usual
timing rules. Incompatible experiments leave the target and its fits intact.

XY Plotting
-----------

These tools use the XY plotting helpers of
``pykingenie.utils.plotting_xy``. They save the image in the format set with
``update_xy_plot_config`` (``png`` by default; ``jpeg``, ``webp``, ``svg`` and
``pdf`` are also supported) and, with ``save_html=True``, a standalone
interactive HTML file. The earlier versions of these tools, based on the
PyKinGenie Plotly helpers, are kept commented out in
``mcp_pykingenie/tools/_plotting_legacy.py``.

.. list-table::
   :header-rows: 1

   * - Tool
     - Description
   * - ``plot_sample_plate_info``
     - Plot the sample plate layout for an experiment.
   * - ``get_legends_table``
     - Get the sensor legend DataFrame used by trace plots.
   * - ``plot_traces_with_all_steps``
     - Plot all BLI steps, one panel per experiment. Accepts the table from ``get_legends_table``.
   * - ``plot_kinetic_traces``
     - Plot association and dissociation traces from fitting datasets, with fitted curves when available.
   * - ``plot_steady_state``
     - Plot steady-state binding data, with fitted curves when available.
   * - ``plot_kinetics_residuals``
     - Plot the kinetics fitting residuals (observed minus fitted) over time. Requires ``run_kinetics_fitting``.
   * - ``plot_steady_state_residuals``
     - Plot the steady-state fitting residuals (observed minus fitted) against ligand concentration. Requires ``run_steady_state_fitting``.

XY Plot Settings
^^^^^^^^^^^^^^^^

All XY plots share one instance of each PyKinGenie configuration dataclass.
The update tools change only the parameters that are provided, so settings
build up across calls until ``reset_xy_plot_configs`` is used. Fields left
unset keep the defaults of each plot, such as its size or axis labels. Range
and bounds fields are cleared by passing an empty list.

.. list-table::
   :header-rows: 1

   * - Tool
     - Description
   * - ``update_xy_plot_config``
     - Plot size in pixels, image format, font size, title, initial x/y ranges, and the concentration palette (``viridis`` or ``blues``) of the kinetics plots (``PlotConfig``).
   * - ``update_xy_axis_config``
     - Grid lines, ticks, line widths, labels, scales, axis reversal, and navigation bounds (``AxisConfig``).
   * - ``update_xy_layout_config``
     - Columns or stacked panels, spacing, shared axes, subplot titles, and splitting by Smax ID (``LayoutConfig``).
   * - ``update_xy_legend_config``
     - Legend visibility, position, columns, title, font size, and interactions (``LegendConfig``).
   * - ``update_xy_trace_config``
     - Markers, lines, opacity, fitted curves, smoothing, and sampling (``TraceConfig``).
   * - ``get_xy_plot_configs``
     - Show the current XY plot settings.
   * - ``reset_xy_plot_configs``
     - Restore all XY plot settings to the defaults.

Quality control
---------------

See :doc:`surface-qc` for the workflow, examples and response formats.
The three stages are ``prefit``, ``postfit`` and ``posterror``.

.. list-table::
   :header-rows: 1

   * - Tool
     - Description
   * - ``get_qc_config``
     - Show the stages, settings, defaults, field descriptions and units.
   * - ``update_qc_config``
     - Change fields or toggle a stage on the current analyzer.
   * - ``reset_qc_config``
     - Restore PyKinGenie defaults for a single stage or all stages.
   * - ``get_surface_qc_flags``
     - Return a ``summary`` row per SampleID for ``kinetics`` or ``steady_state``. Set ``return_details=true`` for individual flags. See :ref:`sample-qc-flags`.
   * - ``get_qc_results``
     - Review eligibility, fit outcomes and uncertainty by stage, dataset and fit family. Supports summary, parameter, curve and full detail.
   * - ``calc_rss_errors``
     - Calculate kinetic 95% profile-RSS intervals and report combined post-error QC.
   * - ``get_rss_results``
     - Read saved intervals, confidence regions, endpoint statuses, failure reasons and retry factors.
   * - ``check_kinetics_fit_rmse``
     - Inspect phase errors, normalisation responses and flagged traces. Single-cycle association rows also report :ref:`incremental nRMSE <kinetic-nrmse>`.
   * - ``check_inter_step_correction``
     - Inspect jumps between measured phases independently of fit QC. For corrected traces pass the same ``correction_npoints`` used for correction.

Fitting
-------

Both fitting tools report the fit status and post-fit QC verdict for each
dataset, including ``pass``. A fit can converge with a ``warn`` or ``fail``
verdict. The message includes the reasons, and the parameters remain
available. The verdict is ``disabled`` if post-fit QC is off and
``not_evaluated`` if it is on but no verdict is available. Generate datasets
with ``initiate_fitting_datasets`` before calling either tool.

Both fitting tools require a boolean for ``force``. Omit it or pass
``false`` to respect pre-fit QC. Pass ``true`` only when explicitly asked
to bypass pre-fit QC. Strings and numbers are rejected before submission.

For a 1:1 kinetic fit, PyKinGenie can also estimate observed association
rates (``k_obs``). If this calculation raises a warning, the message shows it
separately for the affected dataset. The fit status and post-fit QC verdict
stay unchanged. The structured response and saved submission keep these
warnings in the dataset's ``warnings`` list.

To rebuild specific samples after a sensor edit, pass their exact
``SampleID`` names in ``datasets`` to ``initiate_fitting_datasets``.
Use the same filter on ``run_kinetics_fitting`` or ``run_steady_state_fitting``
to refit only those samples. The structured preparation response lists
the newly generated samples under ``datasets`` and the other names under
``retained_datasets``. If a stale fit prevents a selective refit from
refreshing an existing combined kinetic table, the response still reports
each requested fit's outcome. The message identifies the stale dataset.
With ``structured=true``, the same warning appears in a top-level
``warnings`` list, separate from the QC verdicts. This field is omitted
when the refresh produces no warning. See :ref:`selective-regeneration`.

The uncertainty verdict combines the available leave-one-out (LOO) and
profile-RSS checks. Steady-state fitting calculates RSS intervals automatically.
A new kinetic fit shows ``not_evaluated`` until you run
``calc_leave_one_out_errors`` or ``calc_rss_errors``. If uncertainty QC is off,
the verdict is ``disabled``.

Both calculation tools require fitting datasets. Run
``initiate_fitting_datasets`` followed by ``run_kinetics_fitting``.
Omit ``datasets`` to select all datasets or provide at least one name.
An empty selection is an error. A selected dataset without a current
kinetic fit is reported as ``skipped``. Reading results is still allowed
when no datasets exist.

LOO and RSS can reactivate a saved kinetic fit after steady-state fitting.
If a Python caller has already requested PyKinGenie's combined kinetic
table, each batch refreshes it once across all active kinetic fits.
If PyKinGenie detects a stale fit during the refresh, the server warns
and keeps the previous table. Individual calculation outcomes remain available.
The LOO summary shows each refresh warning once at the end, after all
dataset verdicts. Structured LOO and RSS results also retain the warning
in each dataset's ``warnings`` list.

The fitting and LOO messages show the verdict for each dataset, including
``pass``, and identify the checks that contributed. A completed LOO calculation
can still fail QC. If LOO fails to run, a verdict may still be available
from saved RSS intervals. In structured results, read ``posterror.flag``
and ``posterror.reasons`` alongside the calculation status.

For disconnected RSS profiles, report the pairs in ``95% CI regions``
separately. Check ``Region error`` even when both endpoints resolved.
``get_rss_results`` includes ``rss_region_notes`` for these cases. The QC
summary also reports the ranges or any error missing from the native
reasons. These notes leave the QC verdict unchanged.
See :ref:`rss-confidence-regions`.

Use ``get_qc_results(stage="posterror", detail="full")`` to compare the
current verdict with ``posterror.snapshots``. Each kinetic LOO or RSS
calculation and each automatic steady-state RSS calculation saves its
status, QC settings, combined verdict, reasons, individual check verdicts
and contributing methods. Reading results or changing thresholds leaves
the snapshots unchanged. Skipped and inapplicable requests add no snapshot.

The ``snapshot_id`` counts calculations in order for each dataset and fit
family. Submitting a new fit starts a new history for that family.
``get_leave_one_out_results(detail="full")`` and ``get_rss_results()``
return only their own method's snapshots. If a failed retry keeps earlier
evidence, ``retained_snapshot_id`` identifies the calculation that produced
it. See :ref:`qc-history` for an example comparing thresholds and verdicts.

If the uncertainty classifier raises an error for one dataset, its verdict
is ``not_evaluated`` and ``posterror.reasons`` explains the error. Completed
calculations keep their status and results. The remaining datasets continue
normally. If LOO eligibility cannot be determined, only that dataset's
LOO calculation is skipped. The parameter reader also includes the reason
in ``QC.posterror_reasons`` when you request ``include_qc=true``.

If RSS profiling raises an error or returns no endpoint records,
``get_rss_results()`` reports the failed attempt in ``calculation`` with its
reason. When ``previous_evidence_retained`` is true, ``intervals`` still holds
the profile identified by ``calculation.retained_snapshot_id``. Current QC
uses those retained results. The failed attempt has its own snapshot.
If no earlier profile exists for this fit, ``intervals`` is empty.

An ``incomplete`` profile has endpoint records. It replaces the previous
profile, including when a limit could not be resolved. Inspect each
endpoint's status and reason before reporting limits.

If a leave-one-out retry returns without writing new estimates, the server
records a failed attempt. The latest usable results for that kinetic fit
still contribute to QC. Even after repeated failures,
``calculation.retained_snapshot_id`` points to the calculation that produced
those estimates. A fresh calculation that reproduces the same values
counts as a new success. Call
``get_leave_one_out_results(detail="full")`` to compare the retained
``summary`` and ``omissions`` with the latest ``calculation``. Its
``previous_evidence_retained`` flag indicates whether earlier results were
kept. When available, ``calculation.retry_omissions`` lists the individual
refits from the failed attempt.

If no attempt has produced usable estimates, QC uses the latest omission
records to assess coverage. If a retry raises an exception or returns no
records, ``calculation.retained_omissions_only`` is true when those earlier
diagnostics remain available. ``retained_snapshot_id`` identifies their
source. A later attempt with new omission records replaces that coverage.

PyKinGenie needs at least two usable refits to estimate a parameter.
When at least one parameter has an estimate, the new calculation replaces
the previous results even if uncertainty QC returns ``fail``.

Set ``structured=true`` on either fitting tool to see how many curves were
selected (``selected_curves``) and how many contributed measurements
(``fitted_curves``). Each completed fit lists omitted trace numbers in
``excluded_curves`` (starting at 1) and gives the reasons in ``exclusion_details``.
The message describes each steady-state exclusion once. The original
PyKinGenie warning remains available in the dataset's ``warnings`` list.
Blocked or failed attempts have a null fitted count. Read the same record
later under ``submission`` in ``get_qc_results``.

With ``initiate_fitting_datasets(structured=True)``, the server prepares the
selection and checks eligibility before replacing existing fits. If a
pre-fit check raises an exception, the error names the dataset and gives
the reason. All previous fits, QC records and uncertainty results remain
available. A ``blocked`` or ``disabled`` verdict still completes preparation.

Later, ``get_qc_results`` checks each dataset independently. If a pre-fit
check raises an exception, only that dataset reports ``not_evaluated``
for both ``prefit.kinetics`` and ``prefit.steady_state``. The explanation
appears under each fit type in ``prefit.reasons``. Other checks and saved
submission records remain available.

The pre-fit preview lists proposed steady-state exclusions. A forced fit
can override that recommendation. PyKinGenie's post-fit verdict is reported
separately and can be ``pass`` even when a trace was omitted.

If a classifier raises an exception or lacks fit bounds, the fitting tool
and ``get_qc_results`` report ``postfit.flag = "not_evaluated"`` with the
reason in ``postfit.reasons``. The fit parameters and other datasets remain
available. A genuine warning about fit quality still appears as ``warn``.

In ``get_qc_results``, ``submission.postfit`` preserves what the fitting
tool reported. ``submission.native_postfit`` preserves PyKinGenie's original
flag and reasons, including the ``warn`` it issues when unable to evaluate
QC. This field is null when PyKinGenie recorded no verdict. Later checks
can change ``postfit`` while both saved values stay unchanged.
With ``include_qc=true``,
``get_fitting_parameters`` includes the same reason in ``QC.postfit_reasons``.
Detailed reports include ``postfit.checks`` when the classifier returns
its component decisions. If the combined verdict is unavailable, review
the independent diagnostics that PyKinGenie could still evaluate. A failed
diagnostic has its own ``flag`` and ``reasons``, for example
``postfit.bounds.reasons``.

The structured response includes the applicable fit options in ``settings``.
For example, a joint 1:1 fit records ``fitting_region``, ``linked_smax``,
``compute_k_obs`` and ``trim_time`` in seconds. A dissociation-only fit
records the region and trim time. The latest submission for each dataset
and fit family retains these values, even for a blocked or failed attempt.

Call ``get_qc_results(detail="full")`` to inspect ``submission.settings`` and
``submission.qc_config``. The latter captures the enabled state and settings
of all three QC stages at submission time, including model-specific RSS
limits. Disabled stages have null settings. Later changes to thresholds
leave this record intact. Compare ``submission.postfit`` with ``postfit`` to
see how the verdict changed. Regenerating a dataset clears its saved records.

For ``two_to_one_heterogeneous_ligand`` kinetics, omit ``Kd1_values`` or
``Kd2_values`` (or pass ``null``) to let PyKinGenie initialize that grid.
Each explicit grid must be a nonempty list of finite, positive numbers in
µM. At least one pair must satisfy ``Kd1 < Kd2``
and ``Kd2 >= 10 * min(Kd1, lowest positive concentration / 10)`` for each
dataset to be fitted. The two lists need not have equal lengths.

When you supply just one grid, the server runs a preliminary 1:1 fit on
a copy of each eligible dataset using the requested ``linked_smax``.
PyKinGenie 1.1 starts the automatic Kd1 grid at 0.01 times the preliminary
Kd and ends the automatic Kd2 grid at 100 times that Kd. The server checks
the supplied candidates against these limits and the dose bound before
submitting the batch. With both grids automatic, PyKinGenie initializes
them during fitting without an extra validation fit.

Validation covers only the selected datasets that will be fitted, including
otherwise blocked datasets when ``force=true``. If a preliminary fit fails
or a grid has no feasible pair, the error identifies the dataset. The
whole request is rejected and previous fits, uncertainty results and QC
history stay available.

While a QC stage is disabled, ``update_qc_config`` rejects threshold
changes unless the same request includes ``enabled=true``. Re-enabling
starts from the PyKinGenie defaults and applies the supplied settings.
Updates to active stages can still omit ``enabled``.

.. list-table::
   :header-rows: 1

   * - Tool
     - Description
   * - ``initiate_fitting_datasets``
     - Generate datasets from selected positive-concentration traces. Set ``structured=true`` for an eligibility preview. ``trim_time`` excludes initial seconds from kinetic fitting.
   * - ``run_steady_state_fitting``
     - Run ``one_to_one``, ``two_to_one`` or ``two_to_one_heterogeneous_ligand`` with automatic post-fit checks and RSS profiles. Existing kinetic results remain available.
   * - ``run_kinetics_fitting``
     - Fit kinetics directly and retain existing steady-state results. ``one_to_one`` supports ``association_dissociation``, ``association``, and ``dissociation``; ``one_to_one_mtl``, ``one_to_one_if``, ``two_to_one``, ``two_to_one_heterogeneous_ligand`` and ``bivalent_analyte`` support only ``association_dissociation``. ``fit_signal_ratio`` lets ``one_to_one_if`` fit a separate signal for the induced complex; ``compute_k_obs=False`` skips the per-curve observed rates of ``one_to_one`` for a faster fit.
   * - ``calc_leave_one_out_errors``
     - Calculate leave-one-out errors for fitted kinetic parameters. Run after ``run_kinetics_fitting``.
   * - ``get_leave_one_out_results``
     - Read kinetic leave-one-out means and standard deviations. Request omissions for individual refits and failure reasons.
   * - ``get_kinetics_fitting_results``
     - Retrieve fitting results, including ``Kd``, ``k_off``, ``Smax``, and derived ``k_on``.
   * - ``get_fitting_parameters``
     - Retrieve parameters by dataset and family. Use ``include_qc=true`` for current quality flags.
   * - ``get_correlation_matrices``
     - Retrieve the correlation matrix of the fitted parameters for each fitting dataset, for the latest ``kinetics`` (default) or ``steady_state`` fit. Correlations near ±1 mean two parameters trade off and cannot be determined separately.
   * - ``create_export_df``
     - Export raw or fitted association/dissociation trace points from generated fitting datasets as JSON records.
   * - ``get_export_availability``
     - Report whether fitting datasets, fitted kinetic curves, and fitted steady-state curves are available.
   * - ``get_export_data``
     - Return ``datasets``, ``kinetic-curves``, or ``steady-state-curves`` as records, without running a fit.
   * - ``export_kingenie_surface_csv``
     - Save measured or fitted sensorgrams as CSV files for reimport with PyKinGenie.

Derived midpoints
-----------------

``get_fitting_parameters`` and ``get_kinetics_fitting_results`` include two
derived columns by default. ``C50 (derived) [µM]`` gives the concentration
at half site occupancy without surface avidity. For bivalent analytes,
``C50_surface (derived) [µM]`` includes avidity at the fitted ``Rmax`` on
that row. A shared capacity has one midpoint. Separate capacities each have
their own. Other models return null for the surface midpoint. Dissociation-only
fits return null for both. Pass ``include_midpoints=false`` to omit the columns.

Reloading exported sensorgrams
------------------------------

After generating fitting datasets, call ``export_kingenie_surface_csv`` with
``export_type="raw"`` for the prepared measurements. Use ``export_type="fit"``
after a kinetic fit that predicts both phases. Set ``dataset`` to export one
dataset by name. The tool returns the path and trace numbers for each new file.
By default, the export keeps all traces of a fitting dataset together in
one file. This preserves shared parameters across runs and linked series.
Use ``split_series=true`` only for readers that require a file per
uninterrupted series. Fitting those pieces independently can change the
parameter estimates.

To repeat a fit in a fresh session, pass each path separately to
``import_binding_data`` with a distinct experiment name. Then call
``initiate_fitting_datasets`` and use the original model and fit settings.
The measurements already include alignment and reference subtraction.
Do not repeat those steps. Leave ``trim_time`` unset to use the saved
trim. An explicit zero overrides it.

PyKinGenie also restores the file directly.

.. code-block:: python

   from pykingenie import KineticsAnalyzer, read_surface_fitter

   fit = read_surface_fitter(path)
   analysis = KineticsAnalyzer()
   analysis.add_fitting(fit, fit.sample_id)
   analysis.submit_kinetics_fitting()

Declared ``SampleID`` values survive file renaming, including leading zeros.
The batch loader fits matching IDs jointly, retaining separate clocks and
cycle boundaries. Missing IDs use the filename stem, with numbered suffixes
for collisions. A single legacy simulation keeps its ``simulation`` lookup.
Conflicting trims require a shared trim or separate sample IDs.

Keep the first-row ``KineticsFitter_options`` field. It restores timing,
occupancy restarts and QC baselines. For single-cycle data, PyKinGenie
preserves the original cycle reference for nRMSE even when the final
wash is excluded. After an omitted injection, the fitter
estimates the starting occupancy at the next retained reading.
``Analyte_concentration_micromolar_constant`` is zero during dissociation.
Use ``Injection_concentration_micromolar`` for the dose across both phases.
``Smax_ID`` identifies shared capacity groups.

The files omit excluded signals, instrument settings, fit parameters and
QC results. The JSON tools keep their existing
conventions. ``get_export_data`` labels both phases with the injected dose,
while ``create_export_df`` reports phase concentration and injected dose separately.
