"""Find multi-party swaps: cycles in the graph of pending swap requests.

Plain Python with no database, so it can be tested on its own and reused by any booking system.

The graph: every offering is a node, and every pending request is an arrow (an "edge") from the
offering the student holds to the one they want. A cycle such as X -> Y -> Z -> X is a swap that
works: each student moves along their arrow, so every offering in the cycle loses one student and
gains one, and no seat count changes. A two-way swap is just a cycle of length 2: X -> Y -> X.
"""

from collections import defaultdict, deque
from dataclasses import dataclass


@dataclass(frozen=True)
class SwapEdge:
    """One pending request: "I hold from_offering, I want to_offering"."""

    request_id: int
    from_offering: int
    to_offering: int


def find_cycle(new: SwapEdge, pending: list[SwapEdge], max_length: int = 5) -> list[SwapEdge] | None:
    """Return the shortest cycle that includes `new`, or None if there is none.

    The cycle is returned as [new, e2, ..., ek]: each edge's to_offering is the next edge's
    from_offering, and ek.to_offering is new.from_offering. It has at most `max_length` edges.

    `pending` must be ordered oldest first. Among edges leaving the same offering, older ones are
    tried first, so among equally short cycles the older requests win. `new` may appear in
    `pending`; it is ignored there.

    Assumes each student has at most one usable pending request per course (the caller expires
    stale requests first), so a cycle never contains the same student twice.
    """
    if max_length < 2:
        return None

    leaving = defaultdict(list)  # offering -> edges leaving it, oldest first
    for edge in pending:
        if edge.request_id != new.request_id:
            leaving[edge.from_offering].append(edge)

    # Breadth-first search from where `new` leads, looking for a way back to where it starts.
    # Breadth-first explores every 1-step path, then every 2-step path, and so on, so the first
    # time it reaches the goal, the path is as short as possible.
    start, goal = new.to_offering, new.from_offering
    came_by = {start: None}  # offering -> the edge we arrived by (also marks it as visited)
    steps = {start: 0}  # offering -> number of edges from start
    queue = deque([start])

    while queue:
        offering = queue.popleft()
        if steps[offering] == max_length - 1:
            continue  # one more edge would make the cycle longer than max_length
        for edge in leaving[offering]:
            nxt = edge.to_offering
            if nxt in came_by:
                continue  # already reached by a path at least as short
            came_by[nxt] = edge
            steps[nxt] = steps[offering] + 1
            if nxt == goal:
                return [new, *_path(came_by, start, goal)]
            queue.append(nxt)

    return None


def _path(came_by: dict, start: int, goal: int) -> list[SwapEdge]:
    """Walk the arrival edges back from goal to start, then return them in forward order."""
    path = []
    offering = goal
    while offering != start:
        edge = came_by[offering]
        path.append(edge)
        offering = edge.from_offering
    path.reverse()
    return path
