#
# Tests for the Base Solver class
#

import multiprocessing as mp
import re

import casadi
import numpy as np
import pytest
from scipy.sparse import csr_matrix

import pybamm
from pybamm.models.base_model import ModelSolutionObservability


class TestBaseSolver:
    def test_base_solver_init(self):
        solver = pybamm.BaseSolver(rtol=1e-2, atol=1e-4)
        assert solver.rtol == 1e-2
        assert solver.atol == 1e-4

        solver.rtol = 1e-5
        assert solver.rtol == 1e-5
        solver.rtol = 1e-7
        assert solver.rtol == 1e-7

    def test_root_method_takes_the_tightest_entry_of_a_per_state_atol(self):
        # The root solver takes a single tolerance, so a per-state atol has to
        # reduce rather than reach the comparison against root_tol as an array.
        solver = pybamm.BaseSolver(
            atol=np.array([1e-6, 1e-9]), root_method="nonlinear_solver", root_tol=1e-3
        )
        assert solver.root_method.atol == 1e-9

    def test_root_method_init(self):
        solver = pybamm.BaseSolver(root_method="nonlinear_solver")
        assert isinstance(solver.root_method, pybamm.NonlinearSolver)

        with pytest.warns(
            DeprecationWarning, match="root_method='casadi' is deprecated"
        ):
            solver = pybamm.BaseSolver(root_method="casadi")
        assert isinstance(solver.root_method, pybamm.CasadiAlgebraicSolver)

        solver = pybamm.BaseSolver(root_method="lm")
        assert isinstance(solver.root_method, pybamm.AlgebraicSolver)
        assert solver.root_method.method == "lm"

        root_solver = pybamm.AlgebraicSolver()
        solver = pybamm.BaseSolver(root_method=root_solver)
        assert solver.root_method == root_solver

        with pytest.raises(
            pybamm.SolverError, match=r"Root method must be an algebraic solver"
        ):
            pybamm.BaseSolver(root_method=pybamm.ScipySolver())

    def test_additional_inputs_provided(self):
        # if additional inputs are provided that are not in the model, this should run as normal
        sim = pybamm.Simulation(pybamm.lithium_ion.SPM())
        sol1 = sim.solve([0, 3600])["Voltage [V]"].entries
        sol2 = sim.solve([0, 3600], inputs={"Current function [A]": 1})[
            "Voltage [V]"
        ].entries
        sol3 = sim.solve(
            [0, 3600], inputs=[{"Current function [A]": 1}, {"Current function [A]": 2}]
        )[0]["Voltage [V]"].entries
        # check that the solutions are the same
        np.testing.assert_allclose(sol1, sol2)
        np.testing.assert_allclose(sol2, sol3)

    def test_step_or_solve_empty_model(self):
        model = pybamm.BaseModel()
        solver = pybamm.BaseSolver()
        error = "Cannot simulate an empty model"
        with pytest.raises(pybamm.ModelError, match=error):
            solver.step(None, model, None)
        with pytest.raises(pybamm.ModelError, match=error):
            solver.solve(model, None)

    def test_t_eval_none(self):
        model = pybamm.BaseModel()
        v = pybamm.Variable("v")
        model.rhs = {v: 1}
        model.initial_conditions = {v: 1}
        disc = pybamm.Discretisation()
        disc.process_model(model)

        solver = pybamm.BaseSolver()
        with pytest.raises(ValueError, match=r"t_eval cannot be None"):
            solver.solve(model, None)

    def test_nonmonotonic_teval(self):
        solver = pybamm.BaseSolver(rtol=1e-2, atol=1e-4)
        model = pybamm.BaseModel()
        a = pybamm.Scalar(0)
        model.rhs = {a: a}
        with pytest.raises(
            pybamm.SolverError, match=r"t_eval must increase monotonically"
        ):
            solver.solve(model, np.array([1, 2, 3, 2]))

        # Check stepping with step size too small
        dt = -1e-9
        with pytest.raises(pybamm.SolverError, match=r"Step time must be >0"):
            solver.step(None, model, dt)

        # Checking if array t_eval lies within range
        dt = 2
        t_eval = np.array([0, 1])
        with pytest.raises(
            pybamm.SolverError,
            match=re.escape(
                "The final `t_eval` value (1) must be equal to the step time `dt` (2)"
            ),
        ):
            solver.step(None, model, dt, t_eval=t_eval)

        t_eval = np.array([1, dt])
        with pytest.raises(
            pybamm.SolverError,
            match=re.escape("The first `t_eval` value (1) must be 0"),
        ):
            solver.step(None, model, dt, t_eval=t_eval)

    def test_solution_time_length_fail(self):
        model = pybamm.BaseModel()
        v = pybamm.Scalar(1)
        model.variables = {"v": v}
        solver = pybamm.DummySolver()
        t_eval = np.array([0])
        with pytest.raises(
            pybamm.SolverError, match=r"Solution time vector has length 1"
        ):
            solver.solve(model, t_eval)

    def test_block_symbolic_inputs(self):
        solver = pybamm.BaseSolver(rtol=1e-2, atol=1e-4)
        model = pybamm.BaseModel()
        a = pybamm.Variable("a")
        p = pybamm.InputParameter("p")
        model.rhs = {a: a * p}
        with pytest.raises(
            pybamm.SolverError, match=re.escape("No value provided for input: ['p']")
        ):
            solver.solve(model, np.array([1, 2, 3]))

    def test_ode_solver_fail_with_dae(self):
        model = pybamm.BaseModel()
        a = pybamm.Scalar(1)
        model.algebraic = {a: a}
        model.concatenated_initial_conditions = pybamm.Scalar(0)
        solver = pybamm.ScipySolver()
        with pytest.raises(pybamm.SolverError, match=r"Cannot use ODE solver"):
            solver.set_up(model)

    def test_find_consistent_initialization(self):
        # Simple system: a single algebraic equation
        class ScalarModel:
            def __init__(self):
                self.y0_list = [np.array([2])]
                self.y0S_list = None
                self.rhs = {}
                self.jac_algebraic_eval = None
                t = casadi.MX.sym("t")
                y = casadi.MX.sym("y")
                p = casadi.MX.sym("p")
                self.casadi_algebraic = casadi.Function(
                    "alg", [t, y, p], [self.algebraic_eval(t, y, p)]
                )
                self.convert_to_format = "casadi"
                self.uses_stacked_inputs = True
                self.bounds = (np.array([-np.inf]), np.array([np.inf]))
                self.len_rhs_and_alg = 1
                self.events = []
                self.solution_observable = ModelSolutionObservability.DISABLED
                self.algebraic_root_solver = None

            def rhs_eval(self, t, y, inputs):
                return np.array([])

            def algebraic_eval(self, t, y, inputs):
                return y + 2

        solver = pybamm.BaseSolver(root_method="lm")
        model = ScalarModel()
        init_states = solver.calculate_consistent_state(model)
        np.testing.assert_array_equal(init_states, -2)
        # with casadi
        solver_with_casadi = pybamm.BaseSolver(root_method="casadi", root_tol=1e-12)
        model = ScalarModel()
        init_states = solver_with_casadi.calculate_consistent_state(model)
        np.testing.assert_array_equal(init_states, -2)

        # More complicated system
        vec = np.array([0.0, 1.0, 1.5, 2.0])

        class VectorModel:
            def __init__(self):
                self.y0_list = [np.zeros_like(vec)]
                self.y0S_list = None
                self.rhs = {"test": "test"}
                self.concatenated_rhs = np.array([1])
                self.jac_algebraic_eval = None
                t = casadi.MX.sym("t")
                y = casadi.MX.sym("y", vec.size)
                p = casadi.MX.sym("p")
                self.casadi_algebraic = casadi.Function(
                    "alg", [t, y, p], [self.algebraic_eval(t, y, p)]
                )
                self.convert_to_format = "casadi"
                self.uses_stacked_inputs = True
                self.bounds = (-np.inf * np.ones(4), np.inf * np.ones(4))
                self.len_rhs = 1
                self.len_rhs_and_alg = 4
                self.events = []
                self.solution_observable = ModelSolutionObservability.DISABLED
                self.algebraic_root_solver = None

            def rhs_eval(self, t, y, inputs):
                return y[0:1]

            def algebraic_eval(self, t, y, inputs):
                return (y[1:] - vec[1:]) ** 2

        model = VectorModel()
        [init_states] = solver.calculate_consistent_state(model)
        np.testing.assert_allclose(init_states.flatten(), vec, rtol=1e-7, atol=1e-6)
        # with casadi
        solver_with_casadi.root_method.step_tol = 1e-12
        [init_states] = solver_with_casadi.calculate_consistent_state(model)
        np.testing.assert_allclose(
            init_states.full().flatten(), vec, rtol=1e-7, atol=1e-6
        )

        # With Jacobian
        def jac_dense(t, y, inputs):
            return 2 * np.hstack([np.zeros((3, 1)), np.diag(y[1:] - vec[1:])])

        model.jac_algebraic_eval = jac_dense
        [init_states] = solver.calculate_consistent_state(model)
        np.testing.assert_allclose(init_states.flatten(), vec, rtol=1e-7, atol=1e-6)

        # With sparse Jacobian
        def jac_sparse(t, y, inputs):
            return 2 * csr_matrix(
                np.hstack([np.zeros((3, 1)), np.diag(y[1:] - vec[1:])])
            )

        model.jac_algebraic_eval = jac_sparse
        [init_states] = solver.calculate_consistent_state(model)
        np.testing.assert_allclose(init_states.flatten(), vec, rtol=1e-7, atol=1e-6)

    def test_fail_consistent_initialization(self):
        class Model(pybamm.BaseModel):
            def __init__(self):
                self.y0_list = [np.array([2])]
                self.y0S_list = None
                self.rhs = {}
                self.jac_algebraic_eval = None
                t = casadi.MX.sym("t")
                y = casadi.MX.sym("y")
                p = casadi.MX.sym("p")
                self.casadi_algebraic = casadi.Function(
                    "alg", [t, y, p], [self.algebraic_eval(t, y, p)]
                )
                self.convert_to_format = "casadi"
                self.bounds = (np.array([-np.inf]), np.array([np.inf]))
                self.algebraic_root_solver = None

            def rhs_eval(self, t, y, inputs):
                return np.array([])

            def algebraic_eval(self, t, y, inputs):
                # algebraic equation has no root
                return y**2 + 1

        solver = pybamm.BaseSolver(root_method="hybr")

        with pytest.raises(
            pybamm.SolverError,
            match=r"Could not find acceptable solution",
        ):
            solver.calculate_consistent_state(Model())
        solver = pybamm.BaseSolver(root_method="lm")
        with pytest.raises(
            pybamm.SolverError,
            match=r"Could not find acceptable solution",
        ):
            solver.calculate_consistent_state(Model())
        # with casadi
        solver = pybamm.BaseSolver(root_method="casadi")
        with pytest.raises(
            pybamm.SolverError,
            match=r"Could not find acceptable solution",
        ):
            solver.calculate_consistent_state(Model())

    def test_discretise_model(self):
        # Make sure 0D model is automatically discretised
        model = pybamm.BaseModel()
        v = pybamm.Variable("v")
        model.rhs = {v: -1}
        model.initial_conditions = {v: 1}

        solver = pybamm.BaseSolver()
        assert not model.is_discretised
        solver.set_up(model, {})
        assert model.is_discretised

        # 1D model cannot be automatically discretised
        model = pybamm.BaseModel()
        v = pybamm.Variable("v", domain="line")
        model.rhs = {v: -1}
        model.initial_conditions = {v: 1}

        with pytest.raises(
            pybamm.DiscretisationError, match=r"Cannot automatically discretise model"
        ):
            solver.set_up(model, {})

    def test_convert_to_casadi_format(self):
        # Make sure model is converted to casadi format
        model = pybamm.BaseModel()
        v = pybamm.Variable("v")
        model.rhs = {v: -1}
        model.initial_conditions = {v: 1}
        model.convert_to_format = "python"

        disc = pybamm.Discretisation()
        disc.process_model(model)

        solver = pybamm.BaseSolver(root_method="casadi")
        pybamm.set_logging_level("ERROR")
        solver.set_up(model, {})
        assert model.convert_to_format == "casadi"
        pybamm.set_logging_level("WARNING")

    def test_inputs_step(self):
        # Make sure interpolant inputs are dropped
        model = pybamm.BaseModel()
        v = pybamm.Variable("v")
        model.rhs = {v: -1}
        model.initial_conditions = {v: 1}
        x = np.array([0, 1])
        interp = pybamm.Interpolant(x, x, pybamm.t)
        solver = pybamm.IDAKLUSolver()
        for input_key in ["Current input [A]", "Voltage input [V]", "Power input [W]"]:
            sol = solver.step(
                old_solution=None, model=model, dt=1.0, inputs={input_key: interp}
            )
            assert input_key not in sol.all_inputs[0]

    def test_extrapolation_warnings(self):
        # Make sure the extrapolation warnings work
        model = pybamm.BaseModel()
        v = pybamm.Variable("v")
        model.rhs = {v: -1}
        model.initial_conditions = {v: 1}
        model.events.append(
            pybamm.Event(
                "Triggered event",
                v - 0.5,
                pybamm.EventType.INTERPOLANT_EXTRAPOLATION,
            )
        )
        model.events.append(
            pybamm.Event(
                "Ignored event",
                v + 10,
                pybamm.EventType.INTERPOLANT_EXTRAPOLATION,
            )
        )
        solver = pybamm.ScipySolver()
        solver.set_up(model)

        with pytest.warns(pybamm.SolverWarning):
            solver.step(old_solution=None, model=model, dt=1.0)

        with pytest.warns(pybamm.SolverWarning):
            solver.solve(model, t_eval=[0, 1])

    def test_multiple_models_error(self):
        model = pybamm.BaseModel()
        v = pybamm.Variable("v")
        model.rhs = {v: -1}
        model.initial_conditions = {v: 1}
        model2 = pybamm.BaseModel()
        v2 = pybamm.Variable("v")
        model2.rhs = {v2: -1}
        model2.initial_conditions = {v2: 1}

        solver = pybamm.ScipySolver()
        solver.solve(model, t_eval=[0, 1])
        with pytest.raises(RuntimeError, match=r"already been initialised"):
            solver.solve(model2, t_eval=[0, 1])

    def test_multiprocess_context(self):
        solver = pybamm.BaseSolver()
        assert solver.get_platform_context("Win") == "spawn"
        assert solver.get_platform_context("Darwin") == "spawn"

        if pybamm.has_jax():
            # JAX is incompatible with fork (see https://github.com/jax-ml/jax/issues/1805)
            # Causes issues with tests crashing in CI
            assert solver.get_platform_context("Linux") == "spawn"
        else:
            assert solver.get_platform_context("Linux") == "fork"

    def test_sensitivities(self):
        def exact_diff_a(y, a, b):
            return np.array([[y[0] ** 2 + 2 * a], [y[0]]])

        @pytest.mark.skipif(
            not pybamm.has_jax(), reason="jax or jaxlib is not installed"
        )
        def exact_diff_b(y, a, b):
            return np.array([[y[0]], [0]])

        model = pybamm.BaseModel()
        v = pybamm.Variable("v")
        u = pybamm.Variable("u")
        a = pybamm.InputParameter("a")
        b = pybamm.InputParameter("b")
        model.rhs = {v: a * v**2 + b * v + a**2}
        model.algebraic = {u: a * v - u}
        model.initial_conditions = {v: 1, u: a * 1}
        model.convert_to_format = "casadi"
        solver = pybamm.IDAKLUSolver(root_method="lm")
        model.calculate_sensitivities = ["a", "b"]
        solver.set_up(model, inputs={"a": 0, "b": 0})
        all_inputs = []
        for v_value in [0.1, -0.2, 1.5, 8.4]:
            for u_value in [0.13, -0.23, 1.3, 13.4]:
                for a_value in [0.12, 1.5]:
                    for b_value in [0.82, 1.9]:
                        y = np.array([v_value, u_value])
                        t = 0
                        inputs = {"a": a_value, "b": b_value}
                        all_inputs.append((t, y, inputs))
        for t, y, inputs in all_inputs:
            use_inputs = casadi.vertcat(*list(inputs.values()))

            sens = model.jacp_rhs_algebraic_eval(t, y, use_inputs)

            sens_a = sens[0]
            sens_b = sens[1]

            np.testing.assert_allclose(
                sens_a, exact_diff_a(y, inputs["a"], inputs["b"])
            )
            np.testing.assert_allclose(
                sens_b, exact_diff_b(y, inputs["a"], inputs["b"])
            )

    def test_on_extrapolation_and_on_failure_settings(self):
        # Test setting different on_extrapolation and on_failure values on BaseSolver
        base_solver = pybamm.BaseSolver()

        # Test valid on_extrapolation values
        base_solver.on_extrapolation = "warn"
        assert base_solver.on_extrapolation == "warn"
        base_solver.on_extrapolation = "error"
        assert base_solver.on_extrapolation == "error"
        base_solver.on_extrapolation = "ignore"
        assert base_solver.on_extrapolation == "ignore"

        # Test valid on_failure values
        base_solver.on_failure = "warn"
        assert base_solver.on_failure == "warn"
        base_solver.on_failure = "error"
        assert base_solver.on_failure == "error"
        base_solver.on_failure = "ignore"
        assert base_solver.on_failure == "ignore"

        # Test invalid value
        with pytest.raises(
            ValueError, match=r"on_extrapolation must be 'warn', 'error', or 'ignore'"
        ):
            base_solver.on_extrapolation = "invalid"

        with pytest.raises(
            ValueError, match=r"on_failure must be 'warn', 'error', or 'ignore'"
        ):
            base_solver.on_failure = "invalid"

    @pytest.mark.parametrize(
        "format",
        [
            "casadi",
            "python",
            pytest.param(
                None,
                marks=pytest.mark.filterwarnings(
                    "ignore:convert_to_format=None is deprecated:DeprecationWarning"
                ),
            ),
            pytest.param(
                "jax",
                marks=pytest.mark.skipif(
                    not pybamm.has_jax(),
                    reason="jax or jaxlib is not installed",
                ),
            ),
        ],
    )
    def test_events_fail_on_initialisation_multiple_input_params(self, format):
        # Test that events fail on initialisation when multiple input parameters are used
        # if it's not the first set of parameters
        model = pybamm.BaseModel()
        model.convert_to_format = format
        u = pybamm.Variable("u")
        u0 = pybamm.InputParameter("u0")
        model.rhs = {u: -u}
        model.initial_conditions = {u: u0}
        model.events.append(pybamm.Event("test event", u - 0.2))
        model.variables = {"u": u}

        disc = pybamm.Discretisation()
        disc.process_model(model)

        solver = pybamm.BaseSolver()

        initial_condition_input = [{"u0": 5}, {"u0": 0.1}]
        t_eval = np.array([0, 1])

        with pytest.raises(
            pybamm.SolverError,
            match=re.escape(
                "Events ['test event'] are non-positive at initial conditions with inputs {'u0': 0.1}"
            ),
        ):
            solver.solve(model, t_eval, initial_condition_input)

    def test_integrate_single_error(self):
        solver = pybamm.BaseSolver()
        model = pybamm.BaseModel()

        with pytest.raises(
            NotImplementedError,
            match=re.escape("BaseSolver does not implement _integrate_single."),
        ):
            solver._integrate_single(model, np.array([0, 1]), {}, np.array([1]))

    def test_one_process_solves_input_sets_without_a_pool(self, monkeypatch):
        # calc_ic=False routes consistent initialisation through the root
        # solver's BaseSolver._integrate, once for all input sets with nproc=1.
        model = pybamm.BaseModel()
        u = pybamm.Variable("u")
        v = pybamm.Variable("v")
        k = pybamm.InputParameter("k")
        model.rhs = {u: -u}
        model.algebraic = {v: v - k * u}
        model.initial_conditions = {u: 1.0, v: 0.0}
        model.variables = {"u": u, "v": v}
        pybamm.Discretisation().process_model(model)

        def no_pools(*args, **kwargs):
            raise AssertionError("a solve with nproc=1 built a process pool")

        monkeypatch.setattr(mp, "get_context", no_pools)

        solver = pybamm.IDAKLUSolver(options={"calc_ic": False})
        t_eval = np.linspace(0, 1, 10)
        solutions = solver.solve(model, t_eval, inputs=[{"k": 1.0}, {"k": 2.0}])
        for solution, k in zip(solutions, [1.0, 2.0], strict=True):
            np.testing.assert_allclose(
                solution["v"](t_eval), k * np.exp(-t_eval), rtol=1e-3, atol=1e-5
            )

    def test_single_input_set_uses_the_first_initial_state(self):
        solver = pybamm.BaseSolver()
        solver._integrate_single = lambda model, t_eval, inputs, y0: y0
        model = pybamm.BaseModel()
        model.y0_list = [np.array([1.0]), np.array([2.0])]
        (y0,) = solver._integrate(model, np.array([0.0]), [{}])
        np.testing.assert_array_equal(y0, [1.0])

    def test_discontinuity_events_different_times_error(self):
        # Test that an error is raised when discontinuity events occur at different
        # times for different input parameter sets
        model = pybamm.BaseModel()
        v = pybamm.Variable("v")
        t_event = pybamm.InputParameter("t_event")
        model.rhs = {v: pybamm.t > t_event}
        model.initial_conditions = {v: 0}
        model.variables = {"v": v}

        disc = pybamm.Discretisation()
        disc.process_model(model)

        solver = pybamm.BaseSolver()
        t_eval = np.linspace(0, 10)

        # Different input sets with discontinuities at different times
        inputs_list = [{"t_event": 3.0}, {"t_event": 5.0}]

        with pytest.raises(
            pybamm.SolverError,
            match="Discontinuity events occur at different times between input parameter sets",
        ):
            solver.solve(model, t_eval, inputs=inputs_list)

    @pytest.mark.parametrize(
        "all_sensitivities",
        [
            pytest.param({}, id="no_sensitivities_stored"),
            # IDAKLU stores output-width sensitivities here, which cannot seed
            # a state-width dy0/dp.
            pytest.param(
                {"p": np.zeros((2, 1)), "all": np.zeros((2, 1))}, id="output_width"
            ),
        ],
    )
    def test_check_restart_sensitivities_rejects_outputs_only(self, all_sensitivities):
        solution = pybamm.Solution(
            [np.array([0.0, 1.0])],
            [np.zeros((0, 2))],
            pybamm.BaseModel(),
            [{}],
            variables_returned=True,
        )
        solution._all_sensitivities = all_sensitivities

        with pytest.raises(
            pybamm.SolverError,
            match=r"Cannot continue a sensitivity solve from a solution that "
            r"returned output variables only",
        ):
            pybamm.BaseSolver._check_restart_sensitivities(solution)

    def test_step_restarts_sensitivities_from_output_variables(self):
        # Equal output and state widths, so seeding from the outputs is silently wrong
        model = pybamm.BaseModel()
        u = pybamm.Variable("u")
        v = pybamm.Variable("v")
        model.rhs = {u: -pybamm.InputParameter("k") * u, v: u - 2 * v}
        model.initial_conditions = {u: 1.0, v: 0.5}
        model.variables = {"2u": 2 * u, "v": v}
        pybamm.Discretisation().process_model(model)
        solver = pybamm.IDAKLUSolver(
            output_variables=["2u", "v"], rtol=1e-8, atol=1e-10
        )

        solution = solver.step(
            None, model, 1.0, inputs={"k": 1.3}, calculate_sensitivities=True
        )
        solution = solver.step(
            solution, model, 1.0, inputs={"k": 1.3}, calculate_sensitivities=True
        )

        # u = exp(-k t), so d(2u)/dk = -2 t exp(-k t) across both steps
        t = solution.t
        np.testing.assert_allclose(
            solution["2u"].sensitivities["k"].ravel(),
            -2 * t * np.exp(-1.3 * t),
            rtol=1e-5,
            atol=1e-9,
        )

    def test_check_restart_sensitivities_allows_full_state(self):
        solution = pybamm.Solution(
            [np.array([0.0, 1.0])],
            [np.zeros((3, 2))],
            pybamm.BaseModel(),
            [{}],
            variables_returned=False,
        )
        solution._all_sensitivities = {"p": np.zeros((6, 1))}

        pybamm.BaseSolver._check_restart_sensitivities(solution)

    def test_check_restart_sensitivities_allows_empty_solution(self):
        pybamm.BaseSolver._check_restart_sensitivities(pybamm.EmptySolution())


