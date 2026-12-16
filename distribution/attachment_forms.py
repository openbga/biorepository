"""Multiple attachments in one distribution form, including the request size limit."""

import math

from django import forms
from django.conf import settings

from core.attachments import AttachmentField

# Room left in the request body for the other fields and the multipart boundaries.
FORM_OVERHEAD_BYTES = 512 * 1024


def combined_upload_limit():
    """The largest total of files one save can send (RequestBodyLimitMiddleware refuses more)."""
    return settings.MAX_REQUEST_BODY_BYTES - FORM_OVERHEAD_BYTES


def mebibytes(size):
    return f"{math.floor(size * 10 / 1024 / 1024) / 10:g} MiB"


class FilesInput(forms.FileInput):
    allow_multiple_selected = True


class AttachmentListField(AttachmentField):
    widget = FilesInput

    def clean(self, data, initial=None):
        clean_one = super().clean
        return [clean_one(upload, initial) for upload in data or []]
