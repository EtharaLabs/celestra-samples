# SPDX-FileCopyrightText: PyPSA Contributors
#
# SPDX-License-Identifier: MIT

"""Tests for the snapshot representation of the optimisation model."""

import linopy
import pandas as pd
import pytest

import pypsa


@pytest.fixture
def n_multi():
    n = pypsa.Network(snapshots=range(3))
    n.investment_periods = [2020, 2030]
    n.add("Bus", "bus")
    n.add("Generator", "gen", bus="bus", p_nom_extendable=True, capital_cost=10)
    n.add("Load", "load", bus="bus", p_set=100)
    return n


@pytest.fixture
def n_multi_other(n_multi):
    return n_multi


@pytest.fixture
def n_single():
    n = pypsa.Network(snapshots=range(3))
    n.add("Bus", "bus")
    n.add("Generator", "gen", bus="bus", p_nom_extendable=True, capital_cost=10)
    n.add("Load", "load", bus="bus", p_set=100)
    return n


def _flat_index(snapshots):
    return pd.Index(
        snapshots.to_list(), dtype=object, tupleize_cols=False, name="snapshot"
    )


def test_invalid_option_raises(n_single):
    with pypsa.option_context("optimization.model_snapshot_index", "stacked"):
        with pytest.raises(ValueError, match="model_snapshot_index"):
            n_single.optimize.create_model()


def test_flat_snapshot_labels(n_multi):
    with pypsa.option_context("optimization.model_snapshot_index", "flat"):
        m = n_multi.optimize.create_model(
            multi_investment_periods=True, include_objective_constant=True
        )
    var = m["Generator-p"]
    assert list(var.coords)[:3] == ["snapshot", "period", "timestep"]
    assert var.indexes["snapshot"].equals(_flat_index(n_multi.snapshots))
    assert m.parameters.snapshots.to_index().equals(_flat_index(n_multi.snapshots))


def test_multiindex_snapshot_labels(n_multi):
    if linopy.options["semantics"] == "v1":
        pytest.skip("v1 does not support a MultiIndex dimension")
    with pypsa.option_context("optimization.model_snapshot_index", "multiindex"):
        m = n_multi.optimize.create_model(
            multi_investment_periods=True, include_objective_constant=True
        )
    assert m["Generator-p"].indexes["snapshot"].equals(n_multi.snapshots)


def test_flat_component_data(n_multi):
    with pypsa.option_context("optimization.model_snapshot_index", "flat"):
        n_multi.optimize.create_model(
            multi_investment_periods=True, include_objective_constant=True
        )
        p_max_pu = n_multi.c.generators.da.p_max_pu
    assert list(p_max_pu.coords)[:3] == ["snapshot", "period", "timestep"]
    assert p_max_pu.indexes["snapshot"].equals(_flat_index(n_multi.snapshots))


def test_extra_functionality_snapshots(n_multi):
    captured = []

    def extra_functionality(n, snapshots):
        captured.append(snapshots)

    with pypsa.option_context("optimization.model_snapshot_index", "flat"):
        n_multi.optimize(
            multi_investment_periods=True,
            include_objective_constant=True,
            extra_functionality=extra_functionality,
        )
        n_multi.optimize.solve_model(extra_functionality=extra_functionality)

    expected = _flat_index(n_multi.snapshots)
    assert len(captured) == 2
    for snapshots in captured:
        assert snapshots.equals(expected)


def test_extra_functionality_snapshot_subset(n_single):
    captured = []

    def extra_functionality(n, snapshots):
        captured.append(snapshots)

    n_single.optimize(
        snapshots=n_single.snapshots[:2],
        include_objective_constant=True,
        extra_functionality=extra_functionality,
    )
    assert captured[0].equals(n_single.snapshots[:2])


def test_flat_and_multiindex_models_agree(n_multi, n_multi_other):
    if linopy.options["semantics"] == "v1":
        pytest.skip("v1 does not support a MultiIndex dimension")
    objectives = {}
    for mode, n in [("flat", n_multi), ("multiindex", n_multi_other)]:
        with pypsa.option_context("optimization.model_snapshot_index", mode):
            n.optimize(multi_investment_periods=True, include_objective_constant=True)
        objectives[mode] = n.objective
        assert n.c.generators.static.p_nom_opt.item() == pytest.approx(100)
    assert objectives["flat"] == pytest.approx(objectives["multiindex"])
