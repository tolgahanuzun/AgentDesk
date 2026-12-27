import json

from django.core.management.base import BaseCommand, CommandError

from agentdesk.journal import maintain


class Command(BaseCommand):
    help = "Apply system log retention and quota rules"

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true")

    def handle(self, **options):
        try:
            result = maintain(dry=options["dry_run"])
        except OSError as exc:
            raise CommandError("Log cleanup failed. Check permissions and storage.") from exc
        self.stdout.write(json.dumps(dict(result, dry_run=options["dry_run"])))
