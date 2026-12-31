Surface quality control
=======================

PyKinGenie 1.2.2 checks whether each dataset can support a fit, whether the
model describes the observations and how well the data constrain its
parameters. MCP reports those decisions separately. All three stages start
enabled.

Review one dataset
------------------

#. Prepare and select the traces. Call ``initiate_fitting_datasets`` with
   ``structured=true`` to preview eligibility. Pass the intended
   ``steady_state_model`` and ``fit_sigma``. The steady-state and kinetic
   decisions are independent. Single-cycle data support kinetic fits only.
#. Call ``run_kinetics_fitting`` or ``run_steady_state_fitting`` with
   ``structured=true``. Each submission checks eligibility again.
   Inspect ``fit_status``, ``reasons`` and any ``excluded_curves`` for each
   dataset. A blocked fit was skipped. A failed fit was attempted.
   A converged fit remains available even when its quality verdict is
   ``fail``. Investigate the reasons before interpreting its parameters.
#. For a quick assessment, request ``get_qc_results``. No calculation starts
   when you inspect results. A kinetic fit with no saved uncertainty
   estimates normally returns ``posterror.flag = "not_evaluated"``.
#. For kinetic robustness, call ``calc_leave_one_out_errors`` with
   ``structured=true``. The tool checks eligibility before refitting.
   For a full assessment, run ``calc_rss_errors`` even if LOO was skipped,
   was inapplicable or failed. With a single fitted curve, use RSS alone.
   Steady-state fits already include RSS profiles.
#. Report each method's ``status`` and any ``reason`` from its response.
   A skipped calculation may leave no saved record. A failed calculation
   leaves the fit and its post-fit verdict available.
#. Call ``get_qc_results(stage="posterror")`` for the relevant fit family.
   Report the combined verdict and the methods in ``posterror.methods``.
   Inspect ``posterror.checks`` for individual verdicts. For example, if
   LOO was skipped and RSS alone passed, report both outcomes and attribute
   the pass to RSS. Include limitations and units alongside estimates.

Run the packaged Octet example from a project checkout with
``uv run python examples/surface_qc.py``. The
:download:`example script <../examples/surface_qc.py>` uses the same MCP
tools as an assistant, including reference subtraction and the pre-fit check.

.. _sample-qc-flags:

Review a batch by SampleID
--------------------------

Call ``get_surface_qc_flags`` after preparing the datasets. The ``summary``
list has one row per SampleID, combining its concentrations, replicates
and Smax groups. The default ``kind`` is ``kinetics``. Pass
``kind="steady_state"`` for the other family. Omit ``datasets`` for all
samples or supply exact names in the order you want. The tool uses
current settings and leaves fitted parameters and saved verdicts intact.

Read ``fit_status`` first. Before a successful fit, a ``pass`` in
``overall_qc`` means **eligible to fit**. Check for ``converged`` before
reporting parameters. Inspect ``posterror_qc`` separately to see whether
uncertainty has been assessed.

* ``prefit_kinetics`` and ``prefit_steady_state`` show both decisions.
  Steady-state eligibility uses each sample's submitted model and sigma
  setting, defaulting to a 1:1 model before submission.
* ``postfit_qc`` appears for converged fits. ``posterror_qc`` appears
  when uncertainty evidence or an attempt is recorded. A check that no
  sample reached has no column. Other missing values appear as JSON ``null``.
* ``overall_qc`` combines stage verdicts for the requested family.
  A pre-fit block counts as failure even for a forced fit. The priority
  order is ``fail``, ``warn``, ``not_evaluated``, ``pass``, then ``disabled``.
  A single failed phase can coexist with an overall pass.

To inspect individual flags on the bundled Octet sample, call
``get_surface_qc_flags`` with these arguments.

.. code-block:: json

   {
     "kind": "kinetics",
     "datasets": ["wt - imd"],
     "return_details": true
   }

The additional ``details`` list identifies the ``SampleID``, ``stage``,
``check``, ``level``, ``item`` and ``flag`` for each curve, phase, group,
parameter or omission. Rows include ``trace``, ``phase`` and ``role`` where
applicable. Use ``get_qc_results`` for the underlying measurements and
saved reasons.

Dose order in multi-cycle data
------------------------------

PyKinGenie checks early dissociation separately within each Smax group.
It compares the highest dose with the largest lower dose that meets
``dose_order_min_concentration_ratio`` (2 by default) and had a lower
response at the end of association. Single-cycle data and groups without
a usable comparison receive ``not_evaluated``.

