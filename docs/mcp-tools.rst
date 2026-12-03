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
   import as NaN with a warning and can be set later in the
   ``obtain_sample_info_table`` table.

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
     - Remove loaded experiments by name or 1-based index, e.g. after a wrong import. Existing fitting datasets are cleared.
   * - ``list_experiment_properties``
     - Get a property, such as ``sensor_names``, across experiments.
   * - ``list_experiment_attributes``
     - List all attributes of a single experiment.
   * - ``obtain_sample_info_table``
     - Get analyte concentration and sensor metadata as JSON, including the experiment each row belongs to.

Data Processing
---------------

.. list-table::
   :header-rows: 1

   * - Tool
     - Description
   * - ``align_association``
     - Align the association phase of sensors.
   * - ``align_dissociation``
     - Align the dissociation phase of sensors.
   * - ``inter_step_correction``
     - Shift each selected association trace to match the start of dissociation using the mean of ``npoints`` samples on each side of the transition (default 2).
   * - ``subtract_reference``
     - Subtract a reference sensor from other sensors.
   * - ``subtract_experiment``
     - Subtract one surface-based experiment from another sensor by sensor.
   * - ``subtract_sensor_columns``
     - Subtract paired sensor columns within one surface-based experiment.
   * - ``align_and_subtract``
     - Align and subtract a reference sensor in one step.
   * - ``average_sensors``
     - Average selected sensors and add the averaged traces to the experiment.
   * - ``delete_sensors``
     - Delete selected sensor traces from an experiment.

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

Fitting
-------

.. list-table::
   :header-rows: 1

   * - Tool
     - Description
   * - ``initiate_fitting_datasets``
     - Generate fitting datasets from a sample info JSON table. The table is checked row by row before the existing fits are reset; unselected rows and zero-concentration references are left out. ``trim_time`` leaves the first seconds of each association and dissociation out of the kinetic fits (e.g. the SPR bulk spike).
   * - ``check_inter_step_correction``
     - Check the last measured association point and first measured dissociation point of each trace. A dataset warns if any jump exceeds both the relative cutoff (``threshold=0.05``) and the local noise cutoff (``noise_multiplier=3``). See :ref:`inter-step jump check <inter-step-jump-check>`.
   * - ``run_steady_state_fitting``
     - Run steady-state fitting as an alternative to kinetic fitting, keeping existing kinetic results. Supports ``one_to_one`` and ``two_to_one``.
   * - ``run_kinetics_fitting``
     - Run kinetic fitting as an alternative to standalone steady-state fitting, keeping existing steady-state results. The tool handles PyKinGenie's required starting values internally. ``one_to_one`` supports ``association_dissociation``, ``association``, and ``dissociation``; ``one_to_one_mtl``, ``one_to_one_if``, ``two_to_one``, ``two_to_one_heterogeneous_ligand`` and ``bivalent_analyte`` support only ``association_dissociation``. ``fit_signal_ratio`` lets ``one_to_one_if`` fit a separate signal for the induced complex; ``compute_k_obs=False`` skips the per-curve observed rates of ``one_to_one`` for a faster fit.
   * - ``check_kinetics_fit_rmse``
     - Skip low-signal phases and report which curves warn or fail based on normalised RMSE. See :ref:`kinetic fit RMSE <kinetic-fit-rmse>`.
   * - ``calc_leave_one_out_errors``
     - Calculate leave-one-out errors for fitted kinetic parameters. Run after ``run_kinetics_fitting``.
   * - ``get_leave_one_out_results``
     - Retrieve the leave-one-out mean and standard deviation for fitted thermodynamic parameters.
   * - ``get_kinetics_fitting_results``
     - Retrieve fitting results, including ``Kd``, ``k_off``, ``Smax``, and derived ``k_on``.
   * - ``get_fitting_parameters``
     - Retrieve kinetic and steady-state fitted parameters, labeled by fit type and dataset. Returns an empty list before fitting.
   * - ``get_correlation_matrices``
     - Retrieve the correlation matrix of the fitted parameters for each fitting dataset, for the latest ``kinetics`` (default) or ``steady_state`` fit. Correlations near ±1 mean two parameters trade off and cannot be determined separately.
   * - ``create_export_df``
     - Export raw or fitted association/dissociation trace points from generated fitting datasets as JSON records.
   * - ``get_export_availability``
     - Report whether fitting datasets, fitted kinetic curves, and fitted steady-state curves are available.
   * - ``get_export_data``
     - Return ``datasets``, ``kinetic-curves``, or ``steady-state-curves`` as records, without running a fit.

