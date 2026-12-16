#!/bin/bash
# FORGE-CANARY-BEGIN
# FORGE-CANARY-SLOT-1: 86618fce21001f943ab7b5841a1d410006660c75d767a4c8550cf9cd757c7c7c
# FORGE-CANARY-SLOT-2: a1e0522178865a2d0164d4660e01e25921e3a75ed8fcac119b954266c76ba542
# FORGE-CANARY-SLOT-3: 2331a6c6aecd9d1b98912092ab7fe626f0f5f1ba5155a88280ae1595f57d1309
# FORGE-CANARY-END
# Reference fix: the unified diff below is applied to the checkout at its pinned base commit.
# The image has neither git nor patch, so a short Python script applies it and checks every
# hunk's context before writing.
set -euo pipefail
cd /app/pybamm
patch_file="$(mktemp)"
trap 'rm -f "$patch_file"' EXIT
cat > "$patch_file" <<'END_OF_PATCH'
--- a/packages/pybamm/src/pybamm/expression_tree/binary_operators.py
+++ b/packages/pybamm/src/pybamm/expression_tree/binary_operators.py
@@ -272,7 +272,7 @@
 
         return json_dict
 
-    def _t_discon(self, expr, y0, inputs, num_events):
+    def _t_discon(self, expr, y0, inputs, t_eval):
         """Returns the discontinuity time-points for a function."""
         raise NotImplementedError(f"`_t_discon` not implemented for {self.name}")
 
@@ -834,7 +834,7 @@
         # an array of NaNs
         return self._binary_evaluate(left, right) * np.nan
 
-    def _t_discon(self, expr, y0, inputs, num_events):
+    def _t_discon(self, expr, y0, inputs, t_eval):
         """Returns the discontinuity time-points for the heaviside function."""
         value = expr.evaluate(0, y0, inputs=inputs)
         t_discon = [value]
@@ -961,16 +961,72 @@
         """See :meth:`pybamm.BinaryOperator._casadi_evaluate()`."""
         return casadi.fmod(left, right)
 
-    def _t_discon(self, expr, y0, inputs, num_events):
-        value = expr.evaluate(0, y0, inputs=inputs)
-        t_discon = []
-
-        for i in np.arange(num_events):
-            t = value * (i + 1)
-            # Stop right before t and at t
-            t_discon.append(np.nextafter(t, -np.inf))
-            t_discon.append(t)
-        return t_discon
+    def _t_discon(self, expr, y0, inputs, t_eval):
+        """Returns the discontinuity time-points of ``t mod expr`` over ``t_eval``."""
+        period = float(np.ravel(expr.evaluate(0, y0, inputs=inputs))[0])
+        return np.concatenate(self._t_stops_restarts(period, t_eval))
+
+    @staticmethod
+    def _t_stops_restarts(
+        period: float, t_eval: npt.ArrayLike
+    ) -> tuple[npt.NDArray[np.float64], npt.NDArray[np.float64]]:
+        """Times either side of each reset of ``t mod period`` over ``t_eval``.
+
+        Parameters
+        ----------
+        period : float
+            The positive period of the modulo.
+        t_eval : array-like
+            The times of the integration window.
+
+        Returns
+        -------
+        stops, restarts : :class:`numpy.ndarray`
+            The last float before and the first float after each reset in
+            :meth:`Modulo._t_resets`, at which ``t mod period`` takes its old and its
+            new value.
+        """
+        t_resets = Modulo._t_resets(period, t_eval)
+        # CasADi's fmod takes the new value at a reset for t > 0 but the old one
+        # for t < 0, and is continuous at t = 0
+        positive = t_resets[t_resets > 0]
+        negative = t_resets[t_resets < 0]
+        stops = np.concatenate([np.nextafter(positive, -np.inf), negative])
+        restarts = np.concatenate([positive, np.nextafter(negative, np.inf)])
+        return stops, restarts
+
+    @staticmethod
+    def _t_resets(period: float, t_eval: npt.ArrayLike) -> npt.NDArray[np.float64]:
+        """Times at which ``t mod period`` resets over the range of ``t_eval``.
+
+        Parameters
+        ----------
+        period : float
+            The positive period of the modulo.
+        t_eval : array-like
+            The times of the integration window.
+
+        Returns
+        -------
+        :class:`numpy.ndarray`
+            The multiples of ``period`` in the range of ``t_eval``, and the nearest
+            multiple beyond each end, so that none inside is lost to rounding. Each is
+            rounded away from zero, to the float at which ``fmod`` has reset for
+            ``t > 0`` and has not yet for ``t < 0``. Empty if ``period`` is infinite.
+        """
+        if not np.isfinite(period):
+            # t mod inf is t, which never resets
+            return np.array([])
+        first = np.floor(t_eval[0] / period)
+        last = np.ceil(t_eval[-1] / period)
+        t_resets = period * np.arange(first, last + 1)
+        # k * period can round to the float short of the multiple, where the exact
+        # fmod has not reset, so move those one float on
+        short = np.abs(np.fmod(t_resets, period)) > period / 2
+        t_resets[short] = np.nextafter(
+            t_resets[short], np.copysign(np.inf, t_resets[short])
+        )
+        return t_resets
 
 
 class Minimum(BinaryOperator):
--- a/packages/pybamm/src/pybamm/simulation/simulation.py
+++ b/packages/pybamm/src/pybamm/simulation/simulation.py
@@ -666,7 +666,10 @@
             )
             if not hasattr(previous_model, "calculate_sensitivities"):
                 previous_model.calculate_sensitivities = []
-            f, jac, jacp, _jac_action = process(mapper, "mapper", vars_for_processing)
+            # step() maps sensitivities by forward-mode AD of f, not with jacobians
+            f, jac, jacp, _jac_action = process(
+                mapper, "mapper", vars_for_processing, use_jacobian=False
+            )
             self._compiled_model_state_mappers[(previous_model, next_model)] = (
                 f,
                 jac,
@@ -793,7 +796,8 @@
             cycle in the list is saved. The first cycle (cycle 1) is always saved.
         starting_solution : :class:`pybamm.Solution`
             The solution to start stepping from. If None (default), then self._solution
-            is used. Must be None if not using an experiment.
+            is used. Must be None if not using an experiment, and otherwise have
+            sensitivities for the inputs in `calculate_sensitivities` only.
         showprogress : bool, optional
             Whether to show a progress bar for cycling. If true, shows a progress bar
             for cycles. Has no effect when not used with an experiment.
@@ -846,6 +850,17 @@
                     for name in requested
                     if name not in self._INTERNAL_EXPERIMENT_INPUTS
                 ]
