from django.urls import path

from . import action_views as actions
from . import rack_scan_views, views

app_name = "specimens"

CATALOGUE_ROUTES = (
    # (URL segment, route prefix, kind)
    ("participants", "participant", "participant"),
    ("collections", "collection", "collection"),
    ("disposal-reasons", "disposal-category", "disposal_category"),
    ("specimen-types", "specimen-type", "specimen_type"),
    ("container-types", "container-type", "container_type"),
    ("units", "unit", "unit"),
    ("specimen-fields", "specimen-field", "specimen_field"),
    ("identifier-kinds", "identifier-kind", "identifier_kind"),
    ("collection-methods", "collection-method", "collection_method"),
    ("additives", "additive", "additive"),
    ("processing-methods", "processing-method", "processing_method"),
)

urlpatterns = [
    # Lists, records, documents and downloads (views)
    path("", views.specimen_list, name="specimen-list"),
    path("searches/new/", views.search_form, name="search-create"),
    path("searches/<uuid:pk>/edit/", views.search_form, name="search-edit"),
    path("lookup/", views.lookup, name="lookup"),
    path("locations/<str:code>/", views.location_matches, name="location-matches"),
    path("export/", views.export, name="export"),
    path("labels/", views.label_preview, name="label-preview"),
    path(
        "location-labels/<str:kind>/", views.location_label_preview, name="location-label-preview"
    ),
    path("location-labels/<str:kind>/pdf/", views.location_label_pdf, name="location-label-pdf"),
    path("labels/pdf/", views.label_pdf, name="label-pdf"),
    path("pull-list/", views.pull_list_page, name="pull-list"),
    path("pull-list/pdf/", views.pull_list_pdf, name="pull-list-pdf"),
    path("<uuid:pk>/", views.specimen_detail, name="specimen-detail"),
    path("collections/<uuid:pk>/reviews/", views.retention_reviews, name="retention-list"),
    path("collections/<uuid:pk>/reviews/new/", views.retention_form, name="retention-create"),
    path(
        "collections/<uuid:pk>/reviews/<uuid:review_id>/correct/",
        views.retention_form,
        name="retention-correct",
    ),
    path("disposals/", views.disposal_list, name="disposal-list"),
    path("disposals/export/", views.disposal_export, name="disposal-export"),
    path("disposals/<uuid:pk>/", views.disposal_detail, name="disposal-detail"),
    path("imports/", views.import_list, name="import-list"),
    path("imports/export/", views.import_export, name="import-export"),
    path("imports/upload/", views.import_upload, name="import-upload"),
    path("imports/template.csv", views.import_template, name="import-template"),
    path("imports/<uuid:pk>/", views.import_detail, name="import-detail"),
    path("imports/<uuid:pk>/totals.csv", views.import_totals, name="import-totals"),
    path("imports/<uuid:pk>/rows.csv", views.import_rows, name="import-rows"),
    path("imports/<uuid:pk>/errors.csv", views.import_errors, name="import-errors"),
    path("imports/<uuid:pk>/receipt.csv", views.import_receipt, name="import-receipt"),
    path("imports/<uuid:pk>/commit/", views.import_commit, name="import-commit"),
    path(
        "imports/<uuid:pk>/labels/<int:group>/",
        views.import_label_preview,
        name="import-label-preview",
    ),
    path(
        "imports/<uuid:pk>/labels/<int:group>.pdf",
        views.import_label_pdf,
        name="import-label-pdf",
    ),
    path("catalogues/<slug:kind>/export/", views.catalogue_export, name="catalogue-export"),
    path(
        "catalogues/<slug:kind>/<uuid:pk>/history/",
        views.catalogue_history,
        name="catalogue-history",
    ),
    # Action forms and the entry grid (action_views)
    path("register/", actions.register, name="specimen-create"),
    path("store/", actions.store, name="store"),
    path("store/scan/<uuid:pk>/", rack_scan_views.store_from_scan, name="rack-scan"),
    path("split/", actions.split_specimens, name="split-specimens"),
    path("check-out/", actions.check_out_specimens, name="check-out-specimens"),
    path("check-in/", actions.check_in_specimens, name="check-in-specimens"),
    path("relocate/", actions.relocate_specimens, name="relocate-specimens"),
    path("<uuid:pk>/place/", actions.place, name="place"),
    path("<uuid:pk>/relocate/", actions.relocate, name="relocate"),
    path("<uuid:pk>/check-out/", actions.check_out, name="check-out"),
    path("<uuid:pk>/check-in/", actions.check_in, name="check-in"),
    path("<uuid:pk>/transfer/", actions.transfer, name="transfer"),
    path("<uuid:pk>/consume/", actions.consume, name="consume"),
    path("<uuid:pk>/adjust/", actions.adjust, name="adjust"),
    path("<uuid:pk>/derive/", actions.derive, name="derive"),
    path("<uuid:pk>/hold/", actions.hold_add, name="hold-add"),
    path("<uuid:pk>/fields/", actions.record_fields, name="record-fields"),
    path("<uuid:pk>/identifiers/add/", actions.identifier_add, name="identifier-add"),
    path("identifiers/<uuid:pk>/end/", actions.identifier_end, name="identifier-end"),
    path("<uuid:pk>/thaw/", actions.thaw_record, name="thaw-record"),
    path("<uuid:pk>/correct/", actions.correct, name="correct"),
    path("<uuid:pk>/disposal/", actions.disposal_request, name="disposal-request"),
    path("ledger/<uuid:pk>/reverse/", actions.reverse, name="reverse"),
    path("holds/<uuid:pk>/release/", actions.hold_release, name="hold-release"),
    path("custody/<uuid:pk>/correct/", actions.custody_correct, name="custody-correct"),
    path("thaw/<uuid:pk>/correct/", actions.thaw_correct, name="thaw-correct"),
    path("disposals/<uuid:pk>/decide/", actions.disposal_decide, name="disposal-decide"),
    path("disposals/<uuid:pk>/execute/", actions.disposal_execute, name="disposal-execute"),
]

for segment, prefix, kind in CATALOGUE_ROUTES:
    urlpatterns += [
        path(f"{segment}/", views.catalogue_list, {"kind": kind}, name=f"{prefix}-list"),
        path(f"{segment}/new/", views.catalogue_edit, {"kind": kind}, name=f"{prefix}-create"),
        path(
            f"{segment}/<uuid:pk>/edit/",
            views.catalogue_edit,
            {"kind": kind},
            name=f"{prefix}-edit",
        ),
    ]
