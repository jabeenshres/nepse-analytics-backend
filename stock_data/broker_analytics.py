"""
Market-wide broker analytics.

Two views of the same floorsheet data:

* leaderboard: every broker's bought / sold / net / turnover over a range.
* detail: one broker's top buys, top sells, top net positions and daily flow.

Pure DB aggregation, no HTTP, so the functions are directly unit-testable.
"""
from django.db import connection
from django.db.models import Avg, Count, F, Sum

from .models import FloorsheetData

SORT_OPTIONS = ('turnover', 'net', 'bought', 'sold', 'broker')
METRICS = ('quantity', 'amount')


def _as_float(value):
    return float(value) if value is not None else 0.0


def _stocks_traded_map(start_date, end_date, exclude_self_trades=True):
    """Exact distinct-stock count per broker across both sides of a trade.

    Done as one UNION query because a Django ORM group-by over two different
    broker columns would need two queries and a union that Django cannot annotate.
    """
    self_trade_clause = (
        " AND buyer_broker <> seller_broker" if exclude_self_trades else ""
    )
    try:
        with connection.cursor() as cursor:
            cursor.execute(
                f"""
                SELECT broker, COUNT(DISTINCT stock_id)
                FROM (
                    SELECT buyer_broker AS broker, stock_id
                    FROM stock_data_floorsheetdata
                    WHERE transaction_date BETWEEN %s AND %s{self_trade_clause}
                    UNION
                    SELECT seller_broker AS broker, stock_id
                    FROM stock_data_floorsheetdata
                    WHERE transaction_date BETWEEN %s AND %s{self_trade_clause}
                ) AS combined
                GROUP BY broker
                """,
                [start_date, end_date, start_date, end_date],
            )
            return {row[0]: row[1] for row in cursor.fetchall()}
    except Exception:
        # Non-critical: the caller falls back to max(stocks_bought, stocks_sold).
        return {}


def compute_leaderboard(
    start_date,
    end_date,
    sort_by='turnover',
    limit=100,
    exclude_self_trades=True,
):
    """Return broker totals for the date range, ranked by ``sort_by``."""
    if sort_by not in SORT_OPTIONS:
        sort_by = 'turnover'

    base = FloorsheetData.objects.filter(
        transaction_date__gte=start_date,
        transaction_date__lte=end_date,
    )
    if exclude_self_trades:
        base = base.exclude(buyer_broker=F('seller_broker'))

    buyers = base.values('buyer_broker').annotate(
        bought_qty=Sum('quantity'),
        bought_amount=Sum('amount'),
        buy_count=Count('id'),
        stocks_bought=Count('stock', distinct=True),
    )
    sellers = base.values('seller_broker').annotate(
        sold_qty=Sum('quantity'),
        sold_amount=Sum('amount'),
        sell_count=Count('id'),
        stocks_sold=Count('stock', distinct=True),
    )

    rows = {}

    for row in buyers:
        broker = row['buyer_broker']
        rows[broker] = {
            'broker': broker,
            'bought_qty': row['bought_qty'] or 0,
            'bought_amount': _as_float(row['bought_amount']),
            'buy_count': row['buy_count'] or 0,
            'stocks_bought': row['stocks_bought'] or 0,
            'sold_qty': 0,
            'sold_amount': 0.0,
            'sell_count': 0,
            'stocks_sold': 0,
        }

    for row in sellers:
        broker = row['seller_broker']
        entry = rows.setdefault(broker, {
            'broker': broker,
            'bought_qty': 0,
            'bought_amount': 0.0,
            'buy_count': 0,
            'stocks_bought': 0,
            'sold_qty': 0,
            'sold_amount': 0.0,
            'sell_count': 0,
            'stocks_sold': 0,
        })
        entry['sold_qty'] = row['sold_qty'] or 0
        entry['sold_amount'] = _as_float(row['sold_amount'])
        entry['sell_count'] = row['sell_count'] or 0
        entry['stocks_sold'] = row['stocks_sold'] or 0

    exact_stocks = _stocks_traded_map(
        start_date, end_date, exclude_self_trades=exclude_self_trades
    )

    for entry in rows.values():
        entry['net_qty'] = entry['bought_qty'] - entry['sold_qty']
        entry['net_amount'] = round(
            entry['bought_amount'] - entry['sold_amount'], 2
        )
        entry['gross_qty'] = entry['bought_qty'] + entry['sold_qty']
        entry['turnover'] = round(
            entry['bought_amount'] + entry['sold_amount'], 2
        )
        entry['stocks_traded'] = exact_stocks.get(
            entry['broker'],
            max(entry['stocks_bought'], entry['stocks_sold']),
        )
        entry['position'] = (
            'ACCUMULATING' if entry['net_qty'] > 0
            else 'DISTRIBUTING' if entry['net_qty'] < 0
            else 'NEUTRAL'
        )
        entry['bought_amount'] = round(entry['bought_amount'], 2)
        entry['sold_amount'] = round(entry['sold_amount'], 2)

    if sort_by == 'bought':
        key = lambda r: r['bought_qty']
    elif sort_by == 'sold':
        key = lambda r: r['sold_qty']
    elif sort_by == 'net':
        key = lambda r: abs(r['net_qty'])
    elif sort_by == 'broker':
        key = lambda r: -r['broker']
    else:
        key = lambda r: r['turnover']

    ordered = sorted(rows.values(), key=key, reverse=True)
    if sort_by == 'broker':
        ordered = sorted(rows.values(), key=lambda r: r['broker'])

    limit = max(1, min(int(limit or 100), 100))
    ordered = ordered[:limit]

    for index, entry in enumerate(ordered, 1):
        entry['rank'] = index

    return ordered