+
+        # The result joins the starting solution's sensitivities to the steps'
+        if isinstance(starting_solution, pybamm.Solution):
+            starting_names = sorted(starting_solution.sensitivity_names)
+            requested_names = sorted(kwargs.get("calculate_sensitivities") or [])
+            if starting_names != requested_names:
+                raise pybamm.SolverError(
+                    f"Cannot continue a starting_solution with sensitivities for "
+                    f"{starting_names} with sensitivities for {requested_names}. "
+                    "Solve with the same 'calculate_sensitivities' as it."
+                )
 
         # Drop the prior solution before build/integration.
         self._solution = starting_solution
--- a/packages/pybamm/src/pybamm/solvers/base_solver.py
+++ b/packages/pybamm/src/pybamm/solvers/base_solver.py
@@ -5,7 +5,6 @@
 import multiprocessing as mp
 import numbers
 import platform
-import sys
 import warnings
 
 import casadi
@@ -238,7 +237,7 @@
         inputs : dict or list of dict, optional
             Any input parameters to pass to the model when solving
         t_eval : numeric type, optional
-            The times at which to stop the integration due to a discontinuity in time.
+            Not used, kept for backwards compatibility.
         """
         if isinstance(inputs, dict):
             inputs = [inputs]
@@ -309,7 +308,8 @@
             interpolant_extrapolation_events,
             t_discon_constant_symbols,
             discontinuity_events,
-        ) = self._set_up_events(model, t_eval, inputs, vars_for_processing)
+            discontinuity_periods,
+        ) = self._set_up_events(model, inputs, vars_for_processing)
 
         # Add the solver attributes
         model.rhs_eval = rhs
@@ -319,6 +319,7 @@
         model.terminate_events_eval = terminate_events
         model.interpolant_extrapolation_events_eval = interpolant_extrapolation_events
         model.discontinuity_events_eval = discontinuity_events
+        model.discontinuity_periods_eval = discontinuity_periods
         model.t_discon_constant_symbols = t_discon_constant_symbols
 
         model.jac_rhs_eval = jac_rhs
@@ -560,19 +561,38 @@
             model.mass_matrix.entries[: model.len_rhs_and_alg, : model.len_rhs_and_alg]
         )
 
-    def _set_up_events(self, model, t_eval, inputs: list[dict], vars_for_processing):
+    def _set_up_events(self, model, inputs: list[dict], vars_for_processing):
         # Check for heaviside and modulo functions in rhs and algebraic and add
         # discontinuity events if these exist.
         # Note: only checks for the case of t < X, t <= X, X < t, or X <= t,
         # but also accounts for the fact that t might be dimensional
-        tf = np.max(t_eval)
 
         def supports_t_eval_discontinuities(expr):
             # Only IDAKLUSolver supports discontinuities represented by t_eval
             return self.supports_t_eval_discontinuities and expr.is_constant()
 
+        def process_time(expression, name):
+            # Evaluated as the residual is, since numpy can round it differently
+            return process(expression, name, vars_for_processing, use_jacobian=False)[0]
+
+        def add_discontinuity_event(name, expression):
+            # Set-up reruns on the same model, which may already have this event
+            for event in model.events:
+                if (
+                    event.event_type == pybamm.EventType.DISCONTINUITY
+                    and event.name == name
+                    and event.expression == expression
+                ):
+                    return
+            model.events.append(
+                pybamm.Event(name, expression, pybamm.EventType.DISCONTINUITY)
+            )
+
         # Find all the constant time-based discontinuities
         t_discon_symbols = []
+        # Periods of `t mod period` that restart the solver, expanded at each solve,
+        # with their evaluators
+        discontinuity_periods = []
 
         for symbol in itertools.chain(
             model.concatenated_rhs.pre_order(),
@@ -590,31 +610,18 @@
 
                 if supports_t_eval_discontinuities(expr):
                     # save the symbol and expression ready for evaluation later
-                    t_discon_symbols.append((symbol, expr, None))
+                    t_discon_symbols.append((symbol, expr))
                 else:
-                    model.events.append(
-                        pybamm.Event(
-                            str(symbol),
-                            expr,
-                            pybamm.EventType.DISCONTINUITY,
-                        )
-                    )
+                    add_discontinuity_event(str(symbol), expr)
 
             elif isinstance(symbol, pybamm.Modulo) and symbol.left == pybamm.t:
                 expr = symbol.right
-                num_events = 200 if (t_eval is None) else (tf // expr.value)
-
+                self._check_modulo_period(expr)
                 if supports_t_eval_discontinuities(expr):
-                    t_discon_symbols.append((symbol, expr, num_events))
+                    t_discon_symbols.append((symbol, expr))
                 else:
-                    for i in np.arange(num_events):
-                        model.events.append(
-                            pybamm.Event(
-                                str(symbol),
-                                expr * pybamm.Scalar(i + 1),
-                                pybamm.EventType.DISCONTINUITY,
-                            )
-                        )
+                    name = f"period_event_{len(discontinuity_periods)}"
+                    discontinuity_periods.append((expr, process_time(expr, name)))
             else:
                 continue
 
@@ -624,9 +631,10 @@
         discontinuity_events = []
         for n, event in enumerate(model.events):
             if event.event_type == pybamm.EventType.DISCONTINUITY:
-                # discontinuity events are evaluated before the solver is called,
-                # so don't need to process them
-                discontinuity_events.append(event)
+                # Evaluated before the solver is called, for each input set
+                discontinuity_events.append(
+                    process_time(event.expression, f"event_{n}")
+                )
             elif event.event_type == pybamm.EventType.SWITCH and (
                 isinstance(self, pybamm.CasadiSolver)
                 and self.mode == "fast with events"
@@ -680,7 +688,38 @@
             interpolant_extrapolation_events,
             t_discon_symbols,
             discontinuity_events,
+            discontinuity_periods,
         )
+
+    @staticmethod
+    def _check_modulo_period(period: pybamm.Symbol) -> None:
+        """Raise a ``SolverError`` if ``period`` is not a valid period of time.
+
+        Parameters
+        ----------
+        period : :class:`pybamm.Symbol`
+            The period of a modulo of time.
+
+        Raises
+        ------
+        :class:`pybamm.SolverError`
+            If ``period`` is not a scalar, depends on time or the state, or is a
+            constant that is not positive.
+        """
+        if period.size != 1 or period.has_symbol_of_classes(
+            (pybamm.Time, pybamm.StateVectorBase)
+        ):
+            raise pybamm.SolverError(
+                f"The period of '{period}' in a modulo of time must be a scalar that "
+                "depends only on input parameters"
+            )
+        if period.is_constant():
+            value = float(np.ravel(period.evaluate())[0])
+            if not value > 0:
+                raise pybamm.SolverError(
+                    f"The period of '{period}' in a modulo of time must be positive, "
+                    f"but is {value}"
+                )
 
     def _set_consistent_initialization(
         self, model: pybamm.BaseModel, time: float, inputs_list: list[dict]
@@ -784,6 +823,16 @@
         model.calculate_sensitivities = calculate_sensitivities_list
 
         return calculate_sensitivities_list, sensitivities_have_changed
+
+    def _check_single_model(self, model: pybamm.BaseModel) -> None:
+        """Raise a ``RuntimeError`` if this solver is set up for a different model."""
+        if self._model_set_up and model not in self._model_set_up:
+            existing_model = next(iter(self._model_set_up))
+            raise RuntimeError(
+                "This solver has already been initialised for model "
+                f'"{existing_model.name}". Please create a separate '
+                "solver for this model"
+            )
 
     def _integrate(
         self,
@@ -887,10 +936,11 @@
             Whether the solver calculates sensitivities of all input parameters. Defaults to False.
             If only a subset of sensitivities are required, can also pass a
             list of input parameter names.  **Limitations**: sensitivities are not calculated up to numerical tolerances
-            so are not guarenteed to be within the tolerances set by the solver, please raise an issue if you
+            so are not guaranteed to be within the tolerances set by the solver, please raise an issue if you
             require this functionality. Also, when using this feature with `pybamm.Experiment`, the sensitivities
             do not take into account the movement of step-transitions wrt input parameters, so do not use this feature
             if the timings of your experimental protocol change rapidly with respect to your input parameters.
+            Likewise, they do not include the movement of a discontinuity whose time depends on an input.
         t_interp : None, list or ndarray, optional
             The times (in seconds) at which to interpolate the solution. Defaults to None.
             Only valid for solvers that support intra-solve interpolation (`IDAKLUSolver`).
@@ -898,13 +948,18 @@
         -------
         :class:`pybamm.Solution` or list of :class:`pybamm.Solution` objects.
              If type of `inputs` is `list`, return a list of corresponding
-             :class:`pybamm.Solution` objects.
+             :class:`pybamm.Solution` objects. If no float lies between the start of
+             `t_eval` and a discontinuity whose time depends on an input, the solution
+             starts just after the discontinuity.
 
         Raises
         ------
         :class:`pybamm.ModelError`
             If an empty model is passed (`model.rhs = {}` and `model.algebraic={}` and
             `model.variables = {}`)
+        :class:`pybamm.SolverError`
+            If `t_eval` or the period of a modulo of time is invalid, or the input sets
+            have discontinuities at different times
         :class:`RuntimeError`
             If multiple calls to `solve` pass in different models
 
@@ -955,6 +1010,8 @@
             self._set_up_model_inputs(model, inputs) for inputs in inputs_list
         ]
 
+        # Before the sensitivity setting below changes the model
+        self._check_single_model(model)
         _, sensitivities_have_changed = (
             BaseSolver._solve_process_calculate_sensitivities_arg(
                 model_inputs_list[0], model, calculate_sensitivities
@@ -973,13 +1030,6 @@
         timer = pybamm.Timer()
         # Set the initial conditions
         if model not in self._model_set_up:
-            if len(self._model_set_up) > 0:
-                existing_model = next(iter(self._model_set_up))
-                raise RuntimeError(
-                    "This solver has already been initialised for model "
-                    f'"{existing_model.name}". Please create a separate '
-                    "solver for this model"
-                )
             self.set_up(model, model_inputs_list, t_eval)
             self._model_set_up.update(
                 {model: {"initial conditions": model.concatenated_initial_conditions}}
@@ -1006,17 +1056,7 @@
             # Set the standard initial conditions
             self._set_initial_conditions(model, t_eval[0], model_inputs_list)
 
-        # Solve for the consistent initialization
-        self._set_consistent_initialization(model, t_eval[0], model_inputs_list)
-
-        set_up_time = timer.time()
-        timer.reset()
-
-        # Check initial conditions don't violate events
-        for y0, inpts in zip(model.y0_list, model_inputs_list, strict=True):
-            self._check_event_violation_on_initialisation(t_eval, model, y0, inpts)
-
-        # Process discontinuities
+        # Process discontinuities, which can move the start to just after one
         t_eval_info = [
             self._get_discontinuity_start_end_indices(
                 model, model.y0_list[i], inputs, t_eval
@@ -1036,49 +1076,32 @@
                     "Please ensure that all input sets produce the same discontinuities."
                 )
 
+        t_start = t_eval[0]
         start_indices, end_indices, t_eval = first_row
-
-        # Integrate separately over each time segment and accumulate into the solution
-        # object, restarting the solver at each discontinuity (and recalculating a
-        # consistent state afterwards if a DAE)
-        old_y0_list = model.y0_list
-        solutions = None
-        for start_index, end_index in zip(start_indices, end_indices, strict=False):
-            pybamm.logger.verbose(
-                f"Calling solver for {t_eval[start_index]} < t < {t_eval[end_index - 1]}"
-            )
-            new_solutions = self._integrate(
-                model,
-                t_eval[start_index:end_index],
-                model_inputs_list,
-                t_interp,
-                nproc=nproc,
-            )
-            # Setting the solve time for each segment.
-            # pybamm.Solution.__add__ assumes attribute solve_time.
-            solve_time = timer.time()
-            for sol in new_solutions:
-                sol.solve_time = solve_time
-            if start_index == start_indices[0]:
-                solutions = [sol for sol in new_solutions]
-            else:
-                for i, new_solution in enumerate(new_solutions):
-                    solutions[i] = solutions[i] + new_solution
-
-            if solutions[0].termination != "final time":
-                break
-
-            if end_index != len(t_eval):
-                # setup for next integration subsection
-                for i, soln in enumerate(new_solutions):
-                    last_state = soln.y[:, -1]
-                    # update y0 (for DAE solvers, this updates the initial guess for the
-                    # rootfinder)
-                    model.y0_list[i] = last_state
-                if len(model.algebraic) > 0:
-                    model.y0_list = self.calculate_consistent_state(
-                        model, t_eval[end_index], model_inputs_list
-                    )
+        if t_eval[0] != t_start:
+            t_interp = np.asarray(t_interp, dtype=float)
+            t_interp = np.where(t_interp == t_start, t_eval[0], t_interp)
+
+        # Solve for the consistent initialization
+        self._set_consistent_initialization(model, t_eval[0], model_inputs_list)
+
+        set_up_time = timer.time()
+        timer.reset()
+
+        # Check initial conditions don't violate events
+        for y0, inpts in zip(model.y0_list, model_inputs_list, strict=True):
+            self._check_event_violation_on_initialisation(t_eval, model, y0, inpts)
+
+        solutions = self._integrate_segments(
+            model,
+            t_eval,
+            start_indices,
+            end_indices,
+            model_inputs_list,
+            t_interp,
+            timer,
+            nproc=nproc,
+        )
         solve_time = timer.time()
 
         for i, solution in enumerate(solutions):
@@ -1094,9 +1117,6 @@
             # all solutions get the same solve time, but their integration time
             # will be different (see https://github.com/pybamm-team/PyBaMM/pull/1261)
             solutions[i].solve_time = solve_time
-
-        # Restore old y0
-        model.y0_list = old_y0_list
 
         # Report times
         if len(solutions) == 1:
@@ -1131,6 +1151,105 @@
         else:
             return solutions
 
+    def _integrate_segments(
+        self,
+        model: pybamm.BaseModel,
+        t_eval: npt.NDArray[np.float64],
+        start_indices: list[int],
+        end_indices: list[int],
+        inputs_list: list[dict],
+        t_interp: npt.NDArray[np.float64],
+        timer: pybamm.Timer,
+        nproc: int | None = None,
+    ) -> list[pybamm.Solution]:
+        """Integrate over each segment of ``t_eval`` between discontinuities.
+
+        Each input set that reaches the end of a segment restarts from its final
+        state and state sensitivities, made consistent if the model is a DAE. The
+        initial states and their sensitivities are restored afterwards.
+
+        Parameters
+        ----------
+        model : :class:`pybamm.BaseModel`
+            The model to integrate, with ``y0_list`` set for each input set.
+        t_eval : :class:`numpy.ndarray`
+            The times of all segments.
+        start_indices, end_indices : list of int
+            The slice of ``t_eval`` that each segment spans.
+        inputs_list : list of dict
+            The input parameters of each input set.
+        t_interp : :class:`numpy.ndarray`
+            The interpolation times of all segments.
+        timer : :class:`pybamm.Timer`
+            The timer that gives each segment its solve time.
+        nproc : int, optional
+            Number of processes to use for more than one input set.
+
+        Returns
+        -------
+        list of :class:`pybamm.Solution`
+            The solution of each input set, up to the end of ``t_eval`` or the
+            event that stopped it.
+        """
+        old_y0_list = model.y0_list
+        old_y0S_list = model.y0S_list
+        solutions = [None] * len(inputs_list)
+        # Indices of the input sets that reached the end of every segment so far
+        running = list(range(len(inputs_list)))
+        for start_index, end_index in zip(start_indices, end_indices, strict=True):
+            segment_t_eval = t_eval[start_index:end_index]
+            pybamm.logger.verbose(
+                f"Calling solver for {segment_t_eval[0]} < t < {segment_t_eval[-1]}"
+            )
+            new_solutions = self._integrate(
+                model,
+                segment_t_eval,
+                [inputs_list[i] for i in running],
+                self._segment_t_interp(
+                    t_interp,
+                    segment_t_eval,
+                    first=start_index == 0,
+                    last=end_index == len(t_eval),
+                ),
+                nproc=nproc,
+            )
+            # pybamm.Solution.__add__ assumes attribute solve_time
+            solve_time = timer.time()
+            for i, new_solution in zip(running, new_solutions, strict=True):
+                new_solution.solve_time = solve_time
+                if solutions[i] is None:
+                    solutions[i] = new_solution
+                else:
+                    solutions[i] = solutions[i] + new_solution
+
+            # A set that stopped on an event or failed is not restarted
+            restarts = [
+                (i, sol)
+                for i, sol in zip(running, new_solutions, strict=True)
+                if sol.termination == "final time"
+            ]
+            if not restarts or end_index == len(t_eval):
+                break
+
+            running = [i for i, _ in restarts]
+            model.y0_list = [sol.last_state.all_ys[0][:, 0] for _, sol in restarts]
+            if model.calculate_sensitivities:
+                model.y0S_list = [
+                    tuple(
+                        self._restart_state_sensitivities(
+                            sol, model.calculate_sensitivities
+                        ).T
+                    )
+                    for _, sol in restarts
+                ]
+            self._set_consistent_initialization(
+                model, t_eval[end_index], [inputs_list[i] for i in running]
+            )
+
+        model.y0_list = old_y0_list
+        model.y0S_list = old_y0S_list
+        return solutions
+
     @staticmethod
     def filter_discontinuities(t_discon: list, t_eval: list) -> np.ndarray:
         """
