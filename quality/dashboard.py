"""Quality queues built from the deviation and training registers' filters."""

from django.core.exceptions import PermissionDenied
from django.db.models import Count, Min
from django.urls import reverse

from accounts.roles import has_role

from . import deviation_services, training_services
from .deviation_lists import deviation_selection
from .training_forms import FilterForm as TrainingFilterForm
from .training_lists import BENCH_TRAINING_FILTERS, filter_training


def bench_training(user):
    try:
        rows = training_services.training_records(actor=user)
    except PermissionDenied:
        return []

    params = BENCH_TRAINING_FILTERS
    due = filter_training(rows, TrainingFilterForm(params), "", actor=user).aggregate(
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


def manager_decisions(user):
    if not has_role(user, *deviation_services.MANAGE_ROLES):
        return []
    params = {"awaiting_me": "on"}
    _, _, rows = deviation_selection(actor=user, params=params)
    return [
        {
            "key": "deviation_review",
            "label": "Deviations awaiting my review",
            "url": reverse("quality:deviation-list", query=params),
            "tone": "progress",
            **rows.aggregate(count=Count("pk"), oldest_at=Min("submitted_at")),
        }
    ]


def manager_risks(user):
    if not has_role(user, *training_services.MANAGE_ROLES):
        return []
    training = training_services.training_records(actor=user)
    risks = []
    for due_filter, date_field, label in (
        ("assignment_overdue", "due_on", "Training assignments overdue"),
        ("renewal_overdue", "renewal_due", "Training renewals overdue"),
    ):
        params = {"due": due_filter}
        rows = filter_training(training, TrainingFilterForm(params), "", actor=user)
        risks.append(
            {
                "key": f"training_{due_filter}",
                "label": label,
                "url": reverse("quality:training-list", query=params),
                "tone": "warning",
                **rows.aggregate(count=Count("pk"), due_on=Min(date_field)),
            }
        )
    return risks
