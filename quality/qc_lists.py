"""The quality control results register: its filters and the one authorized selection behind
the page and its CSV (product.md § 8.4 "Where it shows").

One row per result, read from its current version: the value, unit, measurement time and
performer as recorded or last corrected. A numeric range compares exact decimals and applies only
within one selected numeric test and one recorded unit, because a result keeps the unit it was
recorded with and a test's unit can be corrected later."""

import re
from decimal import Decimal

from django import forms
from django.core.paginator import Paginator
from django.db.models import F, Q

from core.grids import GridRequest
from core.register_dates import RegisterDateField, on_local_dates, validate_date_range
from specimens.models import SpecimenType

from . import qc_services as services
from .models import QC_MAX_PLACES, QualityResultVersion, QualityTest

COLUMNS = {
    "specimen": "specimen__accession",
    "test": "test__code",
    "value": "current__value",
    "measured": "current__measured_at",
    "recorded": "recorded_at",
}
DEFAULT_SORT = "-measured"
NO_UNIT = "none"
UNIT_PREFIX = "u:"
BOUND_LENGTH = 40
# A bound as staff type it: the stored shape (12 digits before the point, at most 6 after).
BOUND = re.compile(
    rf"\A[+-]?[0-9]{{1,{services.INTEGER_DIGITS}}}(?:\.[0-9]{{1,{QC_MAX_PLACES}}})?\Z"
)
STATUS_CHOICES = [("", "Any status"), ("in_effect", "In effect"), ("withdrawn", "Withdrawn")]


class TestFilterField(forms.ModelChoiceField):
    def label_from_instance(self, obj):
        return f"{obj.name} {obj.code}"


class SpecimenTypeFilterField(forms.ModelChoiceField):
    def label_from_instance(self, obj):
        return f"{obj.name} {obj.code}"


def unit_value(unit):
    """The filter value of a recorded unit ("" is No unit)."""
    return f"{UNIT_PREFIX}{unit}" if unit else NO_UNIT


def recorded_unit(value):
    """The recorded unit a filter value names ("" for No unit), or None for any unit."""
    if not value:
        return None
    return "" if value == NO_UNIT else value.removeprefix(UNIT_PREFIX)


def unit_choices():
    """The units recorded on numeric results, then No unit when a result has none."""
    units = set(
        QualityResultVersion.objects.filter(result__test__kind=QualityTest.Kind.NUMERIC)
        .values_list("unit", flat=True)
        .distinct()
    )
    choices = [(unit_value(unit), unit) for unit in sorted(units - {""}, key=str.casefold)]
    if "" in units:
        choices.append((NO_UNIT, "No unit"))
    return [("", "Any unit"), *choices]


class BoundField(forms.CharField):
    """A numeric range bound: an exact decimal, never a float."""

    def __init__(self, label):
        super().__init__(
            label=label,
            required=False,
            max_length=BOUND_LENGTH,
            # The house NumberInput: a text field (the exact string is submitted) that shows the
            # selected unit as an addon.
            widget=forms.NumberInput(attrs={"inputmode": "decimal"}),
        )

    def clean(self, value):
        text = super().clean(value).strip()
        if not text:
            return None
        if not BOUND.match(text):
            raise forms.ValidationError(
                f"Enter a number such as 12.5 or -0.75, with at most "
                f"{services.INTEGER_DIGITS} digits before the point and {QC_MAX_PLACES} after it.",
                code="invalid",
            )
        return Decimal(text)


