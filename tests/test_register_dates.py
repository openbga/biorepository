from datetime import UTC, datetime

import pytest
from django.core.exceptions import ValidationError

from core.register_dates import RegisterUntilField


@pytest.mark.parametrize(
    "timestamp",
    [
        "2026-11-01",
        "2026-11-01T01:30:00",
        "2026-11-01 01:30:00-04:00",
        "2026-02-30T01:30:00Z",
        "2026-11-01T01:30:00+01:60",
        "2026-11-01T01:30:00.1234567-04:00",
    ],
)
def test_register_cutoff_rejects_invalid_instants(timestamp):
    with pytest.raises(ValidationError, match="with a UTC offset"):
        RegisterUntilField("Up to", "Records").clean(timestamp)


@pytest.mark.parametrize(
    "timestamp", ["2026-11-01T05:30:00.123456Z", "2026-11-01T01:30:00.123456-04:00"]
)
def test_register_cutoff_preserves_the_exact_instant(timestamp):
    field = RegisterUntilField("Up to", "Records")
    cutoff = field.clean(timestamp)
    assert cutoff == datetime(2026, 11, 1, 5, 30, 0, 123456, tzinfo=UTC)
    assert cutoff.isoformat() == timestamp.replace("Z", "+00:00")