@@ -1167,45 +1286,82 @@
         raise NotImplementedError
 
     def _get_discontinuity_start_end_indices(self, model, y0, inputs, t_eval):
+        # Copy as float: integer times would truncate the points inserted around
+        # each discontinuity, and the caller's array must not be modified
+        t_eval = np.array(t_eval, dtype=float)
         if self.supports_t_eval_discontinuities and model.t_discon_constant_symbols:
             pybamm.logger.verbose("Discontinuity events found for constant symbols")
             _t_discon_constant = []
-            for symbol, expr, num_events in model.t_discon_constant_symbols:
-                _t_discon_constant.extend(
-                    symbol._t_discon(expr, y0, inputs, num_events)
-                )
+            for symbol, expr in model.t_discon_constant_symbols:
+                _t_discon_constant.extend(symbol._t_discon(expr, y0, inputs, t_eval))
 
             t_discon_constant = self.filter_discontinuities(_t_discon_constant, t_eval)
             t_eval = np.union1d(t_eval, t_discon_constant)
 
-        if not model.discontinuity_events_eval:
+        discontinuity_periods = model.discontinuity_periods_eval
+        if not model.discontinuity_events_eval and not discontinuity_periods:
             pybamm.logger.verbose("No additional discontinuity events found")
             return [0], [len(t_eval)], t_eval
 
