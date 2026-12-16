# SPDX-FileCopyrightText: PyPSA Contributors
#
# SPDX-License-Identifier: MIT

"""Snapshot index layouts of the optimisation model.

A multi-period network indexes its snapshots by a ``(period, timestep)``
`pandas.MultiIndex`. An optimisation model can either keep that MultiIndex or
flatten it into a single ``snapshot`` dimension whose labels are the
``(period, timestep)`` tuples, with ``period`` and ``timestep`` as auxiliary
coordinates. Which one a newly built model uses is decided by the
``optimization.model_snapshot_index`` option.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import linopy
import pandas as pd
import xarray as xr

from pypsa._options import options

if TYPE_CHECKING:
    from pypsa import Network

SNAPSHOT_DIM = "snapshot"
PERIOD_LEVEL = "period"
FLAT = "flat"
MULTIINDEX = "multiindex"
AUTO = "auto"


def _linopy_uses_v1_semantics() -> bool:
    """Whether linopy's v1 arithmetic convention is active."""
    return linopy.options["semantics"] == "v1"


def resolve_model_snapshot_index() -> str:
    """Resolve the ``optimization.model_snapshot_index`` option.

    Returns
    -------
    str
        Either ``"flat"`` or ``"multiindex"``.

    """
    mode = options.optimization.model_snapshot_index
    if mode == AUTO:
        return FLAT if _linopy_uses_v1_semantics() else MULTIINDEX
    if mode not in (FLAT, MULTIINDEX):
        msg = (
            f"Invalid value {mode!r} for option 'optimization.model_snapshot_index'. "
            f"Must be one of {AUTO!r}, {FLAT!r} or {MULTIINDEX!r}."
        )
        raise ValueError(msg)
    return mode


def is_flat_snapshots(index: pd.Index | None) -> bool:
    """Whether ``index`` labels the snapshots by ``(period, timestep)`` tuples."""
    return (
        index is not None
        and not isinstance(index, pd.MultiIndex)
        and index.dtype == object
        and len(index) > 0
        and isinstance(index[0], tuple)
    )


def flatten_snapshots(index: pd.Index) -> pd.Index:
    """Convert a snapshot MultiIndex into its flat, tuple-labelled counterpart."""
    if not isinstance(index, pd.MultiIndex):
        return index
    flat = pd.Index(index.to_list(), dtype=object, tupleize_cols=False)
    flat.name = index.name or SNAPSHOT_DIM
    return flat


def unflatten_snapshots(
    index: pd.Index, names: list[str] | None = None, name: str | None = None
) -> pd.Index:
    """Convert a flat, tuple-labelled snapshot index back into a MultiIndex."""
    if not is_flat_snapshots(index):
        return index
    multi = pd.MultiIndex.from_tuples(index.to_list(), names=names)
    multi.name = name if name is not None else index.name
    return multi


def _level_coords(obj: xr.DataArray | xr.Dataset) -> dict[str, Any]:
    """Auxiliary snapshot level coordinates (``period``, ``timestep``) of ``obj``."""
    return {
        str(k): v
        for k, v in obj.coords.items()
        if k != SNAPSHOT_DIM and v.dims == (SNAPSHOT_DIM,)
    }


def flatten_snapshot_dim(obj: xr.DataArray | xr.Dataset) -> xr.DataArray | xr.Dataset:
    """Replace a MultiIndex ``snapshot`` dimension by its flat representation.

    The flat representation labels the ``snapshot`` dimension by the
    ``(period, timestep)`` tuples and carries the MultiIndex levels as
    auxiliary coordinates in their original order.
    """
    index = obj.indexes.get(SNAPSHOT_DIM)
    if not isinstance(index, pd.MultiIndex):
        return obj
    levels = [str(level) for level in index.names]
    # a coordinate of another MultiIndex cannot be reassigned on its own
    movable = [
        str(key)
        for key in obj.coords
        if str(key) != SNAPSHOT_DIM
        and str(key) not in levels
        and not isinstance(obj.indexes.get(key), pd.MultiIndex)
    ]
    coords: dict[str, Any] = {}
    # order the coordinates along the dimensions, the levels behind the snapshots
    for key in dict.fromkeys([str(d) for d in obj.dims] + movable):
        if key == SNAPSHOT_DIM:
            coords[SNAPSHOT_DIM] = flatten_snapshots(index)
            coords.update(
                {
                    level: (SNAPSHOT_DIM, index.get_level_values(level).to_numpy())
                    for level in levels
                }
            )
        elif key in movable:
            # pass an index rather than a DataArray, which xarray assigns first
            coords[key] = obj.indexes.get(key, obj.coords[key])
    # assigning appends, so drop the coordinates to keep their order
    obj = obj.drop_vars([SNAPSHOT_DIM, *levels, *movable])
    return obj.assign_coords(coords)


