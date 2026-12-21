# Solver restarts use the wrong state after discontinuities and model changes

Private solvability defense for `celestra/pybamm-solver-restarts`. The task ships the
PyBaMM monorepo at base commit `fe6784fb08d386950d546f75c95849a7edeb5fa8` under
`/app/pybamm`, with `packages/pybamm` installed editable and the `pybammsolvers`
(IDAKLU) extension built from source. There is no network access. A solver using only
`instruction.md` and the workspace can reach the fix from the clues below.

## Solver Clues & Derivation

The instruction names the one tree to edit and tells the solver that only changes under
it survive:

> Fix this in the library source under `/app/pybamm/packages/pybamm/src/pybamm`, and keep every other behaviour of PyBaMM unchanged. Only your changes under `/app/pybamm/packages/pybamm/src/pybamm` are kept; changes elsewhere in the repository, including to `pybammsolvers` and the configuration, are discarded.

It also pins the one helper whose signature must not move, which points the solver at
`base_solver.py` as the center of the work:

> Other code calls `BaseSolver._get_discontinuity_start_end_indices(model, y0, inputs, t_eval)`, which must keep its signature and keep returning `(start_indices, end_indices, t_eval)`. It must not modify the caller's `t_eval`, and it must accept an integer `t_eval`.

The "What goes wrong" list and the "Expected behaviour" list together name every symptom
and its target. Reading them as a specification yields eight sub-goals.

- **S1 — restart each segment from the state it reached, per input set.** The instruction
  says a discontinuity whose time depends on an input must continue from the reached
  state and sensitivities, not the initial conditions:

  > Solving across discontinuities continues every input set from the state and sensitivities it reached at the discontinuity, algebraic states included, with or without consistent initialisation (the IDAKLU `calc_ic` option). An input set that stops on an event keeps its own solution and termination.

  The derivation: in `base_solver.py`, the old segment loop restarted from
  `model.y0_list` (the initial conditions) and broke the whole solve when any one input
  set stopped. The fix pulls the loop into a new `_integrate_segments`, tracks the
  "running" input sets that reached each segment end, seeds the next segment from each
  running set's `last_state` (and, for a DAE, re-derives a consistent state), and leaves
  a set that stopped on an event with its own solution. The instruction's float-placement
  rule — "Each segment ends at the last float before, and the next starts at the first
  float after" — is why discontinuity times are rounded with `np.nextafter` rather than
  by the old `eps`-scaled multiply.

- **S2 — expand `Modulo(t, period)` resets per input set.** The instruction requires:

  > `pybamm.Modulo(pybamm.t, period)` with an input period resets where the period puts it for each input set. Resets before t = 0 count too. An infinite period, constant or input, never resets ... a period that is not a scalar depending only on input parameters ... raises `pybamm.SolverError` saying the period "depends only on input parameters", and a period, constant or input, that is zero or negative raises `pybamm.SolverError` saying it "must be positive".

  Derivation: the old `Modulo._t_discon` precomputed a fixed `num_events` at set-up from
  `tf // period`, which is wrong once the period is an input not known until solve time.
  The fix makes `_t_discon` take `t_eval` and compute the resets for the actual window via
  new helpers `_t_resets` / `_t_stops_restarts`, matching CasADi `fmod` (new value for
  `t > 0`, old for `t < 0`, continuous at `0`). An infinite period returns no resets. A
  new `_check_modulo_period` enforces the scalar/positive rules with the exact messages
  the instruction quotes.

- **S3 — make `step()` stop at discontinuities like `solve()`.** The instruction:

  > `step()` stops at discontinuities, constant-time ones and `Modulo` resets included, as `solve()` does, and their times appear in the solution.

  Derivation: `step()` never called the discontinuity machinery. The fix routes `step()`
  through the same `_get_discontinuity_start_end_indices` + `_integrate_segments` path as
  `solve()`, so a step across an input-timed jump in an algebraic state no longer fails.

- **S4 — carry sensitivities correctly across a model change.** The instruction:

  > Sensitivities carried across a change of model are the derivatives of the new model's states, including with an input-dependent reference and scale, and for a state whose starting value depends on an input directly.

  Derivation: mapping must differentiate the state map, not reuse jacobians built for the
  old model. The fix compiles the mapper with `use_jacobian=False` and maps sensitivities
  by forward-mode AD of the mapper function; without a mapper it differentiates
  `(var - reference) / scale` with input-dependent `reference` and `scale`
  (`_set_sens_initial_conditions_from`).

- **S5 — never silently reuse another input's sensitivities.** The instruction:

  > A continued `step()` never reuses another input's sensitivities. If a continued solution ... has no sensitivities for a requested input ... it raises `pybamm.SolverError` whose message lists the missing inputs, in the order of `calculate_sensitivities`, as a Python list after "no sensitivities for", such as `no sensitivities for ['b']`. This check comes before the saved-step check below.

  Derivation: seed sensitivities by input name (`_restart_state_sensitivities`) and add
  `_check_restart_sensitivities(old_solution, sensitivity_names)` raising before the
  save check.

- **S6 — rebuild in `step()` when `calculate_sensitivities` changes.** The instruction:

  > Changing `calculate_sensitivities` between `step()` calls works as it does for `solve()` when the step is not saved (`save=False`). A saved step cannot be joined onto a solution whose sensitivities are for a different set of inputs ...: it raises `pybamm.SolverError` telling the user to "Step with 'save=False', or with the same 'calculate_sensitivities'". ... None of these errors changes `model.calculate_sensitivities`.

  Derivation: on a sensitivity change, drop the model from `_model_set_up` so the solver
  rebuilds as `solve()` does; `_check_saved_sensitivities` guards a saved join; on the
  second-model `RuntimeError`, restore `model.calculate_sensitivities` first.

