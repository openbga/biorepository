from django.urls import path

from . import deviation_views, location_check_views, qc_views, training_views, views

app_name = "quality"
urlpatterns = [
    path("training/", training_views.training_list, name="training-list"),
    path("training/export/", training_views.training_export, name="training-export"),
    path("training/new/", training_views.training_create, name="training-create"),
    path("training/<int:pk>/", training_views.training_detail, name="training-detail"),
    path("training/<int:pk>/edit/", training_views.training_edit, name="training-edit"),
    path("training/<int:pk>/complete/", training_views.training_complete, name="training-complete"),
    path("training/<int:pk>/correct/", training_views.training_correct, name="training-correct"),
    path("training/<int:pk>/cancel/", training_views.training_cancel, name="training-cancel"),
    path("deviations/", deviation_views.deviation_list, name="deviation-list"),
    path("deviations/export/", deviation_views.deviation_export, name="deviation-export"),
    path("deviations/new/", deviation_views.deviation_create, name="deviation-create"),
    path("deviations/<int:pk>/", deviation_views.deviation_detail, name="deviation-detail"),
    path("deviations/<int:pk>/edit/", deviation_views.deviation_edit, name="deviation-edit"),
    path("deviations/<int:pk>/submit/", deviation_views.deviation_submit, name="deviation-submit"),
    path("deviations/<int:pk>/review/", deviation_views.deviation_review, name="deviation-review"),
    path("deviations/<int:pk>/reopen/", deviation_views.deviation_reopen, name="deviation-reopen"),
    path("audits/", views.audit_list, name="audit-list"),
    path("audits/export/", views.audit_export, name="audit-export"),
    path("audits/new/", views.audit_create, name="audit-create"),
    path("audits/<int:pk>/", views.audit_detail, name="audit-detail"),
    path("audits/<int:pk>/complete/", views.audit_complete, name="audit-complete"),
    path("audits/<int:pk>/cancel/", views.audit_cancel, name="audit-cancel"),
    path(
        "location-checks/",
        location_check_views.location_check_list,
        name="location-check-list",
    ),
    path(
        "location-checks/export/",
        location_check_views.location_check_export,
        name="location-check-export",
    ),
    path(
        "location-checks/new/",
        location_check_views.location_check_create,
        name="location-check-create",
    ),
    path(
        "location-checks/<int:pk>/",
        location_check_views.location_check_detail,
        name="location-check-detail",
    ),
    path(
        "location-checks/<int:pk>/list.pdf",
        location_check_views.location_check_pdf,
        name="location-check-pdf",
    ),
    path(
        "location-checks/<int:pk>/complete/",
        location_check_views.location_check_complete,
        name="location-check-complete",
    ),
    path(
        "location-checks/<int:pk>/cancel/",
        location_check_views.location_check_cancel,
        name="location-check-cancel",
    ),
    path("tests/", qc_views.test_list, name="qc-test-list"),
    path("tests/new/", qc_views.test_edit, name="qc-test-create"),
    path("tests/<uuid:pk>/edit/", qc_views.test_edit, name="qc-test-edit"),
    path("tests/<uuid:pk>/history/", qc_views.test_history, name="qc-test-history"),
    path("results/", qc_views.result_list, name="result-list"),
    path("results/export/", qc_views.result_export, name="result-export"),
    path(
        "results/record/<uuid:specimen_pk>/",
        qc_views.result_create,
        name="result-create",
    ),
    path("results/<uuid:pk>/correct/", qc_views.result_correct, name="result-correct"),
    path("results/<uuid:pk>/withdraw/", qc_views.result_withdraw, name="result-withdraw"),
]