By default, the comparison stops before the high dose loses 70% of its
observed dissociation drop (``dose_order_loss_fraction=0.70``). If there
is no net loss, ``dose_order_window_fraction=0.50`` selects the first half
of the shared time instead. The check compares the median difference
after allowing for the specified fraction of the absolute lower-dose
response at each time point.

* A deficit within ``dose_order_response_tolerance`` (12%) passes.
* An intermediate deficit warns and leaves kinetic fitting eligible
  if the other checks pass.
* A deficit reaching ``dose_order_fail_threshold`` (30%) in any group
  blocks kinetic fitting. The failure threshold must exceed the tolerance.

Enter these settings as fractions in ``update_qc_config(stage="prefit")``.
The structured preview and current QC summary give the worst evaluated
``flag`` and the first matching zero-based ``smax_id`` under
``prefit.dose_order_inversion``. Structured fit submissions also include
the individual comparisons under ``groups``. After changing thresholds,
use ``get_qc_results(detail="full")`` to compare the current result with
``submission.prefit.dose_order_inversion`` at fit time.

.. _kinetic-nrmse:

Read kinetic phase errors
-------------------------

Use ``check_kinetics_fit_rmse`` or look under ``postfit.nrmse.traces``
in ``get_qc_results(kind="kinetics", detail="curves")``. For each scored
phase, ``Normalised RMSE (%)`` equals 100 times the RMSE divided by the
``Normalisation response``. Check ``Normalisation source`` for the reference.

* **Independent injections** use the association span for both phases.
* **Single-cycle kinetics** includes signal carried over from earlier
  injections. Association uses the 95th percentile of absolute distances
  from the cycle baseline. Dissociation uses the absolute difference
  between the median of the first three fitted wash readings and that
  baseline. Each cycle has its own reference.

``Incremental nRMSE (%)`` reports how large the same association error is
relative to the signal added by that injection. ``Incremental reference``
identifies the preceding wash tail or the initial association readings.
For example, an RMSE of 1 on a total response of 50 gives 2%. If this
injection added 10, the incremental error is 10%. Only the 2% score
determines the phase flag. The incremental value is null for washes,
independent injections and increments that fail the signal cutoffs.

The standalone tool reports the worst phase flag. The dataset verdict
uses the fraction of scored curves that warn or fail, with a default
threshold of 50%. See ``postfit.checks.nrmse`` for that decision.

Steady-state exclusions
-----------------------

With pre-fit QC enabled, only curves with a passing equilibrium check
enter a steady-state fit. A ``warn`` indicates that the trace did not level
off. A ``not_evaluated`` flag means the check could not establish equilibrium,
for example because the signal was too weak. Both are excluded from
steady-state fitting and saturation checks. Kinetic fits assess eligibility
independently.

On the bundled Octet sample ``wt - imd`` prepared as above, the default
steady-state fit uses four of seven traces. The 5.6, 2.4 and 1 nM traces
remain visible as excluded measurements in ``plot_steady_state``.
Read ``exclusion_details`` in the submission to see the reason for each
omission. The kinetic fit still uses all seven traces.

Choose the evidence
-------------------

``get_qc_results`` accepts exact dataset names in ``datasets``, a ``kind``
of ``kinetics``, ``steady_state`` or ``all``, and a ``stage`` of
``prefit``, ``postfit``, ``posterror`` or ``all``. Omitting a filter
includes all selected datasets, families or stages. The result contains one
record per dataset and family. For a large batch start with the summary,
then request detail for specific datasets.

.. list-table::
   :header-rows: 1

   * - Detail
     - Evidence
   * - ``summary``
     - Fit status, stage decisions, reasons, original submission verdict and contributing uncertainty checks.
   * - ``parameters``
     - Bounds, primary and secondary roles, individual flags, interval precision and leave-one-out statistics.
   * - ``curves``
     - Pre-fit curve checks, phase or group nRMSE, dissociation, influential omissions and RSS endpoints.
   * - ``full``
     - All of the above for the requested stages. Post-fit includes submission eligibility and settings. Post-error includes the calculation history.

For example, to inspect uncertainty on the bundled sample, pass these
arguments to ``get_qc_results``.

.. code-block:: json

   {
     "datasets": ["wt - imd"],
     "kind": "kinetics",
     "stage": "posterror",
     "detail": "full"
   }