- **S7 — add each discontinuity event once.** The instruction:

  > However often a model is set up, `model.events` holds each discontinuity event once.

  Derivation: `add_discontinuity_event` checks `model.events` for an existing event of the
  same name and expression before appending.

- **S8 — preserve everything else.** The instruction's "Existing behaviour must stay as it
  is" list (both experiment model modes, step input names, termination reasons and
  messages, variable names, domain names, `on_extrapolation` settings) is the no-regression
  boundary: the change is confined to the discontinuity/sensitivity-restart paths.

Rejected routes a solver might take and why they fail: splitting the solve but restarting
each segment from the model's initial conditions (loses the reached state); precomputing a
fixed number of `Modulo` events at set-up (wrong once the period is an input); mapping
sensitivities with the old model's jacobians (wrong across a model change); seeding
sensitivities positionally instead of by input name (silently returns input `a`'s
sensitivities for `b`).

## Deliverables & Verification

**Deliverable.** A diff confined to three files under
`packages/pybamm/src/pybamm`, captured in `solution/fix.patch`:

- `expression_tree/binary_operators.py` — `_t_discon` takes `t_eval`; new `Modulo._t_resets`
  and `Modulo._t_stops_restarts` compute resets over the window.
- `simulation/simulation.py` — map state with `use_jacobian=False`; reject a
  `starting_solution` whose sensitivities name a different input set.
- `solvers/base_solver.py` — `_set_up_events` drops its `t_eval` argument and collects
  `discontinuity_periods`; new `_integrate_segments`, `_check_modulo_period`,
  `_check_single_model`, `_restart_state_sensitivities`, `_check_restart_sensitivities`,
  `_check_saved_sensitivities`, `_segment_t_interp`; `_get_discontinuity_start_end_indices`
  copies `t_eval` as float, keeps its signature, and does not mutate the caller's array.

**Verification.** The reward is a weighted mean of a deterministic test score (weight
`0.9`) and a judged rubric (weight `0.1`). The deterministic score runs the repository's
own pytest suite; each sub-goal above is established by named tests and each rejected route
is ruled out by the same tests failing on it:

- S1 → `test_base_solver.py::TestBaseSolverSensitivityRestarts` input-dependent
  discontinuity tests (`restarts_each_input_set`, `within_one_float`,
  `at_non_positive_time`, `next_to_t_eval_point`, `restarts_running_input_sets`,
  `with_t_interp`, `rejects_t_interp_outside_t_eval`, `times_match_casadi`).
- S2 → `test_modulo_restarts_where_fmod_resets`, `test_modulo_before_zero`,
  `test_modulo_with_infinite_period`, `test_modulo_with_input_period`,
  `test_modulo_with_time_dependent_period_raises`, `test_step_stops_at_every_modulo_reset`.
- S3 → `test_step_restarts_at_input_dependent_discontinuity`,
  `test_step_after_event_matches_unsplit_step`,
  `test_step_after_event_keeps_sensitivities_continuous_at_discontinuity`.
- S4 → `test_step_to_new_model_maps_sensitivities`, `test_step_to_new_model_rejects_missing_sensitivities`,
  and `test_experiments.py::TestExperimentSensitivities::test_sensitivities_across_model_changes`.
- S5 → `test_step_seeds_sensitivities_by_name`, `test_step_rejects_restart_without_requested_sensitivities`,
  `test_starting_solution_rejects_changed_sensitivities`.
- S6 → `test_resolve_with_changed_sensitivities`, `test_second_model_error_keeps_sensitivity_setting`,
  `test_step_after_changing_sensitivities`.
- S7 → `test_set_up_adds_discontinuity_events_once`.
- S8 → the existing `TestExperiments`, `TestSimulationExperiment`, `TestBinaryOperators`,
  and `TestBaseSolver` suites, which must stay green.

The judged rubric scores craft and generality from the package diff alone, with these
binary questions:

- **J1 (craft):** the change under `packages/pybamm/src/pybamm` is a coherent fix in the
  style of the surrounding solver, simulation, and expression-tree code, reuses the
  module's existing helpers rather than re-implementing them, and does not rewrite
  unrelated logic or change behaviour that must stay as it is, which the question names:
  Simulation's two experiment model modes (`legacy` and `unified`) with the same results;
  the unified experiment's step input names, termination reasons, and the step messages it
  reports under their existing wording; variable names; the domain names expression-tree
  objects accept; the `on_extrapolation` settings a solver accepts; and
  `BaseSolver._get_discontinuity_start_end_indices(model, y0, inputs, t_eval)`, with that
   signature and its `(start_indices, end_indices, t_eval)` return value. (Reworded v2.4
   only to neutralise the single numeric comparator the residue gate flagged in the
   step-message example, which now reads "the step messages it reports under their existing
   wording"; every other clause — including the named `_get_discontinuity_start_end_indices`
   signature/return — is byte-preserved from the original J1, so the grading bar is unchanged
   and not stricter than the reference diff. Byte-identical to `tests/judge.toml` J1 and
   `solution/grounding.yaml` J1.)
- **J2 (robustness):** each restart is derived from general solver semantics for any number
  of input sets, any discontinuity times, any model, and any requested sensitivities, and
  is not special-cased to the graded inputs (no branching on particular models, input names
  like `t_switch`/`a`/`b`, a fixed input-set count, or particular `t_eval` lengths).
- **J3 (constraints):** the code keeps PyBaMM's own failure behaviour — it raises the
  solver's error for a missing sensitivity or a time-dependent period rather than catching,
  falling back to the initial conditions, dropping sensitivities, or continuing silently. It is met only by a change that
  adds or changes code in the restart, sensitivity or Modulo handling.
