"""The active branch of the storage map, in recorded slot order."""

from collections import defaultdict

from django.db.models import Q

from accounts.roles import require_role

from . import lists, pathbar, queries, services
from .models import MAX_DEPTH, Box, LayoutNode

# At most one full location's worth of box slots in a drawing. A wider bank
# gets a branch selector instead of loading every sibling's boxes and counts.
DRAWING_SLOTS = services.MAX_SLOTS


def slots(capacity, used):
    """Recorded slot numbers with gaps only where the parent defines a capacity."""
    if capacity is None:  # Unit slots can be sparse, up to one million.
        return [(item.slot, item) for item in used]
    by_slot = {item.slot: item for item in used}
    return [(slot, by_slot.get(slot)) for slot in range(1, capacity + 1)]


def _levels(unit, chain):
    """Show each branch choice down to a bank of shelves that can be drawn together."""
    children = defaultdict(list)
    nodes = LayoutNode.objects.filter(unit=unit, is_active=True).filter(
        Q(parent=None) | Q(parent__in=chain)
    )
    for item in nodes.order_by("slot"):
        children[item.parent_id].append(item)

    branches = []
    parent = None
    for current in [*chain, None]:
        siblings = children[parent.pk if parent else None]
        if (
            all(s.box_slots for s in siblings)
            and sum(s.box_slots for s in siblings) <= DRAWING_SLOTS
        ):
            return branches, slots(parent.child_slots if parent else None, siblings)
        branches.append((siblings, current))
        if current is None:  # An empty subtree with several branches to explore.
            return branches, []
        if current.box_slots:
            return branches, [(current.slot, current)]
        if current.depth < MAX_DEPTH:
            current.child_kind = next(iter(services.CHILD_KINDS[current.kind]))
            current.free_slot = next(
                (i for i, child in slots(current.child_slots, children[current.pk]) if not child),
                None,
            )
        parent = current


def _tiers(rows):
    """One query for all visible boxes, including their capacity counts."""
    shelves = [shelf for _, shelf in rows if shelf]
    by_shelf = defaultdict(list)
    for box in lists.boxes().filter(is_active=True, node__in=shelves):
        by_shelf[box.node_id].append(box)
    return [
        (number, shelf, slots(shelf.box_slots, by_shelf[shelf.pk]) if shelf else [])
        for number, shelf in rows
    ]


def map_layout(*, actor, unit=None, node=None, box=None, item=None):
    require_role(actor, *services.READ_ROLES)
    units = list(
        lists.units().filter(is_active=True).order_by("room__site__code", "room__code", "code")
    )
    flagged = pathbar.units_with_open_excursions()
    for row in units:
        row.temperature = pathbar.temperature(row.nominal_temperature)
        row.excursion = row.pk in flagged
    if not units:
        return {}
    if item:
        box = item.position.box
    if box:
        node = box.node
    if node or unit:
        unit_id = node.unit_id if node else unit.pk
        unit = next((u for u in units if u.pk == unit_id), None)
        if not unit:  # Retired during this read. The view checks the storage revision.
            return {}
    else:
        unit = max(units, key=lambda u: u.installed)

    if not box:
        boxes = Box.objects.filter(is_active=True, node__is_active=True, node__unit=unit)
        if node:
            boxes = boxes.filter(queries.within_node("node", node))
        box = boxes.select_related("node").order_by("node__path", "slot").first()
        if box:
            node = box.node

    chain = services.node_chain(node) if node else []
    branches, rows = _levels(unit, chain)
    tiers = _tiers(rows)
    # Match by identity. A different box could have taken that slot during a move.
    selected = next((b for _, _, row in tiers for _, b in row if b and b == box), None)
    position = item.position if item and selected else None
    path = services.build_path(unit=unit, nodes=chain, box=selected, position=position)
    return {
        "units": units,
        "unit": unit,
        "node": node,
        "branches": branches,
        "tier_parent": branches[-1][1] if branches else None,
        "tiers": tiers,
        "box": selected,
        "mapped_position": position,
        "storage_path": pathbar.levels(path),
    }