class ResultFilterForm(forms.Form):
    test = TestFilterField(
        label="Test",
        queryset=QualityTest.objects.order_by("code"),
        required=False,
        empty_label="Any test",
    )
    specimen_type = SpecimenTypeFilterField(
        label="Specimen type",
        queryset=SpecimenType.objects.order_by("code"),
        required=False,
        empty_label="Any type",
    )
    status = forms.ChoiceField(label="Status", choices=STATUS_CHOICES, required=False)
    unit = forms.ChoiceField(
        label="Unit",
        required=False,
        help_text="The unit a result was recorded in. A value range needs one.",
    )
    value_min = BoundField("Value from")
    value_max = BoundField("Value to")
    measured_from = RegisterDateField("Measured from")
    measured_to = RegisterDateField("Measured to")

    INLINE = ("test", "specimen_type", "status")
    MORE = ("unit", "value_min", "value_max", "measured_from", "measured_to")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["unit"].choices = unit_choices()
        hint = "Within the selected numeric test and unit; both ends included."
        self.fields["value_min"].help_text = hint
        self.fields["value_max"].help_text = hint
        chosen = self.data.get("unit", "") if self.is_bound else ""
        if chosen.startswith(UNIT_PREFIX):
            for name in ("value_min", "value_max"):
                self.fields[name].widget.attrs["unit"] = chosen.removeprefix(UNIT_PREFIX)

    def clean(self):
        cleaned = super().clean()
        validate_date_range(self, "measured_from", "measured_to")
        low, high = cleaned.get("value_min"), cleaned.get("value_max")
        if low is None and high is None:
            return cleaned
        test, unit = cleaned.get("test"), recorded_unit(cleaned.get("unit"))
        field = "value_min" if low is not None else "value_max"
        if "test" in self.errors or "unit" in self.errors:
            return cleaned
        if test is None or not test.is_numeric:
            self.add_error(field, "Choose a numeric test to filter by value.")
        elif unit is None:
            self.add_error(field, "Choose the unit the values are in to filter by value.")
        elif low is not None and high is not None and low > high:
            self.add_error("value_max", "The upper value is below the lower value.")
        return cleaned


def result_selection(*, actor, params):
    """(grid, form, rows) for the register and its CSV; rows is empty while the filters are
    invalid. Raises ValueError for a search the register refuses."""
    rows = services.result_register(actor=actor)
    grid = GridRequest.parse(params, COLUMNS, DEFAULT_SORT)
    if "\x00" in grid.query:
        raise ValueError("Search contains an invalid character. Enter the search again.")
    form = ResultFilterForm(params)
    if not form.is_valid():
        return grid, form, rows.none()
    cleaned = form.cleaned_data
    if test := cleaned["test"]:
        rows = rows.filter(test=test)
    if specimen_type := cleaned["specimen_type"]:
        rows = rows.filter(specimen__specimen_type=specimen_type)
    if cleaned["status"] == "in_effect":
        rows = rows.exclude(current__action=QualityResultVersion.Action.WITHDRAWN)
    elif cleaned["status"] == "withdrawn":
        rows = rows.filter(current__action=QualityResultVersion.Action.WITHDRAWN)
    if (unit := recorded_unit(cleaned["unit"])) is not None:
        rows = rows.filter(test__kind=QualityTest.Kind.NUMERIC, current__unit=unit)
    # The form refuses a bound without one numeric test and one unit, so a range never mixes
    # tests or units.
    if cleaned["value_min"] is not None:
        rows = rows.filter(current__value__gte=cleaned["value_min"])
    if cleaned["value_max"] is not None:
        rows = rows.filter(current__value__lte=cleaned["value_max"])
    rows = on_local_dates(
        rows, "current__measured_at", cleaned["measured_from"], cleaned["measured_to"]
    )
    if grid.query:
        query = grid.query
        rows = rows.filter(
            Q(specimen__accession__icontains=query)
            | Q(test__code__icontains=query)
            | Q(current__external_lab__icontains=query)
            | Q(current__external_reference__icontains=query)
        )
    return grid, form, rows


def ordered(grid, rows):
    """Rows in the register's sort order. A listed value has no number: sorted by Result, those
    rows come after the numbers in both directions."""
    if grid.sort.removeprefix("-") != "value":
        return grid.ordered(rows, COLUMNS)
    value = F(COLUMNS["value"])
    if grid.sort.startswith("-"):
        return rows.order_by(value.desc(nulls_last=True), "-pk")
    return rows.order_by(value.asc(nulls_last=True), "pk")


def page(grid, rows):
    return Paginator(ordered(grid, rows), grid.per_page).get_page(grid.page_number)


def selection_params(grid, form):
    """The applied filters as submitted (for the CSV link and the export's audit event)."""
    query = {
        name: form.data[name]
        for name in form.fields
        if form.cleaned_data.get(name) not in (None, "")
    }
    if grid.query:
        query["q"] = grid.query
    return query