A ``pass``, ``warn`` or ``fail`` reflects the upstream classifier.
An individual phase can fail while the fit passes because the fit verdict
uses the fraction of scored curves or groups. A secondary parameter failure
contributes at most a warning to the combined uncertainty verdict.
``disabled`` means the stage is off. ``not_evaluated`` means there is no
verdict. Neither counts as a pass. Missing or non-finite numeric values are
JSON ``null``. Curve numbers start at one.

``get_leave_one_out_results`` returns the latest available summary by default.
Use ``detail="omissions"`` for individual trials, including failed refits
and reasons, or ``detail="full"`` for both tables and calculation status.

.. _rss-confidence-regions:

Report RSS confidence regions
-----------------------------

``get_rss_results`` defaults to kinetics. Specify ``kind="steady_state"``
for equilibrium profiles. Check both endpoint statuses, reasons and bound
factors before quoting limits. If only one endpoint resolved, identify
which limit is available. After a failed retry, inspect
``previous_evidence_retained`` to see whether earlier estimates are still present.

Even when both endpoints resolve, the RSS profile can have gaps. Check
``95% CI regions`` for each parameter. If it contains multiple pairs, report
each supported range separately with its units. The outer endpoints alone
include unsupported values.

For example, a synthetic two-site steady-state fit supports Kd values of
**9.923–10.185 µM** or **17.496–18.287 µM** at 95% confidence. A Kd of
13 µM lies in the gap and exceeds the RSS threshold.

If ``Region error`` is present, report the error and explain that the
interior support could not be resolved. Keep PyKinGenie's QC verdict
and reasons unchanged. The same disconnected regions can receive a
different verdict under stricter interval-width thresholds.

Configure and recheck
---------------------

Use ``get_qc_config`` to inspect the installed defaults, current settings,
units, descriptions and effective model-specific RSS limits. Settings live
with the in-memory analyzer. Clients sharing one running server share the
same analysis and thresholds. A new server starts with upstream defaults.

Pass a partial update to ``update_qc_config``. This example sets a warning
threshold of 7% and turns off the nRMSE failure threshold.

.. code-block:: json

   {
     "stage": "postfit",
     "settings": {
       "rmse_warn_threshold_percent": 7,
       "rmse_fail_threshold_percent": null
     }
   }

On an enabled stage, omitted settings stay unchanged. An invalid update leaves the stage
unchanged. A window such as ``below_baseline_window`` takes two fractions
of phase duration. For ``posterror``, use ``null`` for ``rss_width_warn``
or ``rss_width_fail`` to restore the corresponding model-specific limit.
With PyKinGenie 1.2.2, plain 1:1 fits warn at a 5-fold interval width and
fail at 20-fold. Other models use 2.5-fold and 12.5-fold.

To disable one stage, pass its name and ``enabled=false`` without settings.
While it is disabled, threshold edits are rejected unless the same call
includes ``"enabled": true``. Re-enabling applies the supplied settings to
PyKinGenie defaults. ``reset_qc_config`` restores defaults
and enables one stage or all stages. Only change thresholds or bypass
pre-fit QC on explicit request. ``force=true`` is recorded and retains
single-cycle and model constraints. Enabled post-fit QC still runs.

Changing thresholds never refits a dataset. A new pre-fit preview applies
to future submissions. It leaves the curves that produced an existing
fit unchanged. Compare ``submission.postfit`` to ``postfit`` to see how the
original verdict differs from the evaluation under current settings.

.. _qc-history:

Compare historical and current QC
---------------------------------

Call ``get_qc_results(kind="kinetics", detail="full")`` for the dataset.
Keep the default ``stage="all"`` to see the fit submission and uncertainty
history together. Use ``kind="steady_state"`` for the other fit family.

* **At fit submission**, ``submission.qc_config`` records all three stages.
  ``submission.postfit`` gives the original fit verdict.
* **At each uncertainty calculation**, an entry in ``posterror.snapshots``
  records the attempted ``method``, its ``status``, the uncertainty
  ``qc_config`` and the combined ``posterror`` verdict at that time. Check
  the entry's ``posterror.methods`` to see which estimates contributed.
  Automatic steady-state RSS calculations also create snapshots.
* **Now**, ``postfit`` and ``posterror.flag`` reflect the current settings
  and available evidence. Inspect ``get_qc_config(stage="posterror")`` for
  the active thresholds. Reading results and changing thresholds add no
  snapshots. Skipped and inapplicable requests also leave history unchanged.