def heaviside_model(switch=None, algebraic=False, event=False, rate=1):
    """``dv/dt = rate`` before ``switch`` and ``-rate`` after it."""
    model = pybamm.BaseModel()
    v = pybamm.Variable("v")
    switch = pybamm.InputParameter("t_switch") if switch is None else switch
    model.rhs = {v: rate * (1 - 2 * (pybamm.t > switch))}
    model.initial_conditions = {v: 0}
    model.variables = {"v": v}
    if algebraic:
        w = pybamm.Variable("w")
        model.algebraic = {w: w - 2 * v - 3 * (pybamm.t > switch)}
        model.initial_conditions[w] = 0
        model.variables["w"] = w
    if event:
        model.events = [pybamm.Event("v = 3", 3 - v)]
    pybamm.Discretisation().process_model(model)
    return model


def modulo_model(period):
    """``dv/dt = t % period``, which resets at every multiple of the period."""
    model = pybamm.BaseModel()
    v = pybamm.Variable("v")
    model.rhs = {v: pybamm.Modulo(pybamm.t, period)}
    model.initial_conditions = {v: 0}
    model.variables = {"v": v}
    pybamm.Discretisation().process_model(model)
    return model


def heaviside_solution(t, switch):
    return np.where(t <= switch, t, 2 * switch - t)


