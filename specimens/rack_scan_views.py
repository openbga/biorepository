from django import forms
from django.contrib import messages
from django.core import signing
from django.core.exceptions import ValidationError
from django.http import HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_http_methods

from accounts.roles import staff_role_required
from storage.models import Box

from . import rack_scan
from .forms import THAW_ROW_CHOICES, THAW_VALUES, StaffChoiceField, apply_errors, staff_queryset
from .services import OPERATE_ROLES

PREVIEW_SALT = "specimens.rack-scan.v1"


class ScanUploadForm(forms.Form):
    scanner_file = forms.FileField(
        label="Scanner CSV",
        widget=forms.FileInput(attrs={"accept": ".csv,text/csv"}),
        help_text="UTF-8, at most 128 KiB. Include every position, including empty positions.",
    )


class ScanReviewForm(forms.Form):
    review = forms.CharField(widget=forms.HiddenInput)
    recipient = StaffChoiceField(label="Custodian after check-in")
    thaw_all = forms.ChoiceField(
        label="Same answer for all", choices=THAW_ROW_CHOICES, required=False
    )

    def __init__(self, data=None, *, rows, actor, token, initial=None):
        super().__init__(data, initial={"review": token, "recipient": actor.pk, **(initial or {})})
        self.rows = [row for row in rows if row.checking_in]
        if self.rows:
            self.fields["recipient"].queryset = staff_queryset()
            for row in self.rows:
                self.fields[f"thaw_{row.number}"] = forms.ChoiceField(
                    label=f"Thaw observed at {row.label}", choices=THAW_ROW_CHOICES
                )
        else:
            del self.fields["recipient"]
            del self.fields["thaw_all"]

    def answer_fields(self):
        return {row.number: self[f"thaw_{row.number}"] for row in self.rows}


@staff_role_required(*OPERATE_ROLES)
@require_http_methods(["GET", "POST"])
def store_from_scan(request, pk):
    box = get_object_or_404(Box, pk=pk)
    back = reverse("storage:box-detail", args=[pk])
    route = reverse("specimens:rack-scan", args=[pk])
    context = {
        "page_title": "Store from a scan file",
        "box": box,
        "back_url": back,
        "upload_url": route,
        "crumbs": [
            ("Boxes", reverse("storage:box-list")),
            (box.code, back),
            ("Store from a scan file", ""),
        ],
    }
    upload_form = ScanUploadForm()
    if request.method == "GET":
        return _upload(request, context, upload_form)
    action = request.POST.get("action", "save" if "review" in request.POST else "preview")
    if action == "preview":
        upload_form = ScanUploadForm(request.POST, request.FILES)
        if upload_form.is_valid():
            try:
                rows, review = rack_scan.preview(
                    actor=request.user, box_id=pk, upload=upload_form.cleaned_data["scanner_file"]
                )
            except ValidationError as exc:
                upload_form.add_error("scanner_file", exc)
            else:
                token = signing.dumps(
                    {"actor": str(request.user.pk), "box": str(pk), "review": review},
                    salt=PREVIEW_SALT,
                    compress=True,
                )
                form = ScanReviewForm(rows=rows, actor=request.user, token=token)
                return _review(request, context, form, rows, review)
        return _upload(request, context, upload_form, status=422)
    if action not in {"save", "apply_thaw"}:
        return HttpResponseBadRequest("Choose Preview scan, Apply to all or Save scan.")
    token = request.POST.get("review", "")
    try:
        payload = signing.loads(token, salt=PREVIEW_SALT)
        if payload["actor"] != str(request.user.pk) or payload["box"] != str(pk):
            raise signing.BadSignature("Preview belongs to another account or box.")
    except signing.BadSignature:
        context["upload_error"] = "This preview is invalid. Upload the scan again."
        return _upload(request, context, upload_form, status=422)
    review = payload["review"]
    try:
        rows = rack_scan.reviewed_rows(actor=request.user, box_id=pk, review=review)
    except ValidationError as exc:
        context["upload_error"] = " ".join(exc.messages)
        return _upload(request, context, upload_form, status=409)
    if action == "apply_thaw" and request.POST.get("thaw_all") in THAW_VALUES:
        answer = request.POST["thaw_all"]
        initial = {
            "recipient": request.POST.get("recipient"),
            "thaw_all": answer,
            **{f"thaw_{row.number}": answer for row in rows if row.checking_in},
        }
        form = ScanReviewForm(rows=rows, actor=request.user, token=token, initial=initial)
        return _review(request, context, form, rows, review)
    form = ScanReviewForm(request.POST, rows=rows, actor=request.user, token=token)
    if action == "apply_thaw":
        form.add_error(None, "Choose the thaw answer to apply to all check-ins.")
    elif form.is_valid():
        recipient = form.cleaned_data.get("recipient")
        try:
            stored, checked_in = rack_scan.save(
                actor=request.user,
                box_id=pk,
                review=review,
                recipient_id=recipient.pk if recipient else None,
                thaw_answers={
                    row.number: THAW_VALUES[form.cleaned_data[f"thaw_{row.number}"]]
                    for row in form.rows
                },
            )
        except ValidationError as exc:
            apply_errors(form, exc)
        else:
            messages.success(request, f"Scan saved. Stored {stored} and checked in {checked_in}.")
            return redirect(back)
    return _review(request, context, form, rows, review, status=422)


def _upload(request, context, form, status=200):
    return render(
        request, "specimens/actions/rack_scan.html", {**context, "form": form}, status=status
    )


def _review(request, context, form, rows, review, status=200):
    answers = form.answer_fields()
    return render(
        request,
        "specimens/actions/rack_scan.html",
        {
            **context,
            "preview": review,
            "form": form,
            "rows": [(row, answers.get(row.number)) for row in rows],
            "stores": sum(row.outcome == rack_scan.STORE for row in rows),
            "check_ins": len(answers),
            "no_changes": not any(row.outcome in rack_scan.CHANGES for row in rows),
            "no_check_ins": not answers,
            "has_discrepancies": any(
                row.outcome not in rack_scan.CHANGES | {rack_scan.RECORDED, rack_scan.EMPTY}
                for row in rows
            ),
        },
        status=status,
    )
