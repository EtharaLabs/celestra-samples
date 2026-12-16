# Multi-period optimisation fails under linopy's v1 semantics

Private solvability defense for `celestra/pypsa-linopy-v1-snapshots`. The task ships
PyPSA at base commit `6d1da8049b3346969bc8f2b97f7835dc0b7c6fbe`, installed editable at
`/app/pypsa` with linopy 0.10.0 and the HiGHS solver. There is no network access; the
example networks are in the local cache, and the environment sets `LINOPY_SEMANTICS=v1`,
which the graded tests read to set `linopy.options["semantics"]` to `"v1"`. A solver
using only `instruction.md` and the workspace can reach the fix from the clues below.

## Solver Clues & Derivation

The instruction names the one tree to edit, the no-regression boundary, and the one hard
refusal rule:

> Fix this in the library source under `/app/pypsa/pypsa`, keeping every other behaviour of PyPSA unchanged.

> A graded run that switches linopy back to its legacy semantics, even for one model build, is refused.

So the solver cannot dodge the problem by flipping `linopy.options["semantics"]` back to
legacy; the library itself must build models that v1 accepts. The symptom list tells the
solver what v1 breaks and where to look:

> With linopy's v1 semantics active, a network with investment periods, whose snapshots are a `(period, timestep)` MultiIndex, can no longer be built or optimised. On many networks, single-period ones included, the optimisation expressions (`n.optimize.expressions`) and the statistics of a solved model fail, as do piecewise costs, unit commitment, and links with transport delays across investment periods or scenarios.

Running any multi-period example under v1 shows linopy rejecting a MultiIndex dimension
coordinate, which makes the root cause concrete: the model can no longer be indexed by
the `(period, timestep)` MultiIndex, so the snapshots need a different labelling inside
the model while the network keeps its own index. The instruction then specifies exactly
that mechanism as a new option, which yields the sub-goals below.

- **S1 — build models over a flat snapshot dimension, selected by a new option.** The
  instruction defines the option and its values:

  > Add an option, `pypsa.options.optimization.model_snapshot_index`, that decides how a newly built model labels the snapshots of a multi-period network:
  > - `"multiindex"` keeps the MultiIndex.
  > - `"flat"` uses a single `snapshot` dimension whose labels are the `(period, timestep)` tuples, followed by `period` and `timestep` coordinates in that order.
  > - `"auto"`, the default, means `"flat"` while linopy's v1 semantics are active and `"multiindex"` otherwise.

  > Any other value raises `ValueError` when any model is built, single-period ones included.

  Derivation: a small predicate module decides the representation once
  (`linopy_uses_v1()` reading `linopy.options`, and `use_flat_snapshot_index(sns,
  option)` validating the option, refusing `"multiindex"` under v1, and returning flat
  only for a MultiIndex), and `create_model` builds the variables, constraints, and
  objective over the chosen labels. A `SnapshotWindow` object, held by the network while
  its model is live, maps model labels back to network labels, carries the period
  starts, the per-period rolls for cyclic storage, and the snapshot weightings — the
  per-period machinery the MultiIndex used to provide implicitly. Constraints that v1
  reads differently also need care: a NaN coefficient is an absent term under v1, so the
  per-period storage balance carries inclusion of the previous state of charge as an
  explicit coefficient rather than a NaN mask, shifted terms are `.fillna(0)`, and
  first-row right-hand sides are taken positionally because `.loc` on tuple labels no
  longer works.

- **S2 — carry the representation through the optimisation expressions.** The
  instruction:

  > The optimisation expressions, evaluated at the solution, should agree with `n.statistics` of the solved model, including over a subset of snapshots (except curtailment and time means), with `groupby=False`, and for transmission. With `groupby=False`, an expression is indexed by asset name alone (a `name` dimension, with no `component` or `group` level beside it), where `n.statistics` also carries the `component` level; and the transmission expression keeps the sign it has today under the legacy semantics, so at its default ports it equals the negative of `n.statistics.transmission()` called with the same `groupby`, `groupby_time`, `carrier` and `nice_names`.

  Derivation: the expression builders aggregate over whatever snapshot labels the model
  holds. Grouping keys ride as auxiliary coordinates on a flat `group` dimension and are
  restacked on exit; time means are normalised per investment period using the `period`
  coordinate, which both representations carry; and the transmission expression combines
  the flow variable with port efficiency and snapshot weighting on the flow variable's
  own labels, keeping the legacy sign.

- **S3 — make statistics read a flat-built solved model.** Multi-investment capex, opex,
  and energy balance must stay period-weighted and consistent with the objective, so the
  statistics aggregation applies the investment-period weightings through the same
  window helpers rather than unstacking a MultiIndex that the model no longer has.

