"""Full-queryset training search and due-date filters in repository local time."""

from datetime import timedelta

from django.db.models import Case, Q, When
from django.utils import timezone

from core.grids import GridRequest

from .models import TrainingRecord

DUE_HORIZON_DAYS = 30
BENCH_TRAINING_FILTERS = {"mine": "on", "due": "overdue_or_next_30_days"}

COLUMNS = {
    "number": "pk",
    "trainee": "trainee__username",
    "topic": "topic",
    "status": "status",
    "due": "due_on",
    "completed": "completed_on",
    "renewal": "renewal_due",
    "updated": "updated_at",
}


def training_grid(params):
    grid = GridRequest.parse(params, COLUMNS, "-updated")
    if "\x00" in grid.query:
        raise ValueError("Search contains an invalid character. Enter the search again.")
    return grid


def applied_filters(form, query):
    return {key: value for key, value in {**form.cleaned_data, "q": query}.items() if value}


def filter_training(rows, form, query, *, actor):
    if not form.is_valid():
        return rows.none()
    if selected_status := form.cleaned_data["status"]:
        rows = rows.filter(status=selected_status)
    if form.cleaned_data["mine"]:
        rows = rows.filter(trainee=actor)

    today = timezone.localdate()
    due = form.cleaned_data["due"]
    status = TrainingRecord.Status
    match due:
        case "assignment_overdue":
            rows = rows.filter(status=status.ASSIGNED, due_on__lt=today)
        case "renewal_overdue":
            rows = rows.filter(status=status.COMPLETED, renewal_due__lt=today)
        case "next_30_days" | "overdue_or_next_30_days":
            until = today + timedelta(days=DUE_HORIZON_DAYS)
            rows = rows.annotate(
                applicable_due_on=Case(
                    When(status=status.ASSIGNED, then="due_on"),
                    When(status=status.COMPLETED, then="renewal_due"),
                )
            ).filter(applicable_due_on__lte=until)
            if due == "next_30_days":
                rows = rows.filter(applicable_due_on__gte=today)

    if query:
        predicate = (
            Q(topic__icontains=query)
            | Q(procedure_reference__icontains=query)
            | Q(trainee__username__icontains=query)
            | Q(trainee__first_name__icontains=query)
            | Q(trainee__last_name__icontains=query)
        )
        number = query.upper().removeprefix("TRN-")
        if number.isdecimal() and len(number) <= 15:
            predicate |= Q(pk=int(number))
        rows = rows.filter(predicate)
    return rows
