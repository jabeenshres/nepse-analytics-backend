"""Deterministic watchlist alerts evaluated after the daily data load."""
from django.db.models import F, Max, Sum

from .models import FloorsheetData, StockData, Watchlist, WatchlistAlert


def evaluate_watchlist_alerts(target_date=None):
    """Create simple price/volume alerts for watched stocks. Returns count."""
    if target_date is None:
        target_date = StockData.objects.aggregate(latest=Max('date'))['latest']
    if target_date is None:
        return 0

    created = 0
    entries = Watchlist.objects.select_related('stock').all()
    for entry in entries:
        rows = list(
            StockData.objects.filter(stock=entry.stock, date__lte=target_date)
            .order_by('-date')
            .values('date', 'close_price', 'previous_day_close_price', 'total_traded_quantity')[:21]
        )
        if not rows:
            continue
        latest = rows[0]
        if latest['date'] != target_date:
            continue

        close = float(latest['close_price'])
        prev = (
            float(latest['previous_day_close_price'])
            if latest['previous_day_close_price'] is not None
            else (float(rows[1]['close_price']) if len(rows) > 1 else None)
        )
        if prev:
            change = (close - prev) / prev * 100
            if abs(change) >= 5:
                message = (
                    f"{entry.stock.symbol} moved {change:+.2f}% on "
                    f"{target_date.isoformat()}"
                )
                _, was_created = WatchlistAlert.objects.get_or_create(
                    user=entry.user,
                    stock=entry.stock,
                    alert_date=target_date,
                    alert_type='price_move',
                    defaults={'message': message},
                )
                created += 1 if was_created else 0

        baseline = [row['total_traded_quantity'] for row in rows[1:21]]
        if baseline and sum(baseline) > 0:
            avg = sum(baseline) / len(baseline)
            ratio = float(latest['total_traded_quantity']) / avg if avg else 0
            if ratio >= 2:
                message = (
                    f"{entry.stock.symbol} volume {ratio:.1f}× its 20-day "
                    f"average on {target_date.isoformat()}"
                )
                _, was_created = WatchlistAlert.objects.get_or_create(
                    user=entry.user,
                    stock=entry.stock,
                    alert_date=target_date,
                    alert_type='volume_spike',
                    defaults={'message': message},
                )
                created += 1 if was_created else 0

        # Three consecutive broker net-buying days for the watched stock.
        recent_days = list(
            FloorsheetData.objects.order_by()
            .filter(transaction_date__lte=target_date)
            .values_list('transaction_date', flat=True)
            .distinct()
            .order_by('-transaction_date')[:3]
        )
        if len(recent_days) == 3:
            base = FloorsheetData.objects.filter(
                stock=entry.stock,
                transaction_date__in=recent_days,
            ).exclude(buyer_broker=F('seller_broker'))
            net = {}
            for row in base.values('buyer_broker', 'transaction_date').annotate(qty=Sum('quantity')):
                net.setdefault(row['buyer_broker'], {}).setdefault(row['transaction_date'], 0)
                net[row['buyer_broker']][row['transaction_date']] += row['qty'] or 0
            for row in base.values('seller_broker', 'transaction_date').annotate(qty=Sum('quantity')):
                net.setdefault(row['seller_broker'], {}).setdefault(row['transaction_date'], 0)
                net[row['seller_broker']][row['transaction_date']] -= row['qty'] or 0
            streaking = [
                broker for broker, values in net.items()
                if all(values.get(day, 0) > 0 for day in recent_days)
            ]
            if streaking:
                message = (
                    f"{entry.stock.symbol}: broker(s) "
                    f"{', '.join(str(b) for b in sorted(streaking)[:5])} net bought "
                    f"for 3 consecutive sessions"
                )
                _, was_created = WatchlistAlert.objects.get_or_create(
                    user=entry.user,
                    stock=entry.stock,
                    alert_date=target_date,
                    alert_type='broker_streak',
                    defaults={'message': message},
                )
                created += 1 if was_created else 0
    return created
