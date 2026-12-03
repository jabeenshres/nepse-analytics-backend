"""
Import broker names from a CSV with ``number,name[,city]`` columns.

Usage:
    python manage.py import_brokers --csv brokers.csv
    python manage.py import_brokers --csv brokers.csv --dry-run
"""
import csv

from django.core.management.base import BaseCommand, CommandError

from stock_data.models import Broker


class Command(BaseCommand):
    help = 'Import or update broker names from a CSV'

    def add_arguments(self, parser):
        parser.add_argument('--csv', required=True, help='Path to number,name,city CSV')
        parser.add_argument('--dry-run', action='store_true')

    def handle(self, *args, **options):
        path = options['csv']
        try:
            handle = open(path, newline='', encoding='utf-8-sig')
        except OSError as exc:
            raise CommandError(f'Cannot open {path}: {exc}') from exc

        created = updated = skipped = 0
        with handle:
            reader = csv.DictReader(handle)
            if not reader.fieldnames:
                raise CommandError('CSV has no header row')
            for row in reader:
                raw_number = (row.get('number') or row.get('broker') or '').strip()
                name = (row.get('name') or '').strip()
                city = (row.get('city') or '').strip()
                try:
                    number = int(raw_number)
                except (TypeError, ValueError):
                    skipped += 1
                    continue
                if number <= 0 or not name:
                    skipped += 1
                    continue
                if options['dry_run']:
                    exists = Broker.objects.filter(number=number).exists()
                    created += 0 if exists else 1
                    updated += 1 if exists else 0
                    continue
                _, was_created = Broker.objects.update_or_create(
                    number=number,
                    defaults={'name': name, 'city': city},
                )
                if was_created:
                    created += 1
                else:
                    updated += 1

        self.stdout.write(
            f'created={created} updated={updated} skipped={skipped}'
            + (' (dry run)' if options['dry_run'] else '')
        )
