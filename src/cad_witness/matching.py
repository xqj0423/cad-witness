"""Reconcile two independent hole observations and enumerate near-optimal assignments."""

from __future__ import annotations

import math
from collections.abc import Iterator
from dataclasses import dataclass
from decimal import Decimal
from graphlib import CycleError, TopologicalSorter

import numpy as np
from scipy.optimize import linear_sum_assignment

from .constants import DUAL_SOURCE_CONFLICT_THRESHOLD_MM, TIE_EPS_MM, is_measured_z_axis
from .observations import RECESSED_KINDS, RawHoleObservation, WorkerAHole, recess_agrees

MAX_TIED_ASSIGNMENTS = 64
CONFLICT_LIMIT = Decimal(str(DUAL_SOURCE_CONFLICT_THRESHOLD_MM))
Pairing = tuple[tuple[int, int], ...]


class HoleMatchingError(ValueError):
    """The observations cannot support an unambiguous hole judgment."""


@dataclass(frozen=True)
class ObservedHole:
    a_index: int
    b_index: int
    a: WorkerAHole
    b: RawHoleObservation


def within_source_xy(a: tuple[float, float], b: tuple[float, float]) -> bool:
    dx, dy = (Decimal(str(x)) - Decimal(str(y)) for x, y in zip(a, b, strict=True))
    return dx * dx + dy * dy <= CONFLICT_LIMIT**2


def _compatible(a: WorkerAHole, b: RawHoleObservation) -> bool:
    return (
        within_source_xy((a.x, a.y), b.center_xy_mm)
        and a.type == b.kind
        and (b.kind not in RECESSED_KINDS or recess_agrees(a, b))
        and abs(Decimal(str(a.bore_diameter_mm)) - Decimal(str(b.diameter_mm))) <= CONFLICT_LIMIT
        and (
            a.type != "blind"
            or (a.opening == b.opening and abs(Decimal(str(a.depth)) - Decimal(str(b.depth_mm))) <= CONFLICT_LIMIT)
        )
    )


def reconcile_holes(a: list[WorkerAHole], b: list[RawHoleObservation]) -> list[ObservedHole]:
    for h in a:
        if h.type in RECESSED_KINDS:
            if not h.through or len(h.stages or ()) != 2:
                raise HoleMatchingError(f"{h.type} requires a two-stage through bore")
        elif h.type not in {"through", "blind"} or len(h.stages or ()) != 1:
            raise HoleMatchingError("Worker A did not identify a supported bore structure")
        if not is_measured_z_axis(h.axis):
            raise HoleMatchingError("Worker A hole axis is not vertical")
    if len(a) != len(b):
        raise HoleMatchingError("Worker A and B hole counts conflict: check coaxial walls and annular shoulders")
    if any(
        h.kind not in {"through", "blind", *RECESSED_KINDS}
        or not h.is_full_360
        or not h.continuous_axial_wall
        or not is_measured_z_axis(h.axis)
        for h in b
    ):
        raise HoleMatchingError("Worker B hole is outside the continuous vertical bore scope")
    if not a:
        return []
    xy_a = [(h.x, h.y) for h in a]
    xy_b = [h.center_xy_mm for h in b]
    for centers in (xy_a, xy_b):
        if any(within_source_xy(xy, y) for i, xy in enumerate(centers) for y in centers[:i]):
            raise HoleMatchingError("Two holes within 0.001 mm in one worker make source pairing ambiguous")
    costs = [
        [math.dist(xy_a[i], xy_b[j]) + abs(h.bore_diameter_mm - k.diameter_mm) for j, k in enumerate(b)]
        for i, h in enumerate(a)
    ]
    rows, columns = linear_sum_assignment(costs)
    pairs = []
    for i, j in zip(rows.tolist(), columns.tolist(), strict=True):
        h, k = a[i], b[j]
        if not _compatible(h, k):
            raise HoleMatchingError("Worker A and B disagree on hole geometry, stages, angle or opening")
        pairs.append(ObservedHole(i, j, h, k))
    # An alternating cycle means another one-to-one pairing is compatible.
    alternatives = {p.a_index: [q.a_index for q in pairs if q is not p and _compatible(p.a, q.b)] for p in pairs}
    try:
        tuple(TopologicalSorter(alternatives).static_order())
    except CycleError as exc:
        raise HoleMatchingError("Multiple compatible Worker A to Worker B hole pairings") from exc
    return pairs


def tied_assignments(costs: list[list[float]]) -> tuple[float, Iterator[Pairing]]:
    """Enumerate maximum-cardinality assignments within TIE_EPS_MM of the optimum.

    At each branch an exact linear assignment on the suffix bounds the best
    possible completion. No engineering tolerance removes a candidate edge.
    """
    matrix = np.asarray(costs, dtype=float)
    transposed = matrix.shape[0] > matrix.shape[1]
    if transposed:
        matrix = matrix.T
    height, width = matrix.shape
    rows, columns = linear_sum_assignment(matrix)
    optimum = math.fsum(matrix[i, j] for i, j in zip(rows, columns, strict=True))
    ceiling = optimum + TIE_EPS_MM

    def choices(chosen: tuple[int, ...], free: tuple[int, ...]) -> Iterator[tuple[tuple[int, ...], tuple[int, ...]]]:
        row = len(chosen)
        for column in free:
            remaining = tuple(candidate for candidate in free if candidate != column)
            partial = (*chosen, column)
            terms = [matrix[i, j] for i, j in enumerate(partial)]
            if row + 1 < height:
                suffix = matrix[row + 1 :, remaining]
                left, right = linear_sum_assignment(suffix)
                terms.extend(suffix[i, j] for i, j in zip(left, right, strict=True))
            if math.fsum(terms) <= ceiling:
                yield partial, remaining

    def search() -> Iterator[Pairing]:
        stack = [choices((), tuple(range(width)))]
        while stack:
            branch = next(stack[-1], None)
            if branch is None:
                stack.pop()
                continue
            chosen, free = branch
            if len(chosen) == height:
                yield tuple(sorted((j, i) if transposed else (i, j) for i, j in enumerate(chosen)))
            else:
                stack.append(choices(chosen, free))

    return optimum, search()
