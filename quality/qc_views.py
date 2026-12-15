"""Quality control pages: the test catalogue (list, create, edit, history), the results register
and its CSV, and the result forms opened from a specimen record (record, correct, withdraw). The
specimen record shows the results through specimens.record_links (quality.qc_record)."""

from django import forms
from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db.models import Count, Q
from django.http import Http404, HttpResponse, HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_GET, require_http_methods

from accounts.roles import has_role, staff_role_required
from core.audit import history_page
from core.grids import GridRequest, active_filters, export_error_response
from specimens.models import Specimen

from . import qc_exports
from . import qc_services as services
from .models import QualityResult, QualityTest
from .qc_forms import QualityResultForm, QualityTestForm, WithdrawResultForm, apply_errors
from .qc_lists import COLUMNS as RESULT_COLUMNS
from .qc_lists import result_selection, selection_params

LIST_TITLE = "Quality control tests"
COLUMNS = {"code": "code", "name": "name", "kind": "kind", "results": "result_count"}


class TestFilterForm(forms.Form):
    status = forms.ChoiceField(
        label="Status",
        required=False,
        choices=[("", "Any status"), ("active", "Active"), ("inactive", "Inactive")],
    )
    kind = forms.ChoiceField(
        label="Result type",
        required=False,
        choices=[("", "Any result type"), *QualityTest.Kind.choices],
    )


def _post(request):
    return request.POST if request.method == "POST" else None


# --- the catalogue ---------------------------------------------------------------------------


@staff_role_required(*services.READ_ROLES)
@require_GET
def test_list(request):
    try:
        grid = GridRequest.parse(request.GET, COLUMNS, "code")
    except ValueError as exc:
        return HttpResponseBadRequest(str(exc))
    if "\x00" in grid.query:
        return HttpResponseBadRequest("Search contains an invalid character.")
    form = TestFilterForm(request.GET)
    rows = services.tests(actor=request.user).annotate(result_count=Count("results"))
    valid = form.is_valid()
    if not valid:
        rows = rows.none()
    else:
        if status := form.cleaned_data["status"]:
            rows = rows.filter(is_active=status == "active")
        if kind := form.cleaned_data["kind"]:
            rows = rows.filter(kind=kind)
        if grid.query:
            rows = rows.filter(Q(code__icontains=grid.query) | Q(name__icontains=grid.query))
    page = grid.page(rows, COLUMNS)
    return render(
        request,
        "quality/qc_test_list.html",
        {
            "page_title": LIST_TITLE,
            "page_obj": page,
            "filter_form": form,
            "inline": [form["status"], form["kind"]],
            "q": grid.query,
            "sort": grid.sort,
            "active_filters": active_filters(request, form) if valid else [],
            "filtered": bool(grid.query or request.GET.get("status") or request.GET.get("kind")),
            "can_manage": has_role(request.user, *services.MANAGE_ROLES),
        },
    )


@staff_role_required(*services.MANAGE_ROLES)
@require_GET
def test_history(request, pk):
    test = get_object_or_404(QualityTest, pk=pk)
    return render(
        request,
        "core/catalogue_history.html",
        {
            "page_title": f"{test.code} history",
            "section": "",
            "tab": LIST_TITLE,
            "list_url": reverse("quality:qc-test-list"),
            "edit_url": reverse("quality:qc-test-edit", args=[pk]),
            "history": history_page(test, request.GET.get("history_page")),
        },
    )


@staff_role_required(*services.MANAGE_ROLES)
@require_http_methods(["GET", "POST"])
def test_edit(request, pk=None):
    test = get_object_or_404(QualityTest, pk=pk) if pk else None
    in_use = services.test_in_use(test)
    form = QualityTestForm(_post(request), instance=test, in_use=in_use)
    list_url = reverse("quality:qc-test-list")
    blocked = ""
    if request.method == "POST" and form.is_valid():
        try:
            saved = services.save_test(
                actor=request.user,
                test_id=test.pk if test else None,
                expected_revision=form.cleaned_data.get("revision"),
                values=form.test_values(),
                reason=form.cleaned_data.get("reason", ""),
            )
        except ValidationError as exc:
            apply_errors(form, exc)
            if getattr(exc, "code", None) == "stale_revision":
                blocked = " ".join(exc.messages)
        else:
            verb = "Saved" if test else "Created"
            messages.success(request, f"{verb} quality control test {saved.code}.")
            return redirect(list_url)
    title = f"Edit {test.code}" if test else "New quality control test"
    notes = ["Tests are never deleted; clear Active to stop offering one for new results."]
    if in_use:
        notes.append(
            "Results use this test: its code and result type are fixed. Results keep the unit "
            "or listed value they were recorded with."
        )
    return render(
        request,
        "quality/form.html",
        {
            "page_title": title,
            "form": form,
            "history_url": reverse("quality:qc-test-history", args=[test.pk]) if test else "",
            "submit_label": "Save changes" if test else "Create test",
            "back_url": list_url,
            "crumbs": [(LIST_TITLE, list_url), (title, "")],
            "notes": notes,
            "blocked": blocked,
        },
    )


