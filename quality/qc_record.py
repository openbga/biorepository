"""What quality adds to a specimen record and to other apps' specimen lists, registered with
specimens.record_links in QualityConfig.ready (specimens never imports quality)."""

from django.urls import reverse

from accounts.roles import effective_roles
from specimens.models import Specimen

from . import qc_services as services


def specimen_section(user, specimen):
    """The quality control results section of a specimen record, or None for a non-reader."""
    roles = effective_roles(user)
    if not roles & set(services.READ_ROLES):
        return None
    data = services.specimen_results(actor=user, specimen=specimen)
    can_record = bool(roles & set(services.OPERATE_ROLES))
    can_manage = bool(roles & set(services.MANAGE_ROLES))
    record_reason = ""
    has_tests = False
    if can_record:
        has_tests = services.recordable_tests(actor=user).exists()
        if specimen.status in (Specimen.Status.DISPOSED, Specimen.Status.DISTRIBUTED):
            record_reason = (
                f"{specimen.get_status_display()}: results are recorded while the specimen is "
                "in the repository."
            )
        elif not has_tests:
            record_reason = "No active test is defined yet."
    record_url = reverse("quality:result-create", args=[specimen.pk]) if can_record else ""
    return {
        "template": "quality/_specimen_results.html",
        "latest": data["latest"],
        "versions": data["versions"],
        "count": data["count"],
        "record_url": record_url,
        "record_reason": record_reason,
        "can_record": can_record and not record_reason,
        "can_manage": can_manage,
        "tests_url": reverse("quality:qc-test-list"),
    }


def latest_rows(user, specimen_ids):
    """{specimen id: [latest result per test]} for a reader; {} otherwise."""
    if not effective_roles(user) & set(services.READ_ROLES):
        return {}
    return {
        specimen_id: [
            {
                "test_code": result.test.code,
                "test_name": result.test.name,
                "display": result.current.display,
                "numeric": result.current.value is not None,
                "measured_at": result.current.measured_at,
            }
            for result in results
        ]
        for specimen_id, results in services.latest_results(specimen_ids).items()
    }
