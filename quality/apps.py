from django.apps import AppConfig


class QualityConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "quality"

    def ready(self):
        from specimens.record_links import QC_RESULT_SOURCES, SECTION_SOURCES

        from .qc_record import latest_rows, specimen_section

        if specimen_section not in SECTION_SOURCES:
            SECTION_SOURCES.append(specimen_section)
        if latest_rows not in QC_RESULT_SOURCES:
            QC_RESULT_SOURCES.append(latest_rows)