def modulo_solution(t, period):
    return (t % period) ** 2 / 2 + period**2 / 2 * (t // period)


class TestDiscontinuities:
    def test_set_up_adds_each_discontinuity_event_once(self):
        model = heaviside_model()
        solver = pybamm.BaseSolver()
        inputs = [{"t_switch": 4.0}]
        t_eval = np.array([0.0, 10.0])

        solver.set_up(model, inputs, t_eval)
        events = [event.name for event in model.events]
        solver.set_up(model, inputs, t_eval)

        assert [event.name for event in model.events] == events
        assert len(events) == 1

    def test_get_discontinuity_indices_keeps_the_callers_t_eval(self):
        model = heaviside_model()
        solver = pybamm.BaseSolver()
        t_eval = np.linspace(0, 10, 11)
        solver.set_up(model, [{"t_switch": 4.0}], t_eval)

        _, _, new_t_eval = solver._get_discontinuity_start_end_indices(
            model, model.y0, {"t_switch": 4.0}, t_eval
        )

        np.testing.assert_array_equal(t_eval, np.linspace(0, 10, 11))
        assert len(new_t_eval) > len(t_eval)

    def test_get_discontinuity_indices_takes_an_integer_t_eval(self):
        model = heaviside_model()
        solver = pybamm.BaseSolver()
        t_eval = np.array([0, 10])
        solver.set_up(model, [{"t_switch": 4.0}], t_eval)

        start, end, new_t_eval = solver._get_discontinuity_start_end_indices(
            model, model.y0, {"t_switch": 4.0}, t_eval
        )

        assert new_t_eval.dtype == np.float64
        assert len(start) == len(end)
        assert np.all(np.diff(new_t_eval) > 0)

    @pytest.mark.parametrize("period", [0.0, -1.0])
    def test_non_positive_period_error(self, period):
        solver = pybamm.IDAKLUSolver()
        with pytest.raises(pybamm.SolverError, match=r"must be positive"):
            solver.solve(modulo_model(period), [0, 1])

    def test_non_positive_input_period_error(self):
        solver = pybamm.IDAKLUSolver()
        model = modulo_model(pybamm.InputParameter("period"))
        with pytest.raises(pybamm.SolverError, match=r"must be positive"):
            solver.solve(model, [0, 1], inputs={"period": -1.0})

    def test_time_dependent_period_error(self):
        solver = pybamm.IDAKLUSolver()
        with pytest.raises(
            pybamm.SolverError, match=r"depends only on input parameters"
        ):
            solver.solve(modulo_model(1 + pybamm.t), [0, 1])

    @pytest.mark.parametrize("solver_class", [pybamm.IDAKLUSolver, pybamm.ScipySolver])
    def test_solve_across_an_input_timed_discontinuity(self, solver_class):
        solution = solver_class().solve(
            heaviside_model(), np.linspace(0, 10, 11), inputs={"t_switch": 4.0}
        )
        np.testing.assert_allclose(
            solution["v"](solution.t),
            heaviside_solution(solution.t, 4.0),
            rtol=1e-5,
            atol=1e-6,
        )

    @pytest.mark.parametrize("solver_class", [pybamm.IDAKLUSolver, pybamm.ScipySolver])
    def test_an_input_set_that_stops_on_an_event_keeps_its_solution(self, solver_class):
        # the slower input set reaches the discontinuity, the faster one does not
        model = heaviside_model(event=True, rate=pybamm.InputParameter("rate"))
        solutions = solver_class().solve(
            model,
            np.linspace(0, 10, 11),
            inputs=[{"t_switch": 4.0, "rate": 1.0}, {"t_switch": 4.0, "rate": 0.5}],
        )

        assert solutions[0].termination == "event: v = 3"
        np.testing.assert_allclose(solutions[0].t[-1], 3.0, rtol=1e-4)
        assert solutions[1].termination == "final time"
        np.testing.assert_allclose(
            solutions[1]["v"](10),
            0.5 * heaviside_solution(10.0, 4.0),
            rtol=1e-5,
            atol=1e-6,
        )

    def test_different_discontinuity_times_between_input_sets_error(self):
        solver = pybamm.IDAKLUSolver()
        with pytest.raises(
            pybamm.SolverError,
            match=r"Discontinuity events occur at different times between input "
            r"parameter sets",
        ):
            solver.solve(
                heaviside_model(),
                np.linspace(0, 10, 11),
                inputs=[{"t_switch": 3.0}, {"t_switch": 5.0}],
            )

    def test_modulo_resets_per_input_set(self):
        solutions = pybamm.IDAKLUSolver().solve(
            modulo_model(pybamm.InputParameter("period")),
            [0, 3],
            inputs=[{"period": 0.6}, {"period": 0.4}],
        )
        for solution, period in zip(solutions, [0.6, 0.4], strict=True):
            np.testing.assert_allclose(
                solution["v"](3), modulo_solution(3.0, period), rtol=1e-4
            )

    @pytest.mark.parametrize(
        "period", [np.inf, pybamm.InputParameter("period")], ids=["constant", "input"]
    )
    def test_an_infinite_period_never_resets(self, period):
        inputs = {} if isinstance(period, float) else {"period": np.inf}
        solution = pybamm.IDAKLUSolver().solve(
            modulo_model(period), [0, 3], inputs=inputs
        )
        # t % inf is t, so v is t^2 / 2, with no reset to stop at
        t = np.linspace(0.5, 3, 6)
        np.testing.assert_allclose(solution["v"](t), t**2 / 2, rtol=1e-4)
        assert np.all(np.diff(solution.t) > 0)

    def test_step_stops_at_an_input_timed_discontinuity(self):
        model = heaviside_model(algebraic=True)
        solver = pybamm.IDAKLUSolver()
        solution = None
        for _ in range(5):
            solution = solver.step(solution, model, dt=2.0, inputs={"t_switch": 4.0})

        np.testing.assert_allclose(solution["v"](10), -2.0, rtol=1e-5, atol=1e-6)
        np.testing.assert_allclose(solution["w"](10), -1.0, rtol=1e-5, atol=1e-6)

    def test_step_stops_at_a_modulo_reset(self):
        solver = pybamm.IDAKLUSolver()
        solution = solver.step(None, modulo_model(0.6), dt=1.0)

        # 0.6 % 0.6 is 0, so the reset is at 0.6 itself
        assert np.nextafter(0.6, -np.inf) in solution.t
        assert 0.6 in solution.t
        np.testing.assert_allclose(
            solution["v"](1), modulo_solution(1.0, 0.6), rtol=1e-4
        )

    def test_a_solve_starting_at_a_discontinuity_starts_after_it(self):
        solution = pybamm.IDAKLUSolver().solve(heaviside_model(4.0), [4.0, 10.0])

        # nothing to integrate before the switch, so the rate is -1 throughout
        np.testing.assert_allclose(solution["v"](10), -6.0, rtol=1e-5, atol=1e-6)

    @pytest.mark.parametrize("calc_ic", [True, False])
    def test_algebraic_states_continue_across_a_discontinuity(self, calc_ic):
        solver = pybamm.IDAKLUSolver(options={"calc_ic": calc_ic})
        solution = solver.solve(
            heaviside_model(algebraic=True),
            np.linspace(0, 10, 11),
            inputs={"t_switch": 4.0},
        )

        v = heaviside_solution(10.0, 4.0)
        np.testing.assert_allclose(solution["v"](10), v, rtol=1e-5, atol=1e-6)
        np.testing.assert_allclose(solution["w"](10), 2 * v + 3, rtol=1e-5, atol=1e-6)

    def test_discontinuity_with_t_interp(self):
        t_interp = np.linspace(0, 10, 21)
        solution = pybamm.IDAKLUSolver().solve(
            heaviside_model(), [0, 10], inputs={"t_switch": 4.0}, t_interp=t_interp
        )

        np.testing.assert_allclose(
            solution["v"](t_interp),
            heaviside_solution(t_interp, 4.0),
            rtol=1e-5,
            atol=1e-6,
        )

    def test_discontinuity_with_t_interp_outside_t_eval_error(self):
        solver = pybamm.IDAKLUSolver()
        with pytest.raises(pybamm.SolverError, match=r"t_interp values must be"):
            solver.solve(
                heaviside_model(),
                [0, 10],
                inputs={"t_switch": 4.0},
                t_interp=np.array([-1.0, 5.0]),
            )

    def test_discontinuity_with_store_first_last(self):
        solver = pybamm.IDAKLUSolver(store_first_last=True)
        solution = solver.solve(heaviside_model(), [0, 10], inputs={"t_switch": 4.0})

        np.testing.assert_allclose(
            solution["v"](10), heaviside_solution(10.0, 4.0), rtol=1e-5, atol=1e-6
        )
        # the ends of the window, and both sides of the discontinuity
        assert len(solution.t) == 4

    def test_modulo_stops_either_side_of_the_true_reset(self):
        # 5 * 0.1 rounds below five periods, so t % 0.1 only resets an ulp later
        period = 0.1
        solution = pybamm.IDAKLUSolver().solve(modulo_model(period), [0, 0.7])

        reset = np.nextafter(5 * period, np.inf)
        assert np.fmod(5 * period, period) > period / 2
        assert np.nextafter(reset, -np.inf) in solution.t
        assert reset in solution.t

    def test_sensitivities_continue_across_a_discontinuity(self):
        model = heaviside_model(rate=pybamm.InputParameter("rate"))
        solution = pybamm.IDAKLUSolver(rtol=1e-8, atol=1e-10).solve(
            model,
            [0, 10],
            inputs={"t_switch": 4.0, "rate": 2.0},
            calculate_sensitivities=["rate"],
        )

        # v = rate * (2 * t_switch - t) after the switch
        np.testing.assert_allclose(
            solution["v"].sensitivities["rate"][-1],
            heaviside_solution(10.0, 4.0),
            rtol=1e-5,
            atol=1e-6,
        )


class TestStepSensitivities:
    @staticmethod
    def decay_model():
        model = pybamm.BaseModel()
        u = pybamm.Variable("u")
        model.rhs = {u: -pybamm.InputParameter("a") * u + pybamm.InputParameter("b")}
        model.initial_conditions = {u: 1.0}
        model.variables = {"u": u}
        pybamm.Discretisation().process_model(model)
        return model

    @pytest.mark.parametrize("new_solver", [True, False])
    def test_step_rejects_missing_sensitivities(self, new_solver):
        model = self.decay_model()
        solver = pybamm.IDAKLUSolver()
        inputs = {"a": 1.0, "b": 0.5}
        solution = solver.solve(
            model, [0, 1], inputs=inputs, calculate_sensitivities=["a"]
        )
        if new_solver:
            solver = pybamm.IDAKLUSolver()

        with pytest.raises(
            pybamm.SolverError, match=re.escape("no sensitivities for ['b']")
        ):
            solver.step(
                solution,
                model,
                dt=1.0,
                inputs=inputs,
                calculate_sensitivities=["b"],
                save=False,
            )
        assert model.calculate_sensitivities == ["a"]

    def test_saved_step_rejects_different_sensitivities(self):
        model = self.decay_model()
        solver = pybamm.IDAKLUSolver()
        inputs = {"a": 1.0, "b": 0.5}
        solution = solver.step(
            None, model, dt=1.0, inputs=inputs, calculate_sensitivities=["a", "b"]
        )

        with pytest.raises(
            pybamm.SolverError,
            match=re.escape(
                "Step with 'save=False', or with the same 'calculate_sensitivities'"
            ),
        ):
            solver.step(solution, model, dt=1.0, inputs=inputs)
        assert model.calculate_sensitivities == ["a", "b"]

    def test_step_takes_changed_sensitivities_when_not_saved(self):
        model = self.decay_model()
        solver = pybamm.IDAKLUSolver(rtol=1e-8, atol=1e-10)
        inputs = {"a": 1.0, "b": 0.5}
        solution = solver.step(
            None, model, dt=1.0, inputs=inputs, calculate_sensitivities=["a", "b"]
        )
        step = solver.step(solution, model, dt=1.0, inputs=inputs, save=False)

        assert step.termination == "final time"
        assert model.calculate_sensitivities == []

    def test_step_continues_the_requested_input_sensitivities(self):
        model = self.decay_model()
        inputs = {"a": 1.0, "b": 0.5}
        solver = pybamm.IDAKLUSolver(rtol=1e-8, atol=1e-10)
        solution = solver.step(
            None, model, dt=1.0, inputs=inputs, calculate_sensitivities=["a", "b"]
        )
        # continue for 'b' only, on a solver that has not seen the model before
        step = pybamm.IDAKLUSolver(rtol=1e-8, atol=1e-10).step(
            solution,
            model,
            dt=1.0,
            inputs=inputs,
            calculate_sensitivities=["b"],
            save=False,
        )

        # u = b / a + (1 - b / a) exp(-a t), so du/db = (1 - exp(-a t)) / a
        a, b = inputs["a"], inputs["b"]
        t = step.t
        np.testing.assert_allclose(
            step["u"].sensitivities["b"].ravel(),
            (1 - np.exp(-a * t)) / a,
            rtol=1e-4,
            atol=1e-6,
        )

    def test_step_with_a_second_model_error(self):
        solver = pybamm.IDAKLUSolver()
        solver.step(None, self.decay_model(), dt=1.0, inputs={"a": 1.0, "b": 0.5})

        with pytest.raises(RuntimeError, match=r"already been initialised"):
            solver.step(None, self.decay_model(), dt=1.0, inputs={"a": 1.0, "b": 0.5})

    @staticmethod
    def scaled_decay_model(name, rate, scale, reference):
        model = pybamm.BaseModel(name=name)
        u = pybamm.Variable("u", scale=scale, reference=reference)
        model.rhs = {u: -rate * pybamm.InputParameter("a") * u}
        model.initial_conditions = {u: 1.0}
        model.variables = {"u": u}
        pybamm.Discretisation().process_model(model)
        return model

    @pytest.mark.parametrize("same_scaling", [True, False])
    def test_step_carries_sensitivities_across_a_change_of_model(self, same_scaling):
        c_max = pybamm.InputParameter("c_max")
        u_ref = pybamm.InputParameter("u_ref")
        first = self.scaled_decay_model(
            "first", 1, c_max, u_ref if same_scaling else 0.5 * u_ref
        )
        second = self.scaled_decay_model(
            "second", 2, c_max if same_scaling else 2 * c_max, u_ref
        )
        inputs = {"a": 0.7, "c_max": 3.0, "u_ref": 0.25}
        sensitivities = ["a", "c_max", "u_ref"]

        solution = pybamm.IDAKLUSolver(rtol=1e-9, atol=1e-11).step(
            None,
            first,
            dt=1.0,
            inputs=inputs,
            calculate_sensitivities=sensitivities,
            save=False,
        )
        solution = pybamm.IDAKLUSolver(rtol=1e-9, atol=1e-11).step(
            solution,
            second,
            dt=1.0,
            inputs=inputs,
            calculate_sensitivities=sensitivities,
            save=False,
        )

        # u = exp(-a) exp(-2 a (t - 1)), which does not depend on the scaling
        a = inputs["a"]
        np.testing.assert_allclose(solution["u"](2.0), np.exp(-3 * a), rtol=1e-6)
        np.testing.assert_allclose(
            solution["u"].sensitivities["a"][-1],
            -3 * np.exp(-3 * a),
            rtol=1e-5,
            atol=1e-8,
        )
        for name in ["c_max", "u_ref"]:
            np.testing.assert_allclose(
                solution["u"].sensitivities[name][-1], 0.0, atol=1e-8
            )