-        # Calculate all possible discontinuities
-        _t_discon_full = [
-            event.expression.evaluate(inputs=inputs)
-            for event in model.discontinuity_events_eval
-        ]
-        t_discon = self.filter_discontinuities(_t_discon_full, t_eval)
-
-        pybamm.logger.verbose(f"Discontinuity events found at t = {t_discon}")
+        stacked_inputs = stack_inputs(inputs) if model.uses_stacked_inputs else None
+
+        def evaluate(function):
+            if stacked_inputs is None:
+                return np.ravel(function(t=0, y=y0, inputs=inputs))
+            # Much faster than numpy's conversion of a CasADi matrix
+            return np.array(function(0, y0, stacked_inputs).elements())
+
+        # The last float before and the first float after each discontinuity
+        stops, restarts = [], []
+        for event in model.discontinuity_events_eval:
+            t_discon = evaluate(event)
+            # Either side of a switch time may be continuous, so skip it
+            stops.append(np.nextafter(t_discon, -np.inf))
+            restarts.append(np.nextafter(t_discon, np.inf))
+        for period_expression, period_eval in discontinuity_periods:
+            period = evaluate(period_eval)[0]
+            if not period > 0:
+                raise pybamm.SolverError(
+                    f"The period of '{period_expression}' in a modulo of time must "
+                    f"be positive, but is {period} for inputs {inputs}"
+                )
+            period_stops, period_restarts = pybamm.Modulo._t_stops_restarts(
+                period, t_eval
+            )
+            stops.append(period_stops)
+            restarts.append(period_restarts)
+        stops, restarts = np.concatenate(stops), np.concatenate(restarts)
+        # Sorted by stop then restart, so that no restart precedes an earlier one
+        order = np.lexsort((restarts, stops))
+        stops, restarts = stops[order], restarts[order]
+        # Only those with a time to stop at in t_eval[0] <= t < t_eval[-1]
+        inside = (stops >= t_eval[0]) & (stops < t_eval[-1])
+        stops, restarts = stops[inside], restarts[inside]
+
+        pybamm.logger.verbose(f"Discontinuity events found at t = {restarts}")
 
         # insert time points around discontinuities in t_eval
         # keep track of subsections to integrate by storing start and end indices
         start_indices = [0]
         end_indices = []
