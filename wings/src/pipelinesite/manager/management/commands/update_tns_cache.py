"""Refresh the local Transient Name Server public-object catalog."""

from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from manager.st123.tns import update_public_catalog


class Command(BaseCommand):
    help = (
        'Download the daily TNS public-object catalog and rebuild the '
        'sqlite cache used by the mosaic viewer.'
    )

    def add_arguments(self, parser):
        parser.add_argument(
            '--zip',
            dest='zip_path',
            default='',
            help='Build from this zip or CSV instead of downloading.',
        )

    def handle(self, *args, **options):
        raw = (options.get('zip_path') or '').strip()
        zip_path = Path(raw) if raw else None
        if zip_path is not None and not zip_path.is_file():
            raise CommandError(f'TNS catalog file does not exist: {zip_path}')
        try:
            meta = update_public_catalog(zip_path=zip_path)
        except Exception as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(
            f"TNS catalog {meta.get('built_at') or 'unknown'}: "
            f"{meta.get('n_objects', 0)} objects "
            f"({meta.get('n_historic', 0)} historic) -> {meta.get('path')}"
        )