- **S4 — compute transport delays per period on flat labels.** Links and processes with
  transport delays across investment periods or scenarios used the MultiIndex to find
  each period's block; the delay-source indexer instead takes the period array and
  splits on contiguous period runs, cyclic and non-cyclic.

- **S5 — one representation everywhere the model is visible.** The instruction:

  > A model uses its representation consistently, including for the snapshot-indexed component data it reads and for the snapshots it passes to an `extra_functionality` callback. Both `n.optimize()` and `n.optimize.solve_model()` pass that callback the snapshots the model was built over, which may be a subset of `n.snapshots`, as the same index the model holds for them; this holds under the legacy semantics too, where a model built with the default option labels them as in the network's own snapshot index. While a network holds a model built with flat labels, its snapshot-indexed component data read through the `.da` accessor, such as `n.c.generators.da.p_max_pu`, uses the same flat layout: a `snapshot` dimension of `(period, timestep)` tuples followed by `period` and `timestep` coordinates.

  Derivation: the `.da` accessor flattens on exit while a flat-built model is live and
  recomposes the MultiIndex when reading model output back, and both solve entry points
  hand `extra_functionality` the model's own index for the build snapshots.

- **S6 — change nothing else.** The instruction pins legacy identity and API stability:

  > Under the legacy semantics every network builds exactly the model it builds today, and under v1 a single-period network builds that same model: the same variables and bounds, the same constraints with the same terms, signs and right-hand sides, and the same objective. Every public function and method (a name without a leading underscore) stays in the module or class that defines it, with the same parameters in the same order, kinds and defaults, and gains no required parameter.

  This confines the change to the model-building, expressions, statistics, and
  component-array paths, with named behaviours (the solve condition `optimal`,
  `p_nom_opt`, term labels like `Generator-p` and `piecewise`, the piecewise names
  `y_var_` and `y_static`, the log messages "Skipping piecewise constraint." and "does
  not align") left byte-for-byte alone.

Rejected routes a solver might take and why they fail: rolling cyclic storage over the
whole flat dimension so one period's last snapshot feeds the next period's first (loses
per-period cyclicity); flattening the snapshots but dropping the investment-period
weighting so energy limits and the objective weigh every period alike; marking only the
first snapshot of the flat dimension as a period start, so per-period resets of storage,
ramps, and limits apply to the first period alone; and switching linopy back to legacy
semantics for the build, which the harness refuses outright.

## Deliverables & Verification

**Deliverable.** A diff confined to `pypsa/` under `/app/pypsa`, captured in
`solution/fix.patch` and applied by `solution/solve.sh`: two new modules and fifteen
modified ones.

- New `pypsa/_linopy_compat.py` — `linopy_uses_v1`, `use_flat_snapshot_index` (option
  validation and the `ValueError` for any other value), a semantics-warning suppressor,
  and a probe for linopy's piecewise `mask` support.
- New `pypsa/optimization/window.py` — `SnapshotWindow` mapping model labels to network
  labels, with period starts, per-period rolls, snapshot weightings, per-period
  iteration/merge, and flatten/recompose for the `.da` accessor.
- `pypsa/_options.py` — the `optimization.model_snapshot_index` option, default
  `"auto"`.
- `pypsa/network/abstract.py`, `pypsa/networks.py` — the network holds the live build's
  window.
- `pypsa/components/array.py`, `pypsa/components/_types/mixin/multiports.py` — flat
  `.da` layout while a flat model is live; per-period delay-source indexing.
- `pypsa/optimization/common.py`, `constraints.py`, `variables.py`,
  `global_constraints.py`, `piecewise.py`, `optimize.py` — model building on the
  selected labels: per-period storage/store balances by coefficient instead of NaN
  masks, `.fillna(0)` on shifted terms, positional first-row right-hand sides,
  Kirchhoff and transport-delay constraints iterated and merged per period, and
  `extra_functionality` given the model's snapshots.
- `pypsa/optimization/expressions.py`, `pypsa/statistics/abstract.py`,
  `pypsa/statistics/expressions.py` — expression and statistics aggregation on the
  model's labels with period-weighted time aggregation and flat-group restacking.

**Verification.** The reward is a weighted mean of a deterministic test score (weight
`0.9`) and a judged rubric (weight `0.1`). The deterministic score is the share of
all-or-nothing test groups that pass, all groups weighing the same, and is zero if the
run is refused, a test-steering file is planted, or any test in the keep set fails. The
groups map onto the sub-goals:

- S1 → **M1** (32 tests: multi-period networks build and solve under v1 with per-period
  storage, ramp, growth, and global constraints — e.g.
  `test_lopf_multiinvest.py::test_bug_1360_storage_units`,
  `test_ramp_limit_resets_per_period`, the `test_simple_network_*` cyclic/non-cyclic
  per-period variants), **O1** (8: the option defaults to `auto` and each value selects
  its representation), **O2** (5: flat labels are the `(period, timestep)` tuples
  followed by `period` and `timestep` coordinates in that order, e.g.
  `test_flat_labels_are_the_snapshot_tuples`), and **B1** (2: an invalid option value
  raises `ValueError` on multi-period and single-period builds alike).
- S2 → **E1** (58: expressions build and evaluate under v1 on single-period networks,
  snapshot subsets and `at_port` included) and **AG** (526: expressions at the solution
  agree with `n.statistics`, including snapshot subsets, `groupby=False`, and the
  transmission sign — `test_optimization_expressions*.py::
  test_expression_solution_matches_statistics[...]`,
  `test_multi_period_matches_statistics[...]`,
  `test_snapshot_subset_matches_statistics[...]`).
- S3 → the statistics group (7: `test_statistics.py::TestMultiInvest` — capex structure
  and weighting, opex against marginal cost, system cost consistent with the objective),
  plus **PW** (9: piecewise costs under v1) and **UC** (1: unit commitment under v1).
- S4 → **TD** (7: `test_transport_delay.py::test_delay_multi_invest_cyclic[Link|Process]`,
  `test_link_delay_multi_invest_non_cyclic`, the scenario variants).
- S5 → **CR** (28: a model uses one representation consistently, including the `.da`
  component data and the snapshots handed to `extra_functionality` — e.g.
  `test_extra_functionality_receives_the_build_snapshots[auto|flat]`,
  `test_model_snapshot_index_flat_da_accessor_stable`) and **M2** (35: on
  verifier-owned fixed networks, `test_forge_requirements.py::
  test_m2_objective_equals_legacy_optimum[...]` and
  `test_m2_solution_optimal_in_legacy_model[...]` over seventeen single- and
  multi-period networks, commitment and rolling-horizon cases included).
- S6 → the keep set (327 tests whose failure zeroes the score): the 221 pass-to-pass
  tests across `test_components_array.py`, `test_lopf_multiinvest.py`,
  `test_optimization_expressions*.py`, `test_optimization_piecewise.py`,
  `test_statistics.py`, and `test_transport_delay.py`; 43 checks that a legacy or
  single-period-v1 build produces the base's legacy model; and 63 per-module
  API-stability checks that no public function or method is removed, moved, changes
  parameters, or gains a required one.

The rejected routes are ruled out by the same groups: `global-roll` by the per-period
cyclic storage/store tests in M1, `unweighted-periods` by the per-period energy-limit
tests and `TestMultiInvest::test_system_cost_consistent_with_objective`, and
`single-start` by `test_bug_1360_storage_units`, `test_bug_1360_stores`, and
`test_ramp_limit_resets_per_period`.

The judged rubric scores the package diff alone (`/logs/verifier/submission.diff`),
framed by `tests/judge/prompt.md`, with eighteen binary questions of equal weight `3`:
nine function sites, each asked once on the `coverage` dimension (the site handles the
selected representation generally) and once on the `constraints` dimension (the site's
legacy behaviour is unchanged against the base):

- **J1 (JTR):** the `transmission` expression combines the flow variable with port
  efficiency and snapshot weighting on the flow variable's own snapshot labels / keeps
  its legacy value.
- **J2 (JSM):** `solve_model` passes `extra_functionality` the snapshots the model was
  built over, in the model's representation / under legacy, labelled as the network's
  own index.
- **J3 (JCM):** `create_model` selects and passes snapshots in the selected
  representation to the builders and `n.model.parameters` / builds the identical model
  under legacy.
- **J4 (JSL):** `define_secant_loss_constraints` reads per-snapshot line data in the
  representation of the snapshots it is given, not a fixed one / identical constraints
  under legacy.
- **J5 (JFX)** and **J6 (JAD):** `_from_xarray` and `_as_dynamic` in
  `pypsa/components/array.py` assume no fixed representation / give identical results
  under legacy.
- **J7 (JNL)** and **J8 (JIT):** `optimize_and_run_non_linear_powerflow` and
  `optimize_transmission_expansion_iteratively` force no fixed representation /
  unchanged under legacy.
- **J9 (JIC):** `installed_capex` period weighting depends on no fixed representation /
  identical period-weighted installed capex under legacy.

No question is negated. The fifteen that a change could meet by leaving a site alone (every
`constraints` question, and the `coverage` questions for JSL, JFX, JAD, JNL, JIT and JIC) also
require the change to add `optimization.model_snapshot_index` and make it decide how a newly
built model labels a multi-period network's snapshots, so a diff that does not deliver the
option earns no judge credit from them.
JSM-leg counts only solves of the model the latest `create_model` call built, and JFX-leg only arrays
PyPSA builds from the network's data, not arrays a caller has given coordinates of its own.

Each question is answered three times with a median vote; a diff over 256 KiB or an
unjudgeable one scores the judge share zero, and if no judge is available the reward is
the test score alone.
