from django.apps import AppConfig


class DistributionConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "distribution"
    verbose_name = "Distribution"

    def ready(self):
        from specimens import arrivals, visits
        from specimens.record_links import DISTRIBUTION_SOURCES

        from .incoming_services import link_specimens, open_shipment_choices
        from .queries import study_visit_choices
        from .record_rows import specimen_arrival, specimen_rows

        if study_visit_choices not in visits.READERS:
            visits.READERS.append(study_visit_choices)
        if specimen_rows not in DISTRIBUTION_SOURCES:
            DISTRIBUTION_SOURCES.append(specimen_rows)
        if not arrivals.ARRIVALS:
            arrivals.ARRIVALS.append(
                arrivals.Arrivals(
                    open_choices=open_shipment_choices,
                    link=link_specimens,
                    shown=specimen_arrival,
                )
            )
