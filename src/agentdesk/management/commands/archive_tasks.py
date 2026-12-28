from datetime import timedelta

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from agentdesk.models import Task


class Command(BaseCommand):
    help = "Schedule daily with --days N to archive approved tasks. Restored tasks stay active."

    def add_arguments(self, parser):
        parser.add_argument("--days", type=int, required=True)

    def handle(self, *args, days, **options):
        if not 1 <= days <= 36500:
            raise CommandError("Expected 1–36500 days")
        now = timezone.now()
        count = Task.objects.filter(state=Task.State.DONE, remote__isnull=True, keep_active=False,
                                    archived_at__isnull=True, modified__lte=now-timedelta(days=days)
                                    ).update(archived_at=now)
        self.stdout.write(str(count))
