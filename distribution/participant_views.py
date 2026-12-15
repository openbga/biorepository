"""Management pages for the validation, commit and register of participant files."""

from collections import defaultdict

from django import forms
from django.contrib import messages
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Func, IntegerField
from django.http import HttpResponse, HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_GET, require_http_methods

from accounts.roles import require_role, staff_role_required
from core.audit import record_event
from core.grids import GridRequest, active_filters, export_error_response
from specimens.models import NO_IDENTIFYING_TEXT

from . import consent_imports, participant_imports
from .exports import MAX_ROWS, register_csv
from .models import OutputRecord, ParticipantImport
from .services import MANAGE_ROLES

LIST = "distribution:participant-file-list"
DETAIL = "distribution:participant-file-detail"
UPLOAD = "distribution:participant-file-upload"
TITLE = "Participant files"
SORTS = {"file": "filename", "kind": "kind", "date": "recorded_at", "rows": "row_count"}


class FileFilter(forms.Form):
    q = forms.CharField(label="File name", required=False, max_length=255)
    kind = forms.ChoiceField(
        label="Kind", required=False, choices=[("", "Any kind"), *ParticipantImport.Kind.choices]
    )


class Upload(forms.Form):
    kind = forms.ChoiceField(
        label="File kind",
        choices=ParticipantImport.Kind.choices,
        widget=forms.RadioSelect,
        initial=ParticipantImport.Kind.PARTICIPANTS,
    )
    file = forms.FileField(
        label="CSV file",
        help_text="A UTF-8 CSV with a header and up to 1,000 data rows, at most 2 MiB.",
        widget=forms.ClearableFileInput(attrs={"accept": ".csv,text/csv"}),
    )

    def clean_file(self):
        upload = self.cleaned_data["file"]
        if upload.size > participant_imports.MAX_BYTES:
            raise ValidationError("Split the file into files of at most 2 MiB.")
        return upload


class Commit(forms.Form):
    expected_sha256 = forms.CharField(widget=forms.HiddenInput)
    reason = forms.CharField(
        label="Reason",
        max_length=2000,
        widget=forms.Textarea(attrs={"rows": 2}),
        help_text=f"Kept with the import and each new record. {NO_IDENTIFYING_TEXT}",
    )


def _readable_files():
    return ParticipantImport.objects.filter(kind__in=ParticipantImport.Kind.values).select_related(
        "actor", "commit__actor"
    )


def _selection(params):
    grid = GridRequest.parse(params, SORTS, "-date")
    form = FileFilter(params)
    if set(params) - (form.fields.keys() | {"sort", "page", "per_page"}) or any(
        hasattr(params, "getlist") and len(params.getlist(key)) > 1 for key in params
    ):
        form.add_error(None, "This filter is unavailable. Clear the filters and try again.")
    if params.get("sort", grid.sort) != grid.sort:
        form.add_error(None, "Choose File name, Kind, Rows or Validated at to sort.")
    if not form.is_valid():
        return form, grid, ParticipantImport.objects.none()
    rows = (
        _readable_files()
        .defer("rows", "errors")
        .annotate(
            error_count=Func("errors", function="jsonb_array_length", output_field=IntegerField())
        )
    )
    if kind := form.cleaned_data["kind"]:
        rows = rows.filter(kind=kind)
    if query := form.cleaned_data["q"]:
        rows = rows.filter(filename__icontains=query)
    return form, grid, rows


def _filters(form):
    return {name: value for name, value in form.cleaned_data.items() if value}


@staff_role_required(*MANAGE_ROLES)
@require_GET
def register(request):
    try:
        form, grid, rows = _selection(request.GET)
    except ValueError as exc:
        return HttpResponseBadRequest(str(exc))
    page = grid.page(rows, SORTS)
    now = timezone.now()
    for batch in page:
        batch.state = batch.state_at(now)
    too_many = page.paginator.count > MAX_ROWS
    export_url = None
    if form.is_valid() and not too_many:
        export_url = reverse(
            "distribution:participant-file-export", query={**_filters(form), "sort": grid.sort}
        )
    return render(
        request,
        "distribution/participant_files/list.html",
        {
            "page_title": TITLE,
            "page_obj": page,
            "filter_form": form,
            "inline": [form["kind"]],
            "q": grid.query,
            "sort": grid.sort,
            "active_filters": active_filters(request, form) if form.is_valid() else [],
            "export_url": export_url,
            "exceeded_export_limit": f"{MAX_ROWS:,}" if too_many else None,
            "create_url": reverse(UPLOAD),
            "create_label": "Upload file",
        },
    )


