"""Find multi-party swaps: circles in the graph of pending swap requests.

Plain Python with no database, so it can be tested on its own and reused by any booking system.

The graph: every unit is a node, and every pending request is an arrow (an "edge") from the unit the
student holds to the one they want. A unit is what a student gives up or gains as one thing: a tuple of
offering ids, such as (theory, lab) or a single (offering,). Two units are the same only if every part is,
so a theory class with another of its labs is a different unit.

A circle such as X -> Y -> Z -> X is a swap that works: each student moves along their arrow, so every
unit in the circle loses one student and gains one, and no seat count changes. A two-way swap is just a
circle of length 2: X -> Y -> X. A student may have several requests pending, but can only make one move
at a time, so no student appears twice in a circle.
"""

from collections import defaultdict, deque
from dataclasses import dataclass

Unit = tuple[int, ...]


@dataclass(frozen=True)
class SwapEdge:
    """One pending request: "I hold from_unit, I want to_unit"."""

    request_id: int
    student_id: int
    from_unit: Unit
    to_unit: Unit


def find_cycle(new: SwapEdge, pending: list[SwapEdge], max_length: int = 5) -> list[SwapEdge] | None:
    """Return the shortest circle that includes `new` and no student twice, or None if there is none.

    The circle is returned as [new, e2, ..., ek]: each edge's to_unit is the next edge's from_unit,
    and ek.to_unit is new.from_unit. It has at most `max_length` edges.

    `pending` must be ordered oldest first. Among edges leaving the same unit, older ones are tried
    first, so among equally short circles the older requests win. `new` may appear in `pending`; it
    is ignored there.
    """
    start, goal = new.to_unit, new.from_unit
    leaving = _useful_edges(new.student_id, pending, max_length)
    distance = _distances_to(goal, leaving)
    if start not in distance:
        return None

    def search(unit: Unit, steps: int, path: list[SwapEdge], students: set[int]) -> bool:
        """Extend path from unit to goal in exactly `steps` edges. On failure path is left as it was."""
        if steps == 0:
            return unit == goal
        for edge in leaving[unit]:
            if edge.student_id in students or distance.get(edge.to_unit, steps) > steps - 1:
                continue  # already moving, or too far from the goal for the steps left
            path.append(edge)
            if search(edge.to_unit, steps - 1, path, students | {edge.student_id}):
                return True
            path.pop()
        return False

    # Try every circle of the shortest possible length, then one longer, and so on, so the first one
    # found is as short as possible. A plain breadth-first search isn't enough: it remembers one way to
    # reach each unit, and that way may use a student who is needed again later.
    for steps in range(distance[start], max_length):
        path = [new]
        if search(start, steps, path, {new.student_id}):
            return path
    return None


def _useful_edges(
    new_student: int, pending: list[SwapEdge], max_length: int
) -> dict[Unit, list[SwapEdge]]:
    """The edges a circle could need, by the unit they leave, oldest first.

    Edges between the same two units are interchangeable except for their student. The rest of a
    circle uses fewer than max_length students, so among the oldest max_length students asking for
    the same trade there is always one it doesn't use. Dropping the others keeps the search fast
    when many students want the same thing.
    """
    leaving = defaultdict(list)
    students_asking = defaultdict(set)  # (from_unit, to_unit) -> students whose edge is kept
    for edge in pending:
        asking = students_asking[edge.from_unit, edge.to_unit]
        if edge.student_id == new_student or edge.student_id in asking or len(asking) == max_length:
            continue
        asking.add(edge.student_id)
        leaving[edge.from_unit].append(edge)
    return leaving


def _distances_to(goal: Unit, leaving: dict[Unit, list[SwapEdge]]) -> dict[Unit, int]:
    """How many edges each unit is from the goal at best, ignoring students (breadth-first, backwards)."""
    arriving = defaultdict(set)  # unit -> units with an edge to it
    for from_unit, edges in leaving.items():
        for edge in edges:
            arriving[edge.to_unit].add(from_unit)

    distance = {goal: 0}
    queue = deque([goal])
    while queue:
        unit = queue.popleft()
        for earlier in arriving[unit]:
            if earlier not in distance:
                distance[earlier] = distance[unit] + 1
                queue.append(earlier)
    return distance
