"""Label PDFs with a specimen ID or a location code in text and as a barcode, one label per page.

Each label shows only that code. The label stock (size) is owner
configuration: settings.SPECIMEN_LABEL_STOCK = {"code", "version", "width_mm", "height_mm"}; the
default below is a working assumption, not a recommendation for cold-storage labels. Rendering
uses only the application's template and stylesheet with escaped data; external and file fetches
are refused. Printing changes no physical state: each successful render is audited with the
accessions, count, stock and template version, and claims nothing about a label being affixed.
"""

from dataclasses import dataclass
from decimal import ROUND_UP, Decimal
from pathlib import Path

from barcode import Code128
from barcode.writer import SVGWriter
from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import transaction
from django.template.loader import render_to_string
from django.utils.html import format_html, format_html_join
from django.utils.safestring import mark_safe

from accounts.roles import require_role
from core.audit import record_event

from . import datamatrix
from .models import OutputRecord, Specimen
from .queries import LOCATION_MODELS
from .services import READ_ROLES

MAX_LABELS = 200
TEMPLATE_VERSION = 2
CODE128 = "code128"
DATA_MATRIX = "datamatrix"
SYMBOLOGIES = {CODE128: "Code 128", DATA_MATRIX: "Data Matrix"}
MATRIX_MODULE_MM = Decimal("0.35")
MATRIX_QUIET_MODULES = 2
MODULE_MM = Decimal("0.25")  # narrowest bar
QUIET_MODULES = 10
MARGIN_MM = Decimal("2")
STYLESHEET = Path(__file__).resolve().parent / "label.css"


@dataclass(frozen=True)
class LabelStock:
    code: str
    version: int
    width_mm: Decimal
    height_mm: Decimal

    @property
    def description(self):
        return f"{self.code} v{self.version}, {self.width_mm} × {self.height_mm} mm"


def default_stock():
    configured = getattr(settings, "SPECIMEN_LABEL_STOCK", None) or {}
    return LabelStock(
        code=configured.get("code", "DEFAULT-51X25"),
        version=int(configured.get("version", 1)),
        width_mm=Decimal(str(configured.get("width_mm", "50.8"))),
        height_mm=Decimal(str(configured.get("height_mm", "25.4"))),
    )


def select_symbology(values):
    if not values:
        values = [settings.LABEL_SYMBOLOGY]
    if len(values) != 1 or values[0] not in SYMBOLOGIES:
        raise ValidationError("Choose one label symbol: Code 128 or Data Matrix.")
    return values[0]


def _modules(code):
    return len(Code128(code).build()[0])


def barcode_svg(code, stock):
    if not code or len(code) > 32 or not all(32 <= ord(c) <= 126 for c in code):
        raise ValidationError("A label identifier is 1 to 32 printable ASCII characters.")
    width = (_modules(code) + 2 * QUIET_MODULES) * MODULE_MM
    if width > stock.width_mm - 2 * MARGIN_MM:
        raise ValidationError(
            f"The barcode for {code} needs {width} mm and does not fit the "
            f"{stock.width_mm} mm label stock at a readable bar width."
        )
    svg = (
        Code128(code, writer=SVGWriter())
        .render(
            {
                "module_width": float(MODULE_MM),
                "module_height": float(min(Decimal(10), stock.height_mm / 2)),
                "quiet_zone": float(QUIET_MODULES * MODULE_MM),
                "font_size": 0,
                "write_text": False,
            }
        )
        .decode("utf-8")
    )
    # Presentation attributes instead of style declarations (WeasyPrint ignores those in
    # inline SVG) and no repeated element id when several labels share one document.
    svg = (
        svg[svg.index("<svg") :]
        .replace('style="fill:black;"', 'fill="black"')
        .replace('style="fill:white"', 'fill="white"')
        .replace(' id="barcode_group"', "")
    )
    # Only library-generated SVG of a validated identifier is marked safe.
    return mark_safe(svg)  # noqa: S308


def _matrix_symbol(code, stock):
    try:
        matrix = datamatrix.encode(code)
    except ValueError as exc:
        raise ValidationError(
            f"The label for {code} must have 1 to 32 printable ASCII characters."
        ) from exc
    modules = len(matrix) + 2 * MATRIX_QUIET_MODULES
    size_mm = modules * MATRIX_MODULE_MM
    width = _round_up(max(_text_width(code), size_mm) + 2 * MARGIN_MM)
    height = _round_up(size_mm + _text_height() + 2 * MARGIN_MM)
    if width > stock.width_mm or height > stock.height_mm:
        raise ValidationError(
            f"{code} needs {width} mm of stock width and {height} mm of height including margins. "
            f"Selected stock is {stock.width_mm} × {stock.height_mm} mm."
        )
    # Both previews and the PDF use the same vector barcode. Only geometry enters the SVG.
    dark_modules = format_html_join(
        "",
        '<rect x="{}" y="{}" width="1" height="1"/>',
        (
            (x, y)
            for y, row in enumerate(matrix, MATRIX_QUIET_MODULES)
            for x, dark in enumerate(row, MATRIX_QUIET_MODULES)
            if dark
        ),
    )
    svg = format_html(
        '<svg xmlns="http://www.w3.org/2000/svg" width="{mm}mm" height="{mm}mm" '
        'viewBox="0 0 {size} {size}" aria-hidden="true" focusable="false" '
        'shape-rendering="crispEdges">'
        '<rect width="{size}" height="{size}" fill="white"/>'
        '<g fill="black">{cells}</g></svg>',
        mm=size_mm,
        size=modules,
        cells=dark_modules,
    )
    return {"barcode": svg, "matrix": True}


