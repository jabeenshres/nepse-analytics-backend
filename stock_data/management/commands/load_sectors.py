"""
Load sector labels from a CSV with ``symbol,sector`` columns.

Usage:
    python manage.py load_sectors --csv sectors.csv
    python manage.py load_sectors --csv sectors.csv --dry-run
"""
import csv
from collections import Counter

from django.core.management.base import BaseCommand, CommandError

from stock_data.models import Stock


class Command(BaseCommand):
    help = 'Load Stock.sector from a symbol,sector CSV'

    def add_arguments(self, parser):
        parser.add_argument('--csv', required=True, help='Path to symbol,sector CSV')
        parser.add_argument('--dry-run', action='store_true')

    def handle(self, *args, **options):
        path = options['csv']
        try:
            handle = open(path, newline='', encoding='utf-8-sig')
        except OSError as exc:
            raise CommandError(f'Cannot open {path}: {exc}') from exc

        with handle:
            reader = csv.DictReader(handle)
            if not reader.fieldnames:
                raise CommandError('CSV has no header row')
            symbols = {name.strip().lower() for name in reader.fieldnames}
            if 'symbol' not in symbols or 'sector' not in symbols:
                raise CommandError('CSV must contain symbol and sector columns')
            rows = list(reader)

        stocks = {stock.symbol.upper(): stock for stock in Stock.objects.all()}
        updates = []
        missing = []
        for row in rows:
            symbol = (row.get('symbol') or '').strip().upper()
            sector = (row.get('sector') or '').strip()
            if not symbol:
                continue
            stock = stocks.get(symbol)
            if stock is None:
                missing.append(symbol)
                continue
            if stock.sector != sector:
                stock.sector = sector
                updates.append(stock)

        if not options['dry_run'] and updates:
            Stock.objects.bulk_update(updates, ['sector'])
            from django.core.cache import cache
            cache.delete('stock-sectors-v2')

        self.stdout.write(
            f'rows={len(rows)} updated={len(updates)} missing={len(missing)}'
            + (' (dry run)' if options['dry_run'] else '')
        )
        if missing:
            self.stdout.write(self.style.WARNING(
                'Unknown symbols: ' + ', '.join(sorted(missing)[:30])
            ))
        distribution = Counter(stock.sector or '(blank)' for stock in stocks.values())
        self.stdout.write(
            'Current sectors: ' + ', '.join(
                f'{name}={count}' for name, count in distribution.most_common(12)
            )
        )