# --- the results register --------------------------------------------------------------------

RESULTS_TITLE = "Quality control results"


@staff_role_required(*services.READ_ROLES)
@require_GET
def result_list(request):
    try:
        grid, form, rows = result_selection(actor=request.user, params=request.GET)
    except ValueError as exc:
        return HttpResponseBadRequest(str(exc))
    page = grid.page(rows, RESULT_COLUMNS)
    over_limit = page.paginator.count > qc_exports.EXPORT_CAP
    export_url = None
    if form.is_valid() and not over_limit:
        selection = {**selection_params(grid, form), "sort": grid.sort}
        export_url = reverse("quality:result-export", query=selection)
    chips = active_filters(request, form) if form.is_valid() else []
    more = [form[name] for name in form.MORE]
    return render(
        request,
        "quality/qc_result_list.html",
        {
            "page_title": RESULTS_TITLE,
            "page_obj": page,
            "export_url": export_url,
            "exceeded_export_limit": f"{qc_exports.EXPORT_CAP:,}" if over_limit else "",
            "filter_form": form,
            "inline": [form[name] for name in form.INLINE],
            "more": more,
            "more_open": any(field.value() for field in more),
            "q": grid.query,
            "sort": grid.sort,
            "active_filters": chips,
            "filtered": bool(grid.query or chips),
            "noun": "results",
        },
    )