For example, suppose the fit was submitted with
``submission.qc_config.posterror.settings.loo_cv_fail`` at 60%. At the time
of the first LOO calculation, the failure threshold was 2%. A Kd CV of
2.37% failed. After restoring the defaults, the same evidence can pass.
Snapshot 1 still shows ``qc_config.settings.loo_cv_fail = 2`` and
``posterror.flag = "fail"``. The changed verdict requires no new refits.

If RSS runs next, snapshot 2 can include both LOO and RSS in its verdict.
If a later LOO retry fails, check ``posterror.calculations.loo``. A
``previous_evidence_retained`` value of ``true`` and ``retained_snapshot_id``
of 1 mean the estimates came from the first calculation. Report the failed
retry separately, even if the combined verdict passes.

LOO can record failed refits without producing usable estimates. If a retry
returns no records, ``retained_omissions_only`` indicates that QC still uses
the earlier omission records to assess coverage. In that case, report the
coverage and its source snapshot without quoting LOO estimates.

Snapshot IDs count attempts within one dataset and fit family. The
method-specific readers keep those IDs, so the LOO history in this example
contains snapshots 1 and 3. Snapshots keep assessments in memory. Save the
full results separately if you need historical tables. A new fit submission
replaces that family's history even if blocked or failed. Rebuilding a
dataset clears both families for it. See :ref:`selective-regeneration`.

.. _selective-regeneration:

Rebuild selected datasets
-------------------------

When an edit clears datasets, the tool lists their names. A joint fit is
cleared if any of its source sensors changes. You can still read the fits,
uncertainty estimates and QC history for unaffected datasets.
If another fit is stale and the server cannot refresh the combined kinetic
table after an edit, it clears the table and reports the reason. This keeps
deleted datasets out of the table. Restore or refit the stale dataset before
using the combined table again.

For example, if only sample A needs to be rebuilt, use the following
arguments for ``initiate_fitting_datasets`` and then for
``run_kinetics_fitting`` or ``run_steady_state_fitting``.

.. code-block:: json

   {"datasets": ["A"], "structured": true}

Preparation matches exact ``SampleID`` values in the current sample table.
If you customized that table, supply the updated ``sample_info`` during
preparation, including all experiments in the sample and any omitted
injections with ``Select=false``. Reapply any custom ``trim_time``.
Each requested sample needs a selected positive dose. An empty list or a
missing sample rejects the request before any dataset is replaced.

Row numbers in validation errors start at 1 in the original sample table.
For example, if the first injection of sample A is on row 25, an invalid
dose is reported as ``Sample row 25 (A)`` even when rebuilding only A.
Correct that row in ``sample_info`` and retry. The server skips rows explicitly
assigned to other samples. If an injection lacks a valid ``SampleID``, the
server checks whether it could belong to a requested cycle. If so, preparation
stops before replacing any results. This applies even to a selected first
dose, since dropping it could change the starting occupancy.

Check the preview for A. The other datasets appear in
``retained_datasets`` and keep both fit families. Pass ``datasets=["A"]``
to any subsequent uncertainty calculations as well. Omitting ``datasets``
during preparation replaces the entire selection. Omitting it when fitting
or calculating uncertainty runs the tool on all prepared datasets.

If a Python caller has requested the combined kinetic table, a selective
kinetic or steady-state refit refreshes it across all active kinetic fits.
For example, a direct Python edit to B can make its saved fit stale while
a refit of A still converges. In that case, the server saves A's new fit
and QC verdict and warns that the previous table was retained. The table
may still show A's old parameters. Read A's fit status from the response
and restore or refit B before using the combined table again.

Client compatibility
--------------------

Dataset preparation, fitting and leave-one-out calculations retain their
default text responses. Fitting messages also identify blocked or failed
datasets and explicit overrides. With ``structured=true``, these calls return
a ``message`` and a ``datasets`` list. Existing result readers keep their
default record formats. ``get_fitting_parameters(include_qc=true)`` adds
current quality flags to each row. ``create_export_df`` includes the new
PyKinGenie trace, cycle, injected concentration and fitting identifiers.

Kinetic and steady-state fits have separate saved results. Plots, exports
and parameter queries use the latest validated result for the requested
family. If a later submission is blocked or fails, older successful
predictions are absent from that batch. Regenerating a sample replaces its
fits. PyKinGenie also rejects in-place self-subtraction and averaging
sensors with incompatible sample or dose metadata.
