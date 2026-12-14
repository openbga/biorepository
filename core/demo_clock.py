"""The clock of the demonstration seeds (`seed_demo`): how they record history in the past.

The services and the models' time defaults record "now". A seed that needs earlier history runs
them under `recorded_at`, so each record, its timeline and its audit events carry the earlier
time together. A backdated action must only use records that were themselves recorded by then;
distribution/tests/test_seed.py checks every backdated audit event against that.
"""

from contextlib import contextmanager
from unittest import mock

from django.utils import timezone

# The demo accounts (seed_demo) and the shared catalogues every request refers to (specimen types
# and consent scope categories, distribution.seed.seed_foundation) are recorded this many days
# before the seed when it first creates them: before every backdated step of any seed.
FOUNDED_DAYS = 200


@contextmanager
def recorded_at(moment):
    """Run the services as if the clock read `moment` (and advanced from there in real time).

    Demonstration seeding only. The services and the models' time defaults all read
    `django.utils.timezone.now`, which reads the `datetime` class this replaces for the block."""
    real = timezone.datetime
    offset = moment - timezone.now()

    class Shifted(real):
        @classmethod
        def now(cls, tz=None):
            return real.now(tz) + offset

    with mock.patch.object(timezone, "datetime", Shifted):
        yield