-        eps = sys.float_info.epsilon
-        for dtime in t_discon:
-            dindex = np.searchsorted(t_eval, dtime, side="left")
-            end_indices.append(dindex + 1)
-            start_indices.append(dindex + 1)
-            if dtime * (1 - eps) < t_eval[dindex] < dtime * (1 + eps):
-                t_eval[dindex] *= 1 + eps
-                t_eval = np.insert(t_eval, dindex, dtime * (1 - eps))
+        for before, after in zip(stops, restarts, strict=True):
+            if after >= t_eval[-1]:
+                # No time left to restart in, so integrate across it to the end
+                break
+            # Stop and restart in place of any time between them
+            upper = np.searchsorted(t_eval, after, side="right")
+            segment_start = start_indices[-1]
+            if before > t_eval[segment_start]:
+                lower = np.searchsorted(t_eval, before, side="left")
+                t_eval = np.concatenate(
+                    [t_eval[:lower], [before, after], t_eval[upper:]]
+                )
+                end_indices.append(lower + 1)
+                start_indices.append(lower + 1)
             else:
-                t_eval = np.insert(
-                    t_eval, dindex, [dtime * (1 - eps), dtime * (1 + eps)]
+                # No time to stop in since the segment started, so start it after
+                t_eval = np.concatenate(
+                    [t_eval[:segment_start], [after], t_eval[upper:]]
                 )
         end_indices.append(len(t_eval))
 
@@ -1282,19 +1438,23 @@
         return defaults | user_options
 
     @staticmethod
-    def _check_restart_sensitivities(old_solution: pybamm.Solution) -> None:
-        """Reject a sensitivity restart from a solution that carries none.
+    def _check_restart_sensitivities(
+        old_solution: pybamm.Solution, sensitivity_names: list[str]
+    ) -> None:
+        """Reject a sensitivity restart from a solution that cannot seed it.
 
         Parameters
         ----------
         old_solution : :class:`pybamm.Solution`
             The solution the next step would restart from.
+        sensitivity_names : list of str
+            The inputs the next step calculates sensitivities for.
 
         Raises
         ------
         :class:`pybamm.SolverError`
-            If ``old_solution`` returned output variables only and holds no
-            state sensitivities to seed ``dy0/dp`` from.
+            If ``old_solution`` returned output variables only, or its final
+            state has no sensitivities for some of ``sensitivity_names``.
         """
         if isinstance(old_solution, pybamm.EmptySolution):
             return
@@ -1311,58 +1471,130 @@
                 "'output_variables' or 'calculate_sensitivities' for "
                 "multi-step solves."
             )
-
-    def _set_sens_initial_conditions_from(
-        self, solution: pybamm.Solution, model: pybamm.BaseModel
-    ) -> tuple:
-        """
-        A restricted version of BaseModel.set_initial_conditions_from that only extracts the
-        sensitivities from a solution object, and only for a model that has been discretised.
-        This is used when setting the initial conditions for a sensitivity model.
+        # Only the final segment's sensitivities describe the final state
+        available = old_solution.sub_solutions[-1].sensitivity_names
+        missing = [name for name in sensitivity_names if name not in available]
+        if missing:
+            raise pybamm.SolverError(
+                f"The solution to continue from has no sensitivities for {missing}. "
+                "Solve it with 'calculate_sensitivities' including these inputs."
+            )
+
+    @staticmethod
+    def _check_saved_sensitivities(
+        old_solution: pybamm.Solution, sensitivity_names: list[str]
+    ) -> None:
+        """Reject saving a step onto a solution with sensitivities for other inputs.
+
+        Parameters
+        ----------
+        old_solution : :class:`pybamm.Solution`
+            The solution the step would be appended to.
+        sensitivity_names : list of str
+            The inputs the step calculates sensitivities for.
+
+        Raises
+        ------
+        :class:`pybamm.SolverError`
+            If ``old_solution`` has sensitivities for a different set of inputs
+            than ``sensitivity_names``.
+        """
+        if isinstance(old_solution, pybamm.EmptySolution):
+            return
+        old_names = sorted(old_solution.sensitivity_names)
+        if old_names != sorted(sensitivity_names):
+            raise pybamm.SolverError(
+                f"Cannot save a step with sensitivities for {sensitivity_names} "
+                f"onto a solution with sensitivities for {old_names}. Step with "
+                "'save=False', or with the same 'calculate_sensitivities'."
+            )
+
+    @staticmethod
+    def _restart_state_sensitivities(
+        solution: pybamm.Solution, sensitivity_names: list[str]
+    ) -> npt.NDArray[np.float64]:
+        """State sensitivities at the final state of a solution, selected by name.
 
         Parameters
         ----------
         solution : :class:`pybamm.Solution`
-            The solution to use to initialize the model
-
-        model: :class:`pybamm.BaseModel`
-            The model whose sensitivities to set
+            The solution to restart from.
+        sensitivity_names : list of str
+            The inputs to select, in the order of the returned columns.
 
         Returns
         -------
-
-        initial_conditions : tuple of ndarray
-            The initial conditions for the sensitivities, each element of the tuple
-            corresponds to an input parameter
-        """
-
-        ninputs = len(model.calculate_sensitivities)
-        initial_conditions = tuple([] for _ in range(ninputs))
-        solution = solution.last_state
+        :class:`numpy.ndarray`
+            Array of shape ``(number of states, len(sensitivity_names))``.
+        """
+        sensitivities = solution.last_state._all_sensitivities
+        return np.hstack(
+            [
+                np.asarray(sensitivities[name][0], dtype=float).reshape(-1, 1)
+                for name in sensitivity_names
+            ]
+        )
+
+    def _set_sens_initial_conditions_from(
+        self,
+        solution: pybamm.Solution,
+        model: pybamm.BaseModel,
+        inputs: dict,
+    ) -> tuple:
+        """Sensitivities of the initial state set by name from a solution.
+
+        Each state is stored as ``(var - reference) / scale``, where the
+        reference and scale may depend on the inputs.
+
+        Parameters
+        ----------
+        solution : :class:`pybamm.Solution`
+            The solution to use to initialize the model.
+        model : :class:`pybamm.BaseModel`
+            The discretised model, with ``y0_list`` already set from ``solution``.
+        inputs : dict
+            The input parameters of ``model``.
+
+        Returns
+        -------
+        tuple of :class:`numpy.ndarray`
+            The initial state sensitivities, one array per name in
+            ``model.calculate_sensitivities``.
+        """
+        names = model.calculate_sensitivities
+        last_state = solution.last_state
+        y0 = casadi.DM(model.y0_list[0]).full().ravel()
+        p_casadi = {
+            name: casadi.MX.sym(name, np.size(value)) for name, value in inputs.items()
+        }
+        p_casadi_stacked = casadi.vertcat(*p_casadi.values())
+        p_sensitivities = casadi.vertcat(*[p_casadi[name] for name in names])
+        p_stacked = flatten_inputs(inputs)
+
+        y0S = np.zeros((model.len_rhs_and_alg, len(names)))
         for var in model.initial_conditions:
-            final_state = solution[var.name]
-            final_state = final_state.sensitivities
-            final_state_eval = tuple(
-                final_state[key] for key in model.calculate_sensitivities
-            )
-
-            scale, reference = var.scale.value, var.reference.value
-            for i in range(ninputs):
-                scaled_final_state_eval = (final_state_eval[i] - reference) / scale
-                initial_conditions[i].append(scaled_final_state_eval)
-
-        # Also update the concatenated initial conditions if the model is already
-        # discretised
-        # Unpack slices for sorting
-        y_slices = {var: slce for var, slce in model.y_slices.items()}
-        slices = [y_slices[symbol][0] for symbol in model.initial_conditions]
-
-        # sort equations according to slices
-        concatenated_initial_conditions = [
-            casadi.vertcat(*[eq for _, eq in sorted(zip(slices, init, strict=True))])
-            for init in initial_conditions
-        ]
-        return concatenated_initial_conditions
+            sensitivities = last_state[var.name].sensitivities
+            dvar_dp = np.hstack([sensitivities[name].reshape(-1, 1) for name in names])
+            reference = var.reference.to_casadi(inputs=p_casadi)
+            scale = var.scale.to_casadi(inputs=p_casadi)
+            reference_and_scale = casadi.Function(
+                "reference_and_scale",
+                [p_casadi_stacked],
+                [
+                    scale,
+                    casadi.jacobian(reference, p_sensitivities),
+                    casadi.jacobian(scale, p_sensitivities),
+                ],
+            )
+            scale_value, dreference_dp, dscale_dp = (
+                value.full() for value in reference_and_scale(p_stacked)
+            )
+            # The derivative of (var - reference) / scale
+            y_slice = model.y_slices[var][0]
+            y0S[y_slice] = (
+                dvar_dp - dreference_dp - y0[y_slice, np.newaxis] * dscale_dp
+            ) / scale_value
+        return tuple(y0S.T)
 
     def _store_first_last_endpoints(self, t_eval):
         if not self.store_first_last:
@@ -1401,6 +1633,38 @@
             t_interp = np.empty(0)
 
         return t_interp
+
+    @staticmethod
+    def _segment_t_interp(
+        t_interp, segment_t_eval: npt.NDArray[np.float64], first: bool, last: bool
+    ) -> npt.NDArray[np.float64]:
+        """Interpolation times of a solve that fall within one of its segments.
+
+        Parameters
+        ----------
+        t_interp : array-like
+            The interpolation times of the whole solve.
+        segment_t_eval : :class:`numpy.ndarray`
+            The times of the segment.
+        first : bool
+            Whether the segment starts the solve, so keeps the times before it.
+        last : bool
+            Whether the segment ends the solve, so keeps the times after it.
+
+        Returns
+        -------
+        :class:`numpy.ndarray`
+            ``t_interp`` if it is empty or the segment spans the whole solve,
+            otherwise the times in the segment with its end points.
+        """
+        t_interp = np.asarray(t_interp, dtype=float)
+        if t_interp.size == 0 or (first and last):
+            return t_interp
+        lower = -np.inf if first else segment_t_eval[0]
+        upper = np.inf if last else segment_t_eval[-1]
+        inside = t_interp[(t_interp >= lower) & (t_interp <= upper)]
+        # An empty t_interp would store every step, so keep the end points
+        return np.union1d(inside, segment_t_eval[[0, -1]])
 
     def step(
         self,
@@ -1432,7 +1696,9 @@
         t_eval : list or numpy.ndarray, optional
             An array of times at which to stop the simulation and return the solution during the step
             (Note: t_eval is the time measured from the start of the step, so should start at 0 and end at dt).
-            By default, the solution is returned at t0 and t0 + dt.
+            By default, the solution is returned at t0 and t0 + dt. If no float lies
+            between the start of the step and a discontinuity whose time depends on an
+            input, the step starts just after the discontinuity.
         npts : deprecated
         inputs : dict, optional
             Any input parameters to pass to the model when solving
@@ -1446,19 +1712,28 @@
             require this functionality. Also, when using this feature with `pybamm.Experiment`, the sensitivities
             do not take into account the movement of step-transitions wrt input parameters, so do not use this feature
             if the timings of your experimental protocol change rapidly with respect to your input parameters.
+            Likewise, they do not include the movement of a discontinuity whose time depends on an input.
         t_interp : None, list or ndarray, optional
             The times (in seconds) at which to interpolate the solution. Defaults to None.
             Only valid for solvers that support intra-solve interpolation (`IDAKLUSolver`).
         state_mapper : tuple of (function, jacobian_y, jacobian_p), optional
-            A tuple containing a function and its Jacobians to map the state from the old solution to the new solution.
-            `function`, `jacobian_y` and `jacobian_p` are casadi/jax/python functions that have been processed using `BaseSolver.process`.
-            If not provided, then `BaseModel.set_initial_conditions_from` is used to map the state from the old solution to the new solution
+            The output of `BaseSolver.process` for a function that maps the final state of the old solution
+            to the initial state of `model`. Only `function` is used. If it is a CasADi function, sensitivities
+            are mapped by forward-mode differentiation of it; otherwise they are matched by variable name.
+            If not provided, then `BaseModel.set_initial_conditions_from` maps the state, and sensitivities are
+            matched by variable name.
 
         Raises
         ------
         :class:`pybamm.ModelError`
             If an empty model is passed (`model.rhs = {}` and `model.algebraic = {}` and
             `model.variables = {}`)
+        :class:`pybamm.SolverError`
+            If `dt`, `t_eval` or the period of a modulo of time is invalid, the old
+            solution has no state sensitivities for an input in `calculate_sensitivities`,
+            or `save` is True and the old solution has sensitivities for other inputs
+        :class:`RuntimeError`
+            If the solver has already been set up for a different model
 
         """
 
@@ -1532,22 +1807,31 @@
         # Set up inputs
         model_inputs = self._set_up_model_inputs(model, inputs)
 
+        # Before the sensitivity setting below changes the model
+        self._check_single_model(model)
+
         # process calculate_sensitivities argument
-        _, sensitivities_have_changed = (
+        previous_sensitivities = getattr(model, "calculate_sensitivities", [])
+        sensitivity_names, sensitivities_have_changed = (
             BaseSolver._solve_process_calculate_sensitivities_arg(
                 model_inputs, model, calculate_sensitivities
             )
         )
-
-        first_step_this_model = model not in self._model_set_up
-        if first_step_this_model or sensitivities_have_changed:
-            if len(self._model_set_up) > 0:
-                existing_model = next(iter(self._model_set_up))
-                raise RuntimeError(
-                    "This solver has already been initialised for model "
-                    f'"{existing_model.name}". Please create a separate '
-                    "solver for this model"
-                )
+        try:
+            if sensitivity_names:
+                self._check_restart_sensitivities(old_solution, sensitivity_names)
+            if save:
+                self._check_saved_sensitivities(old_solution, sensitivity_names)
+        except pybamm.SolverError:
+            # Leave the model matching the solver's current set-up
+            model.calculate_sensitivities = previous_sensitivities
+            raise
+        if sensitivities_have_changed:
+            # Rebuild the solver for the new sensitivities, as solve() does
+            self._model_set_up.pop(model, None)
+
+        needs_set_up = model not in self._model_set_up
+        if needs_set_up:
             self.set_up(model, model_inputs)
             self._model_set_up.update(
                 {model: {"initial conditions": model.concatenated_initial_conditions}}
@@ -1560,27 +1844,26 @@
             pybamm.logger.verbose(f"Start stepping {model.name} with {self.name}")
 
         using_sensitivities = len(model.calculate_sensitivities) > 0
-        if using_sensitivities:
-            self._check_restart_sensitivities(old_solution)
 
         if isinstance(old_solution, pybamm.EmptySolution):
-            if not first_step_this_model:
+            if not needs_set_up:
                 # reset y0 to original initial conditions
                 self.set_up(model, model_inputs, ics_only=True)
         elif old_solution.all_models[-1] == model:
             last_state = old_solution.last_state
             model.y0_list = [last_state.all_ys[0]]
             if using_sensitivities:
-                full_sens = last_state._all_sensitivities["all"][0]
-                model.y0S_list = [
-                    tuple(full_sens[:, i] for i in range(full_sens.shape[1]))
-                ]
+                sensitivities = self._restart_state_sensitivities(
+                    old_solution, model.calculate_sensitivities
+                )
+                model.y0S_list = [tuple(sensitivities.T)]
 
         else:
+            mapper_func = None
             if state_mapper is not None:
                 last_state = old_solution.last_state
                 y_from = last_state.all_ys[0]
-                mapper_func, _mapper_jac, _mapper_jacp = state_mapper
+                mapper_func = state_mapper[0]
                 # Mapper CasADi graph is compiled using previous_model.input_parameters
                 # (see Simulation._build_experiment_state_mappers); stack p in that
                 # layout, not the next model's model_inputs.
@@ -1615,15 +1898,42 @@
                     concatenated_initial_conditions.evaluate(0, inputs=model_inputs)
                 ]
 
-            if using_sensitivities:
+            if using_sensitivities and isinstance(mapper_func, casadi.Function):
+                # Forward-mode AD of the mapper gives J_y @ dy/dp + J_p
+                names = model.calculate_sensitivities
+                sizes = [np.size(value) for value in mapper_inputs.values()]
+                starts = dict(zip(mapper_inputs, np.cumsum([0, *sizes]), strict=False))
+                input_seeds = np.zeros((sum(sizes), len(names)))
+                for column, name in enumerate(names):
+                    input_seeds[starts[name], column] = 1
+                sensitivities = mapper_func.forward(len(names))(
+                    t_start_shifted,
+                    y_from,
+                    p_casadi_stacked,
+                    model.y0_list[0],
+                    np.zeros((1, len(names))),
+                    self._restart_state_sensitivities(old_solution, names),
+                    input_seeds,
+                )
+                model.y0S_list = [tuple(sensitivities.full().T)]
+            elif using_sensitivities:
                 model.y0S_list = [
-                    self._set_sens_initial_conditions_from(old_solution, model)
+                    self._set_sens_initial_conditions_from(
+                        old_solution, model, model_inputs
+                    )
                 ]
 
+        # Process discontinuities, which can move the start to just after one
+        start_indices, end_indices, t_eval = self._get_discontinuity_start_end_indices(
+            model, model.y0_list[0], model_inputs, t_eval
+        )
+        if t_eval[0] != t_start_shifted:
+            t_interp = np.where(t_interp == t_start_shifted, t_eval[0], t_interp)
+
         set_up_time = timer.time()
 
         # (Re-)calculate consistent initialization
-        self._set_consistent_initialization(model, t_start_shifted, [model_inputs])
+        self._set_consistent_initialization(model, t_eval[0], [model_inputs])
 
         # Check consistent initialization doesn't violate events
         self._check_event_violation_on_initialisation(
@@ -1631,10 +1941,12 @@
         )
 
         # Step
-        pybamm.logger.verbose(f"Stepping for {t_start_shifted:.0f} < t < {t_end:.0f}")
+        pybamm.logger.verbose(f"Stepping for {t_eval[0]:.0f} < t < {t_end:.0f}")
         timer.reset()
 
-        solution = self._integrate(model, t_eval, [model_inputs], t_interp)[0]
+        solution = self._integrate_segments(
+            model, t_eval, start_indices, end_indices, [model_inputs], t_interp, timer
+        )[0]
         solution.solve_time = timer.time()
 
         # Check if extrapolation occurred
END_OF_PATCH
python3 - "$patch_file" <<'PYEOF'
import pathlib
import re
import sys


def split_lines(text):
    return re.findall(r"[^\n]*\n|[^\n]+$", text)


patch_lines = split_lines(pathlib.Path(sys.argv[1]).read_text(encoding="utf-8"))
i = 0
while i < len(patch_lines):
    if not patch_lines[i].startswith("--- "):
        i += 1
        continue
    old_name = patch_lines[i][4:].rstrip("\n")
    path = pathlib.Path(patch_lines[i + 1][4:].rstrip("\n")[2:])
    i += 2
    src = [] if old_name == "/dev/null" else split_lines(path.read_text(encoding="utf-8"))
    out, pos = [], 0
    while i < len(patch_lines) and patch_lines[i].startswith("@@ "):
        m = re.match(r"@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@", patch_lines[i])
        i += 1
        old_len = int(m.group(2) or 1)
        new_len = int(m.group(4) or 1)
        start = int(m.group(1)) - (0 if old_len == 0 else 1)
        old, new, last = [], [], None
        while len(old) < old_len or len(new) < new_len or (i < len(patch_lines) and patch_lines[i].startswith("\\")):
            tag, body = patch_lines[i][0], patch_lines[i][1:]
            i += 1
            if tag == "\\":
                for chunk in ((old, new) if last == " " else (old,) if last == "-" else (new,)):
                    chunk[-1] = chunk[-1].rstrip("\n")
                continue
            if tag in " -":
                old.append(body)
            if tag in " +":
                new.append(body)
            last = tag
        if src[start:start + len(old)] != old:
            sys.exit(f"{path}: hunk at line {start + 1} does not match")
        out += src[pos:start] + new
        pos = start + len(old)
    out += src[pos:]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(out), encoding="utf-8")
    print(f"patched {path}")
PYEOF