@staff_role_required(*services.READ_ROLES)
@require_GET
def result_export(request):
    try:
        content = qc_exports.export_results(actor=request.user, params=request.GET)
    except ValidationError as exc:
        return export_error_response(request, exc, list_route="quality:result-list")
    response = HttpResponse(content, content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = 'attachment; filename="quality-control-results.csv"'
    response["Cache-Control"] = "no-store"
    return response


# --- results ---------------------------------------------------------------------------------


def _record_url(specimen):
    # No fragment: the dialog's redirect to the page it was opened over must reload that page.
    return reverse("specimens:specimen-detail", args=[specimen.pk])


def _crumbs(specimen, current):
    return [
        ("Specimens", reverse("specimens:specimen-list")),
        (specimen.accession, reverse("specimens:specimen-detail", args=[specimen.pk])),
        (current, ""),
    ]


def _disable(form):
    # Widget-only disabling keeps posted input visible while saving is blocked.
    for field in form.fields.values():
        field.widget.attrs["disabled"] = True


def _result(request, pk):
    try:
        return services.get_result(actor=request.user, result_id=pk)
    except QualityResult.DoesNotExist:
        raise Http404 from None


def _facts(result):
    current = result.current
    return [
        ("Test", f"{result.test.name} {result.test.code}"),
        ("Recorded value", current.display),
        ("Version", f"{current.version} ({current.get_action_display().lower()})"),
    ]


@staff_role_required(*services.OPERATE_ROLES)
@require_http_methods(["GET", "POST"])
def result_create(request, specimen_pk):
    specimen = get_object_or_404(Specimen, pk=specimen_pk)
    test = None
    if request.method == "GET" and request.GET.get("test"):
        try:
            test = (
                services.recordable_tests(actor=request.user).filter(pk=request.GET["test"]).first()
            )
        except ValidationError:
            test = None
    form = QualityResultForm(_post(request), actor=request.user, specimen=specimen, test=test)
    blocked = ""
    if specimen.status in (Specimen.Status.DISPOSED, Specimen.Status.DISTRIBUTED):
        blocked = (
            "Results are recorded while the specimen is in the repository. This one is "
            f"{specimen.get_status_display().lower()}."
        )
    elif not form.fields["test"].queryset.exists():
        blocked = "No active quality control test is defined. A manager defines tests first."
    if blocked:
        _disable(form)
    elif request.method == "POST" and form.is_valid():
        try:
            services.record_result(
                actor=request.user,
                specimen_id=specimen.pk,
                test_id=form.cleaned_data["test"].pk,
                values=form.result_values(),
            )
        except ValidationError as exc:
            apply_errors(form, exc)
            if getattr(exc, "code", None) == "invalid_transition":
                blocked = " ".join(exc.messages)
        else:
            messages.success(request, f"Result recorded on {specimen.accession}.")
            return redirect(_record_url(specimen))
    return render(
        request,
        "quality/form.html",
        {
            "page_title": "Record result",
            "form": form,
            "submit_label": "Record result",
            "blocked": blocked,
            "back_url": _record_url(specimen),
            "crumbs": _crumbs(specimen, "Record result"),
            "facts": [("Specimen", specimen.accession), ("Type", specimen.specimen_type.name)],
            "notes": [
                "The result belongs to this specimen only: its aliquots and derivatives do not "
                "inherit it. It is a record, not a pass or fail judgment."
            ],
        },
    )


def _blocked_by(exc):
    if getattr(exc, "code", None) in {"stale_revision", "invalid_transition"}:
        return " ".join(exc.messages)
    return ""


@staff_role_required(*services.MANAGE_ROLES)
@require_http_methods(["GET", "POST"])
def result_correct(request, pk):
    result = _result(request, pk)
    form = QualityResultForm(
        _post(request), actor=request.user, specimen=result.specimen, result=result
    )
    blocked = ""
    if result.is_withdrawn:
        blocked = "This result is withdrawn. Record a new result instead."
    if blocked:
        _disable(form)
    elif request.method == "POST" and form.is_valid():
        try:
            services.correct_result(
                actor=request.user,
                result_id=result.pk,
                expected_revision=form.cleaned_data.get("revision"),
                values=form.result_values(),
                reason=form.cleaned_data["reason"],
            )
        except ValidationError as exc:
            apply_errors(form, exc)
            if getattr(exc, "code", None) == "stale_revision":
                blocked = " ".join(exc.messages)
        else:
            messages.success(request, "Result corrected; the earlier version stays in history.")
            return redirect(_record_url(result.specimen))
    return render(
        request,
        "quality/form.html",
        {
            "page_title": "Correct result",
            "form": form,
            "submit_label": "Correct result",
            "blocked": blocked,
            "back_url": _record_url(result.specimen),
            "crumbs": _crumbs(result.specimen, "Correct result"),
            "facts": [("Specimen", result.specimen.accession), *_facts(result)],
            "notes": [
                "The correction adds a version; the earlier one stays in the history. The test "
                "and the unit stay as recorded. To change the test, withdraw this result and "
                "record a new one."
            ],
        },
    )


@staff_role_required(*services.MANAGE_ROLES)
@require_http_methods(["GET", "POST"])
def result_withdraw(request, pk):
    result = _result(request, pk)
    form = WithdrawResultForm(_post(request), initial={"revision": result.revision})
    blocked = "This result is already withdrawn." if result.is_withdrawn else ""
    if blocked:
        _disable(form)
    elif request.method == "POST" and form.is_valid():
        try:
            services.withdraw_result(
                actor=request.user,
                result_id=result.pk,
                expected_revision=form.cleaned_data["revision"],
                reason=form.cleaned_data["reason"],
            )
        except ValidationError as exc:
            apply_errors(form, exc)
            blocked = _blocked_by(exc)
        else:
            messages.success(request, "Result withdrawn; its versions stay in history.")
            return redirect(_record_url(result.specimen))
    return render(
        request,
        "quality/form.html",
        {
            "page_title": "Withdraw result",
            "form": form,
            "submit_label": "Withdraw result",
            "destructive": True,
            "blocked": blocked,
            "back_url": _record_url(result.specimen),
            "crumbs": _crumbs(result.specimen, "Withdraw result"),
            "facts": [("Specimen", result.specimen.accession), *_facts(result)],
            "notes": [
                "A withdrawn result no longer shows as the latest for its test. Its versions "
                "stay in the history and it cannot be restored: record a new result instead."
            ],
        },
    )
