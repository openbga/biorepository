from django.core.management.base import BaseCommand, CommandError

from accounts.models import DailySummary
from accounts.summaries import available, send_summary


class Command(BaseCommand):
    help = "Email each opted-in staff member their nonempty dashboard queues once a day."

    def handle(self, *args, **options):
        if not available():
            self.stdout.write("Daily summaries are disabled.")
            return
        users = DailySummary.objects.filter(enabled=True).values_list("user_id", flat=True)
        sent = failed = 0
        for user_id in users:
            try:
                if send_summary(user_id):
                    sent += 1
            except Exception as exc:
                # A backend error can contain an address or message. Keep it out of logs.
                self.stderr.write(f"Summary failed for account {user_id} ({type(exc).__name__}).")
                failed += 1
        self.stdout.write(f"Daily summaries sent: {sent}")
        if failed:
            raise CommandError(f"Daily summaries failed: {failed}")
