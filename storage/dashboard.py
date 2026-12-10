"""Storage capacity on the manager dashboard."""

from fractions import Fraction
from heapq import nsmallest

from django.urls import reverse

from accounts.roles import require_role

from .pathbar import census
from .services import MANAGE_ROLES


def _share_label(share):
    """Keep fully occupied and fully free units distinct when displaying a rounded share."""
    if 0 < share < Fraction(1, 100):
        return "Less than 1% free"
    if Fraction(99, 100) < share < 1:
        return "More than 99% free"
    return f"{share:.0%} free"


def manager_storage(user):
    """Build the path bar and the five units with the least free space from the same census."""
    require_role(user, *MANAGE_ROLES)
    readings = census(actor=user)
    # Units without installed positions have no free share. Unique unit codes break ties.
    shares = (
        (Fraction(unit["free"], unit["positions"]), unit["code"], unit)
        for unit in readings
        if unit["positions"]
    )
    capacity = [
        {
            "code": code,
            "path": unit["path"],
            "free": unit["free"],
            "installed": unit["positions"],
            "share": _share_label(share),
            "url": reverse("storage:free-position-list", query={"unit": unit["id"]}),
        }
        for share, code, unit in nsmallest(5, shares)
    ]
    return {"storage_census": readings, "capacity": capacity}