def restore_snapshot_dim(
    obj: xr.DataArray | xr.Dataset, names: list[str] | None = None
) -> xr.DataArray | xr.Dataset:
    """Replace a flat ``snapshot`` dimension by its MultiIndex representation.

    Inverse of [pypsa._snapshots.flatten_snapshot_dim]. The MultiIndex levels
    are taken from the auxiliary coordinates, or named ``names`` if ``obj``
    carries none.
    """
    index = obj.indexes.get(SNAPSHOT_DIM)
    if not is_flat_snapshots(index):
        return obj
    levels = _level_coords(obj)
    if levels:
        multi = pd.MultiIndex.from_arrays(
            [coord.to_numpy() for coord in levels.values()], names=list(levels)
        )
    else:
        multi = pd.MultiIndex.from_tuples(index.to_list(), names=names)
    multi.name = index.name
    obj = obj.drop_vars([SNAPSHOT_DIM, *levels])
    return obj.assign_coords(xr.Coordinates.from_pandas_multiindex(multi, SNAPSHOT_DIM))


def snapshot_dim_coords(obj: Any) -> Any:
    """The snapshot dimension coordinates of ``obj``, in its own representation.

    Suitable to restore the labels after a positional selection along the
    snapshot dimension.
    """
    index = obj.indexes[SNAPSHOT_DIM]
    if isinstance(index, pd.MultiIndex):
        return xr.Coordinates.from_pandas_multiindex(index, SNAPSHOT_DIM)
    return {SNAPSHOT_DIM: index, **_level_coords(obj)}


def snapshot_periods(obj: Any) -> Any:
    """The investment period of each snapshot of ``obj``."""
    index = obj.indexes[SNAPSHOT_DIM]
    if isinstance(index, pd.MultiIndex):
        return index.get_level_values(PERIOD_LEVEL).to_numpy()
    return obj.coords[PERIOD_LEVEL].to_numpy()


def any_per_period(obj: xr.DataArray) -> xr.DataArray:
    """Reduce the snapshot dimension to one value per investment period with ``any``.

    Works for both snapshot representations, as ``period`` is a MultiIndex level
    in one and an auxiliary coordinate in the other.
    """
    return obj.groupby(PERIOD_LEVEL).any()


def model_snapshots_are_flat(n: Network) -> bool:
    """Whether the model held by ``n`` labels snapshots in the flat representation."""
    m = n._model
    if m is None or "snapshots" not in m.parameters:
        return False
    return not isinstance(m.parameters.snapshots.to_index(), pd.MultiIndex)


def as_model_snapshots(n: Network, sns: pd.Index) -> pd.Index:
    """Convert network snapshots to the representation the model of ``n`` uses."""
    if model_snapshots_are_flat(n):
        return flatten_snapshots(sns)
    return sns


def _pandas_to_dataarray(
    obj: pd.Series | pd.DataFrame, names: list[str]
) -> xr.DataArray:
    """Convert pandas data to a DataArray, the way linopy labels the axes.

    An axis holding the snapshots is named after the snapshot dimension, which
    pandas operations tend to lose on a MultiIndex.
    """
    dims = [
        SNAPSHOT_DIM
        if isinstance(axis, pd.MultiIndex) and list(axis.names) == names
        else (axis.name or f"dim_{i}")
        for i, axis in enumerate(obj.axes)
    ]
    return xr.DataArray(obj, dims=dims)


def as_model_array(n: Network, obj: Any) -> Any:
    """Convert snapshot-indexed data to the representation the model of ``n`` uses.

    Pandas data is converted to an [xarray.DataArray][] first, the way linopy
    would. Returns ``obj`` unchanged if the model keeps the snapshot MultiIndex.
    """
    if not model_snapshots_are_flat(n):
        return obj
    if isinstance(obj, pd.Series | pd.DataFrame):
        obj = _pandas_to_dataarray(obj, list(n.snapshots.names))
    return flatten_snapshot_dim(obj)


def as_network_snapshots(n: Network, sns: pd.Index) -> pd.Index:
    """Convert model snapshots back to the representation ``n`` uses."""
    if is_flat_snapshots(sns):
        return unflatten_snapshots(
            sns, names=list(n.snapshots.names), name=n.snapshots.name
        )
    return sns
