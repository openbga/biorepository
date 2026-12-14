"""The location check list PDF: the frozen sample in location order, to take to the freezers.

A printout, not a record: it is built only from the check's frozen draw, so it prints the same
expected locations however often it is generated. Rendered with WeasyPrint outside any
transaction from the application's template and stylesheet with escaped data; external and file
fetches are refused. Each successful render is audited on the check.
"""

from pathlib import Path

from django.template.loader import render_to_string
from django.utils import timezone

from core.models import Repository

from . import location_check_services as services
from .location_check_lists import scope_units_display

STYLESHEET = Path(__file__).resolve().parent / "documents.css"


def _pdf(html):
    from weasyprint import CSS, HTML
    from weasyprint.urls import URLFetcher

    class DenyFetcher(URLFetcher):
        def fetch(self, url, headers=None):
            raise ValueError("Documents cannot load external resources.")

    fetcher = DenyFetcher()
    stylesheet = CSS(string=STYLESHEET.read_text(), url_fetcher=fetcher)
    return HTML(string=html, url_fetcher=fetcher).write_pdf(stylesheets=[stylesheet])


def render_check_list(*, actor, check_id):
    check = services.get_location_check(actor=actor, check_id=check_id)
    repository = Repository.objects.filter(pk=1).only("name").first()
    html = render_to_string(
        "quality/pdf/location_check.html",
        {
            "check": check,
            "units": scope_units_display(check),
            "repository_name": repository.name if repository else "",
            "generated_at": timezone.localtime(),
        },
    )
    pdf = _pdf(html)
    services.record_list_printed(actor=actor, check=check)
    return check, pdf
