"""Unit tests for the cycle search. Plain Python: no database, no API."""

import pytest

from cycles import SwapEdge, find_cycle

# Offerings are just numbers here; names make the tests easier to read.
X, Y, Z, W, V, U = 1, 2, 3, 4, 5, 6


def edge(request_id, from_offering, to_offering):
    return SwapEdge(request_id, from_offering, to_offering)


NEW = edge(100, X, Y)  # the request that just arrived: X -> Y


def ids(cycle):
    return None if cycle is None else [e.request_id for e in cycle]


def test_no_pending_requests():
    assert find_cycle(NEW, []) is None


def test_two_way_swap():
    assert ids(find_cycle(NEW, [edge(1, Y, X)])) == [100, 1]


def test_three_way_swap():
    pending = [edge(1, Y, Z), edge(2, Z, X)]

    assert ids(find_cycle(NEW, pending)) == [100, 1, 2]


def test_same_direction_is_not_a_swap():
    assert find_cycle(NEW, [edge(1, X, Y)]) is None


def test_path_that_never_comes_back():
    assert find_cycle(NEW, [edge(1, Y, Z), edge(2, Z, W)]) is None


def test_loop_that_does_not_include_the_new_request():
    # Y and Z want each other's seats, but nobody leads back to X.
    assert find_cycle(NEW, [edge(1, Y, Z), edge(2, Z, Y)]) is None


def test_shorter_cycle_wins_over_older_requests():
    # The 3-way route uses older requests, but the 2-way swap involves fewer students.
    pending = [edge(1, Y, Z), edge(2, Z, X), edge(3, Y, X)]

    assert ids(find_cycle(NEW, pending)) == [100, 3]


@pytest.mark.parametrize("long_route_listed_first", [True, False])
def test_shortest_cycle_wins_whatever_the_order(long_route_listed_first):
    # Two ways back to X that split right after Y. Only a breadth-first search is sure to
    # return the short one: a depth-first search follows one branch to the end first.
    long_route = [edge(1, Y, Z), edge(2, Z, V), edge(3, V, X)]  # X->Y->Z->V->X: 4 students
    short_route = [edge(4, Y, W), edge(5, W, X)]  # X->Y->W->X: 3 students
    if long_route_listed_first:
        pending = long_route + short_route
    else:
        pending = short_route + long_route

    assert ids(find_cycle(NEW, pending)) == [100, 4, 5]


def test_oldest_request_wins_among_equals():
    pending = [edge(1, Y, X), edge(2, Y, X)]

    assert ids(find_cycle(NEW, pending)) == [100, 1]


def test_dead_end_is_skipped():
    # The oldest request out of Y leads nowhere; the search must still find the way via Z.
    pending = [edge(1, Y, W), edge(2, Y, Z), edge(3, Z, X)]

    assert ids(find_cycle(NEW, pending)) == [100, 2, 3]


def test_new_request_listed_in_pending_is_ignored():
    # The database will hand back the new request too, since it was just inserted.
    assert ids(find_cycle(NEW, [NEW, edge(1, Y, X)])) == [100, 1]


def five_way_ring():
    """Y -> Z -> W -> V -> X: with NEW (X -> Y) that's a cycle of 5."""
    return [edge(1, Y, Z), edge(2, Z, W), edge(3, W, V), edge(4, V, X)]


def test_cycle_of_exactly_max_length_is_found():
    assert ids(find_cycle(NEW, five_way_ring(), max_length=5)) == [100, 1, 2, 3, 4]


def test_cycle_longer_than_max_length_is_not_found():
    assert find_cycle(NEW, five_way_ring(), max_length=4) is None


def test_six_way_cycle_is_beyond_the_default_limit():
    pending = [edge(1, Y, Z), edge(2, Z, W), edge(3, W, V), edge(4, V, U), edge(5, U, X)]

    assert find_cycle(NEW, pending) is None
    assert ids(find_cycle(NEW, pending, max_length=6)) == [100, 1, 2, 3, 4, 5]


def test_every_offering_loses_one_student_and_gains_one():
    """The property that keeps seat counts unchanged, checked on a found cycle."""
    pending = [edge(1, Y, Z), edge(2, Z, W), edge(3, W, X), edge(4, Z, V)]

    cycle = find_cycle(NEW, pending)

    leaving = sorted(e.from_offering for e in cycle)
    arriving = sorted(e.to_offering for e in cycle)
    assert leaving == arriving
    assert len(set(leaving)) == len(cycle)  # no offering appears twice
