"""The bench dashboard's training queue, using the training register's filters."""

from django.core.exceptions import PermissionDenied
from django.db.models import Count, Min
from django.urls import reverse

from .training_forms import FilterForm
from .training_lists import BENCH_TRAINING_FILTERS, filter_training
from .training_services import training_records


def bench_training(user):
    try:
        rows = training_records(actor=user)
    except PermissionDenied:
        return []

    params = BENCH_TRAINING_FILTERS
    due = filter_training(rows, FilterForm(params), "", actor=user).aggregate(
        count=Count("pk"), due_on=Min("applicable_due_on")
    )
    return [
        {
            "key": "my_training",
            "label": "My training due",
            **due,
            "url": reverse("quality:training-list", query=params),
            "oldest_at": None,
            "note": "Overdue or due in the next 30 days, including renewals.",
            "tone": "warning",
        }
    ]