def compute_broker_detail(
    broker,
    start_date,
    end_date,
    limit=10,
    metric='quantity',
    exclude_self_trades=True,
):
    """Return one broker's summary, top positions and daily flow."""
    if metric not in METRICS:
        metric = 'quantity'

    base = FloorsheetData.objects.filter(
        transaction_date__gte=start_date,
        transaction_date__lte=end_date,
    )
    if exclude_self_trades:
        base = base.exclude(buyer_broker=F('seller_broker'))

    buys = base.filter(buyer_broker=broker).values(
        'stock__symbol', 'stock__security_name'
    ).annotate(
        bought_qty=Sum('quantity'),
        bought_amount=Sum('amount'),
        buy_count=Count('id'),
        avg_buy_rate=Avg('rate'),
    )
    sells = base.filter(seller_broker=broker).values(
        'stock__symbol', 'stock__security_name'
    ).annotate(
        sold_qty=Sum('quantity'),
        sold_amount=Sum('amount'),
        sell_count=Count('id'),
        avg_sell_rate=Avg('rate'),
    )

    positions = {}

    for row in buys:
        symbol = row['stock__symbol']
        positions[symbol] = {
            'symbol': symbol,
            'security_name': row['stock__security_name'],
            'bought_qty': row['bought_qty'] or 0,
            'bought_amount': _as_float(row['bought_amount']),
            'buy_count': row['buy_count'] or 0,
            'avg_buy_rate': _as_float(row['avg_buy_rate']),
            'sold_qty': 0,
            'sold_amount': 0.0,
            'sell_count': 0,
            'avg_sell_rate': None,
        }

    for row in sells:
        symbol = row['stock__symbol']
        entry = positions.setdefault(symbol, {
            'symbol': symbol,
            'security_name': row['stock__security_name'],
            'bought_qty': 0,
            'bought_amount': 0.0,
            'buy_count': 0,
            'avg_buy_rate': None,
            'sold_qty': 0,
            'sold_amount': 0.0,
            'sell_count': 0,
            'avg_sell_rate': None,
        })
        entry['sold_qty'] = row['sold_qty'] or 0
        entry['sold_amount'] = _as_float(row['sold_amount'])
        entry['sell_count'] = row['sell_count'] or 0
        entry['avg_sell_rate'] = _as_float(row['avg_sell_rate'])

    total_bought_qty = sum(p['bought_qty'] for p in positions.values())
    total_sold_qty = sum(p['sold_qty'] for p in positions.values())

    for entry in positions.values():
        entry['net_qty'] = entry['bought_qty'] - entry['sold_qty']
        entry['net_amount'] = round(
            entry['bought_amount'] - entry['sold_amount'], 2
        )
        entry['position'] = (
            'ACCUMULATING' if entry['net_qty'] > 0
            else 'DISTRIBUTING' if entry['net_qty'] < 0
            else 'NEUTRAL'
        )
        entry['bought_share_pct'] = round(
            100.0 * entry['bought_qty'] / total_bought_qty, 2
        ) if total_bought_qty else 0
        entry['sold_share_pct'] = round(
            100.0 * entry['sold_qty'] / total_sold_qty, 2
        ) if total_sold_qty else 0
        entry['bought_amount'] = round(entry['bought_amount'], 2)
        entry['sold_amount'] = round(entry['sold_amount'], 2)

    if metric == 'amount':
        buy_key = lambda p: p['bought_amount']
        sell_key = lambda p: p['sold_amount']
        net_key = lambda p: abs(p['net_amount'])
    else:
        buy_key = lambda p: p['bought_qty']
        sell_key = lambda p: p['sold_qty']
        net_key = lambda p: abs(p['net_qty'])

    limit = max(1, min(int(limit or 10), 50))
    all_positions = list(positions.values())

    top_buys = sorted(all_positions, key=buy_key, reverse=True)[:limit]
    top_sells = sorted(all_positions, key=sell_key, reverse=True)[:limit]
    top_net = sorted(all_positions, key=net_key, reverse=True)[:limit]

    buy_daily = base.filter(buyer_broker=broker).values(
        'transaction_date'
    ).annotate(
        bought_qty=Sum('quantity'), bought_amount=Sum('amount')
    )
    sell_daily = base.filter(seller_broker=broker).values(
        'transaction_date'
    ).annotate(
        sold_qty=Sum('quantity'), sold_amount=Sum('amount')
    )

    daily = {}
    for row in buy_daily:
        day = row['transaction_date']
        daily[day] = {
            'date': day.isoformat(),
            'bought_qty': row['bought_qty'] or 0,
            'bought_amount': _as_float(row['bought_amount']),
            'sold_qty': 0,
            'sold_amount': 0.0,
        }
    for row in sell_daily:
        day = row['transaction_date']
        entry = daily.setdefault(day, {
            'date': day.isoformat(),
            'bought_qty': 0,
            'bought_amount': 0.0,
            'sold_qty': 0,
            'sold_amount': 0.0,
        })
        entry['sold_qty'] = row['sold_qty'] or 0
        entry['sold_amount'] = _as_float(row['sold_amount'])

    daily_rows = sorted(daily.values(), key=lambda row: row['date'])
    for row in daily_rows:
        row['net_qty'] = row['bought_qty'] - row['sold_qty']
        row['bought_amount'] = round(row['bought_amount'], 2)
        row['sold_amount'] = round(row['sold_amount'], 2)

    total_bought_amount = sum(p['bought_amount'] for p in positions.values())
    total_sold_amount = sum(p['sold_amount'] for p in positions.values())

    return {
        'broker': broker,
        'summary': {
            'bought_qty': total_bought_qty,
            'bought_amount': round(total_bought_amount, 2),
            'sold_qty': total_sold_qty,
            'sold_amount': round(total_sold_amount, 2),
            'net_qty': total_bought_qty - total_sold_qty,
            'net_amount': round(total_bought_amount - total_sold_amount, 2),
            'turnover': round(total_bought_amount + total_sold_amount, 2),
            'gross_qty': total_bought_qty + total_sold_qty,
            'stocks_traded': len(positions),
            'trades': (
                sum(p['buy_count'] for p in positions.values())
                + sum(p['sell_count'] for p in positions.values())
            ),
        },
        'top_buys': top_buys,
        'top_sells': top_sells,
        'top_net': top_net,
        'daily': daily_rows,
    }