def label_symbol(code, stock, symbology, *, location=False):
    if symbology == DATA_MATRIX:
        return _matrix_symbol(code, stock)
    if symbology != CODE128:
        raise ValidationError("Choose one label symbol: Code 128 or Data Matrix.")
    svg = location_barcode(code, stock) if location else barcode_svg(code, stock)
    return {"barcode": svg}


def _stylesheet(stock):
    return STYLESHEET.read_text().replace(
        "/* PAGE */",
        f"@page {{ size: {stock.width_mm}mm {stock.height_mm}mm; margin: {MARGIN_MM}mm; }}",
    )


def label_specimens(specimen_ids):
    ids = list(specimen_ids)
    if not 1 <= len(ids) <= MAX_LABELS:
        raise ValidationError(f"Print from 1 to {MAX_LABELS} labels at a time.")
    found = Specimen.objects.in_bulk(ids)
    by_id = {str(pk): specimen for pk, specimen in found.items()}
    try:
        return [by_id[str(pk)] for pk in ids]
    except KeyError as exc:
        raise Specimen.DoesNotExist(exc.args[0]) from exc


def render_labels(*, actor, specimen_ids, stock=None, symbology=None):
    """PDF bytes, one page per given specimen id (repeats are reprints), in the given order."""
    require_role(actor, *READ_ROLES)
    stock = stock or default_stock()
    specimens = label_specimens(specimen_ids)
    accessions = [s.accession for s in specimens]  # immutable snapshot
    symbology = select_symbology([] if symbology is None else [symbology])
    rows = [{"code": a, **label_symbol(a, stock, symbology)} for a in accessions]
    details = {"accessions": accessions, "symbology": symbology}
    return _render(actor, rows, stock, details, "specimens.labels_printed")


def _text_width(code):
    # Allow for the 9 pt monospace line in label.css including its letter spacing.
    return Decimal("0.65") * 9 * Decimal("25.4") / 72 * len(code)


def _text_height():
    return Decimal("0.8") + 9 * Decimal("1.1") * Decimal("25.4") / 72


def _round_up(mm):
    return mm.quantize(Decimal("0.01"), rounding=ROUND_UP)


def location_barcode(code, stock):
    if not code or not all(32 <= ord(c) <= 126 for c in code):
        raise ValidationError(f"{code} must use printable ASCII characters.")
    bars_mm = (_modules(code) + 2 * QUIET_MODULES) * MODULE_MM
    width = _round_up(max(_text_width(code), bars_mm) + 2 * MARGIN_MM)
    # The SVG has 1 mm above and below the 10 mm bars.
    height = _round_up(2 * MARGIN_MM + 12 + _text_height())
    if len(code) > 32 or width > stock.width_mm or height > stock.height_mm:
        limit = " Shorten the code to at most 32 characters." if len(code) > 32 else ""
        raise ValidationError(
            f"{code} needs {width} mm of stock width and {height} mm of height including margins. "
            f"Selected stock is {stock.width_mm} × {stock.height_mm} mm.{limit}"
        )
    return barcode_svg(code, stock)


def location_rows(*, actor, kind, ids, stock, symbology=CODE128):
    require_role(actor, *READ_ROLES)
    if kind not in LOCATION_MODELS:
        raise ValidationError("Unknown kind of location.")
    if not 1 <= len(ids) <= MAX_LABELS:
        raise ValidationError(f"Print from 1 to {MAX_LABELS} labels at a time.")
    found = LOCATION_MODELS[kind].objects.only("code").in_bulk(ids)
    rows = []
    for key in ids:
        if key not in found:
            raise ValidationError("A label request names a location that does not exist.")
        code = found[key].code
        try:
            symbol = label_symbol(code, stock, symbology, location=True)
        except ValidationError as exc:
            rows.append({"pk": key, "code": code, "problem": " ".join(exc.messages)})
        else:
            rows.append({"pk": key, "code": code, **symbol})
    return rows


def render_location_labels(*, actor, kind, ids, stock=None, symbology=None):
    stock = stock or default_stock()
    symbology = select_symbology([] if symbology is None else [symbology])
    rows = location_rows(actor=actor, kind=kind, ids=ids, stock=stock, symbology=symbology)
    problems = [row["problem"] for row in rows if "problem" in row]
    if problems:
        raise ValidationError(problems)
    details = {
        "location_kind": kind,
        "codes": [row["code"] for row in rows],
        "symbology": symbology,
    }
    return _render(actor, rows, stock, details, "specimens.location_labels_printed")


def _render(actor, rows, stock, details, action):
    html = render_to_string(
        "specimens/pdf/labels.html", {"rows": rows, "locations": "codes" in details}
    )

    from weasyprint import CSS, HTML
    from weasyprint.urls import URLFetcher

    class DenyFetcher(URLFetcher):
        def fetch(self, url, headers=None):
            raise ValueError("Labels cannot load external resources.")

    fetcher = DenyFetcher()
    document = HTML(string=html, url_fetcher=fetcher).render(
        stylesheets=[CSS(string=_stylesheet(stock), url_fetcher=fetcher)]
    )
    if len(document.pages) != len(rows):
        raise ValidationError(
            f"The label text does not fit the {stock.description} stock. Choose larger stock."
        )
    pdf = document.write_pdf()
    with transaction.atomic():
        record = OutputRecord.objects.create(
            kind=OutputRecord.Kind.LABELS,
            actor=actor,
            count=len(rows),
            details={
                **details,
                "stock": stock.code,
                "stock_version": stock.version,
                "width_mm": str(stock.width_mm),
                "height_mm": str(stock.height_mm),
                "template_version": TEMPLATE_VERSION,
            },
        )
        record_event(
            actor=actor,
            action=action,
            obj=record,
            after={"count": len(rows), **record.details},
            reason="Labels generated (printing and affixing are not recorded)",
        )
    return pdf
