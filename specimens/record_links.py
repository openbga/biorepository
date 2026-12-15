"""Rows and sections other apps add to a specimen record, without specimens importing them.

DISTRIBUTION_SOURCES holds callables (user, specimen) -> [{"label", "url", "status_label",
"status_tone"}]. The distribution app registers its source in its AppConfig.ready, so specimens
never imports distribution (presentation only). Each source checks the viewing user's own read
permission and returns [] for a user who may not see its records.

SECTION_SOURCES holds callables (user, specimen) -> a dict with "template" (the owning app's
partial, rendered on the specimen record with the dict as `section`) and its context, or None
for a user who may not read it. The quality app registers its quality control results section.

QC_RESULT_SOURCES holds callables (user, specimen ids) -> {specimen id: [{"test_code",
"test_name", "display", "numeric", "measured_at"}]} ("numeric" is true for a number, false for a
listed value): the latest effective quality control result per test for many specimens in a
constant number of queries, {} for a user who may not read them. Other apps (distribution's
allocation view) read quality control results through `latest_qc_results` without importing
quality.
"""

DISTRIBUTION_SOURCES = []
SECTION_SOURCES = []
QC_RESULT_SOURCES = []


def distribution_rows(user, specimen):
    rows = []
    for source in DISTRIBUTION_SOURCES:
        rows.extend(source(user, specimen))
    return rows


def record_sections(user, specimen):
    sections = []
    for source in SECTION_SOURCES:
        section = source(user, specimen)
        if section:
            sections.append(section)
    return sections


def latest_qc_results(user, specimen_ids):
    found = {}
    ids = list(specimen_ids)
    for source in QC_RESULT_SOURCES:
        for specimen_id, rows in source(user, ids).items():
            found.setdefault(specimen_id, []).extend(rows)
    return found