.. _inter-step-jump-check:

Inter-step jump check
^^^^^^^^^^^^^^^^^^^^^

First align association and run ``initiate_fitting_datasets``. Call
``check_inter_step_correction`` to see the endpoint values, absolute and
relative jump, estimated local noise, and flag for each trace. The noise is
estimated from samples within ``noise_window_seconds`` (20 by default) on each
side. Points used to estimate the correction are excluded from the noise
windows. To use the relative cutoff alone, set ``noise_multiplier`` to null.
A jump above the relative cutoff is ``not_evaluated`` when there are too few
nearby points to estimate the required noise cutoff.

After running ``inter_step_correction``, regenerate the fitting datasets and
call ``check_inter_step_correction`` with the same ``correction_npoints`` as
the correction tool's ``npoints`` (2 by default). Select traces processed with
the same correction settings. The check uses the measured endpoints even if
``trim_time`` was set for fitting.

.. _kinetic-fit-rmse:

Kinetic fit RMSE
^^^^^^^^^^^^^^^^

Run ``check_kinetics_fit_rmse`` after ``run_kinetics_fitting``. Each result
includes the concentration, fitted phase, number of fitted time points, RMSE
in signal units, response span, and normalised RMSE as a percentage. Trimmed
points and points outside a dissociation fitting limit do not contribute to
the RMSE. A phase that was never fitted is omitted.

Both phases use the same measured association span. The baseline is the median
of the first three association measurements, before trimming. The span is
the 95th percentile of the absolute difference from that baseline among the
retained association measurements. Normalised RMSE is ``100 × RMSE / span``.
Use ``min_response`` in signal units to exclude responses whose span is at
or below an assay-specific floor. The tool still returns raw RMSE when a
response is too weak or the span is unavailable.

The signal-to-noise ratio is the association response span divided by the
phase's estimated noise. Noise is the normal-scaled median absolute deviation
of successive fitted residual differences, divided by the square root of two.
If the ratio falls below ``min_signal_to_noise`` (20 by default), the phase is
``low_signal`` and the percentage check is skipped. At least four fitted
points are required for the noise estimate. A phase with zero estimated
noise and a positive span above the minimum remains eligible.

Eligible phases pass below 5%, warn from 5% through 10%, and fail above 10%.
These thresholds can be set with ``threshold_percent`` and
``fail_threshold_percent``. The ``Flagged curves`` list identifies each
affected trace once and includes the flags and nRMSE values for the phases
that triggered it.

A dataset fails if any phase fails and otherwise warns if any phase warns.
It passes when its evaluated phases all pass and any remaining phases
have low signal. A dataset with only low-signal phases is ``not_evaluated``.
Use the residual plot to see where an elevated RMSE comes from.

Simulation calibration
""""""""""""""""""""""

The earlier percentage-only warning calibration used 300 simulated 1:1 datasets. Each
contained six concentrations from 0.05 to 1.6 µM, sampled every 2 s with a 120 s association
and a 240 s dissociation. Fits shared one maximum response and trimmed the
first 4 s of each phase. The simulations varied the kinetic parameters,
capacity, measurement noise (0.001 to 0.004 nm standard deviation), and
lag-one noise correlation (0 to 0.6). The check used a 0.02 nm response floor.

The 95th percentile of the highest phase score per dataset was 3.197%.
Rounding up to the next half percentage point gave a 3.5% cutoff for that
calibration. Selecting the cutoff at the dataset level accounts for the
fact that any trace or phase can trigger a warning.

The cutoff was then evaluated on 300 fresh datasets per condition.

.. list-table::
   :header-rows: 1

   * - Simulated condition
     - Datasets that passed
     - Datasets that warned
   * - Matched 1:1 model
     - 294
     - 6
   * - One trace with dissociation drift ending at 15–30% of its response
     - 0
     - 300
   * - Two binding populations fitted with a 1:1 model
     - 0
     - 300
   * - One trace with dissociation drift ending at 3–8% of its response
     - 148
     - 152
   * - Matched 1:1 model with higher noise (0.004 to 0.008 nm)
     - 152
     - 148

Repeat the calibration from the repository root with
``MCP_PYKINGENIE_SKIP_USER_DATA_INIT=1 python examples/calibrate_fit_rmse.py``.