def export_files(*, actor, params):
    require_role(actor, *MANAGE_ROLES)
    form, grid, rows = _selection(params)
    if not form.is_valid():
        raise ValidationError("Correct the file filters before exporting.", code="invalid_filters")
    now = timezone.now()
    columns = (
        ("File name", lambda b: b.filename),
        ("Kind", lambda b: b.get_kind_display()),
        ("Status", lambda b: b.state_at(now)),
        ("Rows", lambda b: b.row_count),
        ("Errors", lambda b: b.error_count),
        ("Validated at (UTC)", lambda b: b.recorded_at),
        ("Validated by", lambda b: b.actor.get_username()),
        ("Committed at (UTC)", lambda b: b.commit.recorded_at if hasattr(b, "commit") else None),
        ("Committed by", lambda b: b.commit.actor.get_username() if hasattr(b, "commit") else None),
    )
    content, total = register_csv(grid.ordered(rows, SORTS), columns, limit=MAX_ROWS)
    details = {"list": "participant-files", "sort": grid.sort, "filters": _filters(form)}
    with transaction.atomic():
        record = OutputRecord.objects.create(
            kind=OutputRecord.Kind.EXPORT, actor=actor, count=total, details=details
        )
        record_event(
            actor=actor,
            action="distribution.exported",
            obj=record,
            after={**details, "rows": total},
            reason="Download",
        )
    return content


def _csv(content, name):
    response = HttpResponse(content, content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="{name}"'
    response["Cache-Control"] = "no-store"
    return response


@staff_role_required(*MANAGE_ROLES)
@require_GET
def export(request):
    try:
        content = export_files(actor=request.user, params=request.GET)
    except ValidationError as exc:
        return export_error_response(request, exc, list_route=LIST)
    except ValueError as exc:
        return HttpResponseBadRequest(str(exc))
    return _csv(content, "participant-files.csv")


@staff_role_required(*MANAGE_ROLES)
@require_GET
def template(request):
    kind = request.GET.get("kind", ParticipantImport.Kind.PARTICIPANTS)
    if kind == ParticipantImport.Kind.CONSENT:
        return _csv(consent_imports.template(request.user), "consent-records.csv")
    if kind != ParticipantImport.Kind.PARTICIPANTS:
        return HttpResponseBadRequest("Choose Participants or Consent records.")
    return _csv("participant_code\r\n", "participants.csv")


@staff_role_required(*MANAGE_ROLES)
@require_http_methods(["GET", "POST"])
def upload(request):
    if request.method == "POST":
        data = request.POST.copy()
        # A page opened before consent files were added posts the original one-column format.
        data.setdefault("kind", ParticipantImport.Kind.PARTICIPANTS)
        form = Upload(data, request.FILES)
    else:
        form = Upload()
    if form.is_bound and form.is_valid():
        uploaded = form.cleaned_data["file"]
        try:
            batch = participant_imports.validate_file(
                actor=request.user,
                filename=uploaded.name,
                content=uploaded.read(),
                kind=form.cleaned_data["kind"],
            )
        except ValidationError as exc:
            form.add_error(None, exc)
        else:
            return redirect(DETAIL, pk=batch.pk)
    return render(
        request,
        "distribution/participant_files/upload.html",
        {
            "form": form,
            "page_title": "Upload participant file",
            "back_url": reverse(LIST),
            "warning": NO_IDENTIFYING_TEXT,
        },
        status=422 if form.errors else 200,
    )


@staff_role_required(*MANAGE_ROLES)
@require_http_methods(["GET", "POST"])
def detail(request, pk):
    batch = get_object_or_404(_readable_files(), pk=pk)
    consent_file = batch.kind == ParticipantImport.Kind.CONSENT
    form = Commit(
        request.POST if request.method == "POST" else None,
        initial={"expected_sha256": batch.sha256},
    )
    if form.is_bound and form.is_valid():
        try:
            participant_imports.commit_file(actor=request.user, batch_id=pk, **form.cleaned_data)
        except ValidationError as exc:
            form.add_error(None, exc)
            batch.refresh_from_db()
        else:
            messages.success(
                request,
                "Consent file committed." if consent_file else "Participant file committed.",
            )
            return redirect(DETAIL, pk=pk)
    state = batch.state_at(timezone.now())
    errors = defaultdict(list)
    for error in batch.errors:
        errors[error["line"]].append(error)
    commit = getattr(batch, "commit", None)
    links = {}
    if commit:
        sources = (
            commit.consent_records.select_related("record")
            if consent_file
            else commit.participants.select_related("participant")
        )
        links = {link.row: link for link in sources}
    rows = [
        {**row, "errors": errors[row["line"]], "link": links.get(row["line"])} for row in batch.rows
    ]
    paginator = Paginator(rows, 100)
    page = request.GET.get("page")
    if consent_file and not page and (line := request.GET.get("row")):
        # Row numbers are file lines. Quoted newlines and empty lines count too.
        for index, row in enumerate(rows):
            if str(row["line"]) == line:
                page = index // paginator.per_page + 1
                break
    present = None
    if not consent_file:
        present = (
            sum(link.present for link in links.values())
            if commit
            else sum(bool(row.get("present_id")) and not row["errors"] for row in rows)
        )
    return render(
        request,
        "distribution/participant_files/detail.html",
        {
            "page_title": f"File {str(batch.pk)[:8]}",
            "batch": batch,
            "state": state,
            "commit": commit,
            "form": form,
            "present": present,
            "consent_file": consent_file,
            "commit_title": "Commit consent file" if consent_file else "Commit participant file",
            "rows": paginator.get_page(page),
        },
        status=422 if form.errors else 200,
    )
