"""
Market-wide broker analytics built directly from FloorsheetData.

All functions return JSON-ready dictionaries. They deliberately use a small
number of grouped queries and merge them in Python; no per-row model loading and
no pandas.
"""
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal

from django.db.models import Avg, Count, F, Max, OuterRef, Q, Subquery, Sum

from .models import Broker, FloorsheetData, Stock, StockData

STOCK_TYPE_ALL = 'all'


def _float(value):
    return float(value) if value is not None else 0.0


def broker_name_map():
    """String-keyed broker number -> name lookup for JSON responses."""
    return {
        str(row['number']): row['name']
        for row in Broker.objects.values('number', 'name')
    }


def _stock_type_filter(queryset, stock_type, sector=None):
    if stock_type and stock_type.lower() != STOCK_TYPE_ALL:
        queryset = queryset.filter(stock__stock_type=stock_type)
    if sector:
        queryset = queryset.filter(stock__sector__iexact=sector)
    return queryset


def _self_trade_filter(queryset, exclude_self_trades):
    if exclude_self_trades:
        return queryset.exclude(buyer_broker=F('seller_broker'))
    return queryset


def _side_rows(base, side):
    return (
        base.values('stock_id', side, 'transaction_date')
        .annotate(qty=Sum('quantity'), amount=Sum('amount'), trades=Count('id'))
    )


def _stock_meta(stock_ids):
    return {
        row['id']: row
        for row in Stock.objects.filter(id__in=stock_ids).values(
            'id', 'symbol', 'security_name', 'stock_type', 'sector'
        )
    }


def _latest_prices(stock_ids):
    latest_close = StockData.objects.filter(
        stock_id=OuterRef('pk')
    ).order_by('-date').values('close_price')[:1]
    return {
        row['id']: _float(row['latest_close'])
        for row in Stock.objects.filter(id__in=stock_ids).annotate(
            latest_close=Subquery(latest_close)
        ).values('id', 'latest_close')
    }


def compute_streaks(
    start_date,
    end_date,
    min_streak=3,
    side='buy',
    stock_type='stock',
    sector=None,
    limit=50,
    exclude_self_trades=True,
):
    """Consecutive most-recent trading days with net buying or selling."""
    side = side if side in ('buy', 'sell') else 'buy'
    min_streak = max(1, min(int(min_streak or 3), 365))
    limit = max(1, min(int(limit or 50), 200))

    base = FloorsheetData.objects.filter(
        transaction_date__gte=start_date,
        transaction_date__lte=end_date,
    )
    base = _stock_type_filter(base, stock_type, sector)
    base = _self_trade_filter(base, exclude_self_trades)

    trading_dates = list(
        base.order_by().values_list('transaction_date', flat=True).distinct()
    )
    trading_dates.sort()

    net_by_key = defaultdict(int)
    total_net = defaultdict(int)
    for row in _side_rows(base, 'buyer_broker'):
        key = (row['stock_id'], row['buyer_broker'])
        net_by_key[(key, row['transaction_date'])] += row['qty'] or 0
        total_net[key] += row['qty'] or 0
    for row in _side_rows(base, 'seller_broker'):
        key = (row['stock_id'], row['seller_broker'])
        net_by_key[(key, row['transaction_date'])] -= row['qty'] or 0
        total_net[key] -= row['qty'] or 0

    buy_stats = {
        (row['stock_id'], row['buyer_broker']): row
        for row in base.values('stock_id', 'buyer_broker').annotate(
            avg_rate=Avg('rate'), bought_qty=Sum('quantity')
        )
    }
    sell_stats = {
        (row['stock_id'], row['seller_broker']): row
        for row in base.values('stock_id', 'seller_broker').annotate(
            avg_rate=Avg('rate'), sold_qty=Sum('quantity')
        )
    }

    stock_ids = {key[0] for key in total_net}
    stocks = _stock_meta(stock_ids)
    prices = _latest_prices(stock_ids)

    streaks = []
    for (stock_id, broker), net_total in total_net.items():
        running = 0
        for day in reversed(trading_dates):
            value = net_by_key.get(((stock_id, broker), day), 0)
            continues = value > 0 if side == 'buy' else value < 0
            if not continues:
                break
            running += 1

        if running < min_streak:
            continue

        stock = stocks.get(stock_id, {})
        buy = buy_stats.get((stock_id, broker), {})
        sell = sell_stats.get((stock_id, broker), {})
        streaks.append({
            'symbol': stock.get('symbol'),
            'security_name': stock.get('security_name'),
            'stock_type': stock.get('stock_type'),
            'sector': stock.get('sector') or '',
            'broker': broker,
            'streak_days': running,
            'total_net_qty': net_total,
            'avg_buy_rate': round(_float(buy.get('avg_rate')), 2),
            'avg_sell_rate': round(_float(sell.get('avg_rate')), 2),
            'current_price': prices.get(stock_id),
            'side': side,
        })

    streaks.sort(key=lambda row: (row['streak_days'], abs(row['total_net_qty'])), reverse=True)
    return {
        'date_range': {'start': start_date.isoformat(), 'end': end_date.isoformat()},
        'trading_days': len(trading_dates),
        'side': side,
        'min_streak': min_streak,
        'count': len(streaks[:limit]),
        'streaks': streaks[:limit],
    }


def compute_concentration(
    start_date,
    end_date,
    min_turnover=0,
    sort='top3',
    limit=50,
    stock_type='stock',
    sector=None,
    exclude_self_trades=True,
):
    """Per-stock buyer concentration metrics."""
    base = FloorsheetData.objects.filter(
        transaction_date__gte=start_date,
        transaction_date__lte=end_date,
    )
    base = _stock_type_filter(base, stock_type, sector)
    base = _self_trade_filter(base, exclude_self_trades)

    buy_by_broker = defaultdict(dict)
    sell_by_broker = defaultdict(dict)

    for row in base.values('stock_id', 'buyer_broker').annotate(
        qty=Sum('quantity'), amount=Sum('amount')
    ):
        buy_by_broker[row['stock_id']][row['buyer_broker']] = row
    for row in base.values('stock_id', 'seller_broker').annotate(
        qty=Sum('quantity'), amount=Sum('amount')
    ):
        sell_by_broker[row['stock_id']][row['seller_broker']] = row

    stock_ids = set(buy_by_broker) | set(sell_by_broker)
    stocks = _stock_meta(stock_ids)
    rows = []

    for stock_id in stock_ids:
        stock = stocks.get(stock_id, {})
        buyers = buy_by_broker.get(stock_id, {})
        sellers = sell_by_broker.get(stock_id, {})

        buyer_qty = sum((row['qty'] or 0) for row in buyers.values())
        seller_qty = sum((row['qty'] or 0) for row in sellers.values())
        buy_amount = sum(_float(row['amount']) for row in buyers.values())
        sell_amount = sum(_float(row['amount']) for row in sellers.values())
        turnover = buy_amount + sell_amount

        if turnover < min_turnover:
            continue

        top_buyers = sorted(
            (row['qty'] or 0 for row in buyers.values()), reverse=True
        )
        top_sellers = sorted(
            (row['qty'] or 0 for row in sellers.values()), reverse=True
        )

        buyer_hhi = (
            sum(((qty / buyer_qty) * 100) ** 2 for qty in top_buyers)
            if buyer_qty else 0.0
        )
        net_by_broker = defaultdict(int)
        for broker, row in buyers.items():
            net_by_broker[broker] += row['qty'] or 0
        for broker, row in sellers.items():
            net_by_broker[broker] -= row['qty'] or 0
        top_net_buyers = sorted(
            (max(value, 0) for value in net_by_broker.values()), reverse=True
        )[:5]

        rows.append({
            'symbol': stock.get('symbol'),
            'security_name': stock.get('security_name'),
            'stock_type': stock.get('stock_type'),
            'sector': stock.get('sector') or '',
            'turnover': round(turnover, 2),
            'bought_qty': buyer_qty,
            'sold_qty': seller_qty,
            'net_qty': buyer_qty - seller_qty,
            'brokers_active': len(set(buyers) | set(sellers)),
            'top1_buyer_share_pct': round(
                (top_buyers[0] / buyer_qty) * 100, 2
            ) if buyer_qty and top_buyers else 0.0,
            'top3_buyer_share_pct': round(
                (sum(top_buyers[:3]) / buyer_qty) * 100, 2
            ) if buyer_qty else 0.0,
            'top1_seller_share_pct': round(
                (top_sellers[0] / seller_qty) * 100, 2
            ) if seller_qty and top_sellers else 0.0,
            'buyer_hhi': round(buyer_hhi, 2),
            'top5_net_buy_qty': sum(top_net_buyers),
        })

    sort_key = {
        'turnover': lambda row: row['turnover'],
        'top1_buyer': lambda row: row['top1_buyer_share_pct'],
        'top1_seller': lambda row: row['top1_seller_share_pct'],
        'hhi': lambda row: row['buyer_hhi'],
        'net5': lambda row: row['top5_net_buy_qty'],
        'top3': lambda row: row['top3_buyer_share_pct'],
    }.get(sort, lambda row: row['top3_buyer_share_pct'])
    rows.sort(key=sort_key, reverse=True)

    return {
        'date_range': {'start': start_date.isoformat(), 'end': end_date.isoformat()},
        'sort': sort,
        'count': len(rows[:limit]),
        'stocks': rows[:limit],
    }


def compute_stock_flow(
    start_date,
    end_date,
    stock_type='stock',
    sector=None,
    limit=50,
    exclude_self_trades=True,
):
    """Per-stock broker buy/sell breadth."""
    base = _stock_type_filter(
        FloorsheetData.objects.filter(
            transaction_date__gte=start_date,
            transaction_date__lte=end_date,
        ),
        stock_type,
        sector,
    )
    base = _self_trade_filter(base, exclude_self_trades)

    net = defaultdict(lambda: defaultdict(int))
    for row in base.values('stock_id', 'buyer_broker').annotate(qty=Sum('quantity')):
        net[row['stock_id']][row['buyer_broker']] += row['qty'] or 0
    for row in base.values('stock_id', 'seller_broker').annotate(qty=Sum('quantity')):
        net[row['stock_id']][row['seller_broker']] -= row['qty'] or 0

    stock_ids = set(net)
    stocks = _stock_meta(stock_ids)
    rows = []
    for stock_id, brokers in net.items():
        positive = [value for value in brokers.values() if value > 0]
        negative = [value for value in brokers.values() if value < 0]
        top5 = sum(sorted(positive, reverse=True)[:5])
        total_net = sum(brokers.values())
        stock = stocks.get(stock_id, {})
        rows.append({
            'symbol': stock.get('symbol'),
            'security_name': stock.get('security_name'),
            'stock_type': stock.get('stock_type'),
            'sector': stock.get('sector') or '',
            'brokers_net_buying': len(positive),
            'brokers_net_selling': len(negative),
            'buyer_seller_ratio': (
                round(len(positive) / len(negative), 2) if negative else None
            ),
            'top5_net_buy_qty': top5,
            'total_net_qty': total_net,
        })

    accumulated = sorted(rows, key=lambda row: row['total_net_qty'], reverse=True)
    distributed = sorted(rows, key=lambda row: row['total_net_qty'])
    return {
        'date_range': {'start': start_date.isoformat(), 'end': end_date.isoformat()},
        'accumulated': accumulated[:limit],
        'distributed': distributed[:limit],
    }


def compute_broker_compare(
    broker_ids,
    start_date,
    end_date,
    exclude_self_trades=True,
):
    base = FloorsheetData.objects.filter(
        transaction_date__gte=start_date,
        transaction_date__lte=end_date,
    )
    base = _self_trade_filter(base, exclude_self_trades)

    buys = base.filter(buyer_broker__in=broker_ids)
    sells = base.filter(seller_broker__in=broker_ids)

    summaries = {
        broker: {
            'broker': broker,
            'bought_qty': 0,
            'bought_amount': 0.0,
            'sold_qty': 0,
            'sold_amount': 0.0,
            'net_qty': 0,
            'turnover': 0.0,
            'stocks_traded': 0,
        }
        for broker in broker_ids
    }
    broker_stocks = defaultdict(set)

    positions = defaultdict(lambda: defaultdict(lambda: {'bought': 0, 'sold': 0}))
    for row in buys.values('buyer_broker', 'stock_id').annotate(
        qty=Sum('quantity'), amount=Sum('amount')
    ):
        broker = row['buyer_broker']
        summaries[broker]['bought_qty'] += row['qty'] or 0
        summaries[broker]['bought_amount'] += _float(row['amount'])
        broker_stocks[broker].add(row['stock_id'])
        positions[row['stock_id']][broker]['bought'] += row['qty'] or 0
    for row in sells.values('seller_broker', 'stock_id').annotate(
        qty=Sum('quantity'), amount=Sum('amount')
    ):
        broker = row['seller_broker']
        summaries[broker]['sold_qty'] += row['qty'] or 0
        summaries[broker]['sold_amount'] += _float(row['amount'])
        broker_stocks[broker].add(row['stock_id'])
        positions[row['stock_id']][broker]['sold'] += row['qty'] or 0

    for summary in summaries.values():
        summary['net_qty'] = summary['bought_qty'] - summary['sold_qty']
        summary['turnover'] = round(
            summary['bought_amount'] + summary['sold_amount'], 2
        )
        summary['bought_amount'] = round(summary['bought_amount'], 2)
        summary['sold_amount'] = round(summary['sold_amount'], 2)
        summary['stocks_traded'] = len(broker_stocks[summary['broker']])

    stock_ids = set(positions)
    stocks = _stock_meta(stock_ids)
    common = []
    for stock_id, by_broker in positions.items():
        if len(by_broker) < 2:
            continue
        stock = stocks.get(stock_id, {})
        row = {
            'symbol': stock.get('symbol'),
            'security_name': stock.get('security_name'),
            'stock_type': stock.get('stock_type'),
            'sector': stock.get('sector') or '',
            'net_by_broker': {},
        }
        for broker in broker_ids:
            values = by_broker.get(broker)
            if values:
                row['net_by_broker'][str(broker)] = values['bought'] - values['sold']
        common.append(row)

    daily = {broker: {} for broker in broker_ids}
    for row in buys.values('buyer_broker', 'transaction_date').annotate(
        qty=Sum('quantity')
    ):
        daily[row['buyer_broker']].setdefault(
            row['transaction_date'].isoformat(), {'net_qty': 0}
        )['net_qty'] += row['qty'] or 0
    for row in sells.values('seller_broker', 'transaction_date').annotate(
        qty=Sum('quantity')
    ):
        daily[row['seller_broker']].setdefault(
            row['transaction_date'].isoformat(), {'net_qty': 0}
        )['net_qty'] -= row['qty'] or 0

    return {
        'date_range': {'start': start_date.isoformat(), 'end': end_date.isoformat()},
        'brokers': [summaries[broker] for broker in broker_ids],
        'common_stocks': common,
        'daily': {
            str(broker): [
                {'date': day, 'net_qty': value['net_qty']}
                for day, value in sorted(values.items())
            ]
            for broker, values in daily.items()
        },
    }


def compute_pairs(
    stock,
    start_date,
    end_date,
    exclude_self_trades=True,
    limit=20,
):
    base = FloorsheetData.objects.filter(
        stock=stock,
        transaction_date__gte=start_date,
        transaction_date__lte=end_date,
    )
    base = _self_trade_filter(base, exclude_self_trades)

    rows = list(
        base.values('buyer_broker', 'seller_broker').annotate(
            quantity=Sum('quantity'),
            amount=Sum('amount'),
            trades=Count('id'),
        ).order_by('-quantity')[:limit]
    )
    totals = base.aggregate(
        quantity=Sum('quantity'), amount=Sum('amount'), trades=Count('id')
    )
    total_qty = totals['quantity'] or 0
    for row in rows:
        row['quantity'] = row['quantity'] or 0
        row['amount'] = round(_float(row['amount']), 2)
        row['share_pct'] = round(row['quantity'] / total_qty * 100, 2) if total_qty else 0
    return {
        'symbol': stock.symbol,
        'security_name': stock.security_name,
        'date_range': {'start': start_date.isoformat(), 'end': end_date.isoformat()},
        'exclude_self_trades': exclude_self_trades,
        'totals': {
            'quantity': total_qty,
            'amount': round(_float(totals['amount']), 2),
            'trades': totals['trades'] or 0,
        },
        'pairs': rows,
    }


def compute_matrix(
    start_date,
    end_date,
    n=10,
    m=10,
    stock_type='stock',
    sector=None,
    exclude_self_trades=True,
):
    n = max(1, min(int(n or 10), 30))
    m = max(1, min(int(m or 10), 30))
    base = _stock_type_filter(
        FloorsheetData.objects.filter(
            transaction_date__gte=start_date,
            transaction_date__lte=end_date,
        ),
        stock_type,
        sector,
    )
    base = _self_trade_filter(base, exclude_self_trades)

    broker_turnover = defaultdict(float)
    stock_turnover = defaultdict(float)
    for row in base.values('buyer_broker', 'stock_id').annotate(amount=Sum('amount')):
        broker_turnover[row['buyer_broker']] += _float(row['amount'])
        stock_turnover[row['stock_id']] += _float(row['amount'])
    for row in base.values('seller_broker', 'stock_id').annotate(amount=Sum('amount')):
        broker_turnover[row['seller_broker']] += _float(row['amount'])
        stock_turnover[row['stock_id']] += _float(row['amount'])

    top_brokers = [
        broker for broker, _ in sorted(
            broker_turnover.items(), key=lambda item: item[1], reverse=True
        )[:n]
    ]
    top_stocks = [
        stock_id for stock_id, _ in sorted(
            stock_turnover.items(), key=lambda item: item[1], reverse=True
        )[:m]
    ]

    net = defaultdict(int)
    for row in base.filter(
        buyer_broker__in=top_brokers, stock_id__in=top_stocks
    ).values('buyer_broker', 'stock_id').annotate(qty=Sum('quantity')):
        net[(row['stock_id'], row['buyer_broker'])] += row['qty'] or 0
    for row in base.filter(
        seller_broker__in=top_brokers, stock_id__in=top_stocks
    ).values('seller_broker', 'stock_id').annotate(qty=Sum('quantity')):
        net[(row['stock_id'], row['seller_broker'])] -= row['qty'] or 0

    stocks = _stock_meta(top_stocks)
    matrix = []
    for stock_id in top_stocks:
        stock = stocks.get(stock_id, {})
        matrix.append({
            'symbol': stock.get('symbol'),
            'security_name': stock.get('security_name'),
            'net': {str(broker): net.get((stock_id, broker), 0) for broker in top_brokers},
        })

    return {
        'date_range': {'start': start_date.isoformat(), 'end': end_date.isoformat()},
        'brokers': [
            {
                'broker': broker,
                'turnover': round(broker_turnover[broker], 2),
            }
            for broker in top_brokers
        ],
        'stocks': [
            {
                'symbol': (stocks.get(stock_id) or {}).get('symbol'),
                'security_name': (stocks.get(stock_id) or {}).get('security_name'),
                'turnover': round(stock_turnover[stock_id], 2),
            }
            for stock_id in top_stocks
        ],
        'matrix': matrix,
    }


def compute_market_share(
    start_date,
    end_date,
    granularity='day',
    top=10,
    exclude_self_trades=True,
):
    granularity = 'week' if granularity == 'week' else 'day'
    top = max(1, min(int(top or 10), 30))
    base = FloorsheetData.objects.filter(
        transaction_date__gte=start_date,
        transaction_date__lte=end_date,
    )
    base = _self_trade_filter(base, exclude_self_trades)

    turnover = defaultdict(float)
    for row in base.values('buyer_broker', 'transaction_date').annotate(
        amount=Sum('amount')
    ):
        turnover[(row['buyer_broker'], row['transaction_date'])] += _float(row['amount'])
    for row in base.values('seller_broker', 'transaction_date').annotate(
        amount=Sum('amount')
    ):
        turnover[(row['seller_broker'], row['transaction_date'])] += _float(row['amount'])

    broker_totals = defaultdict(float)
    for (broker, _day), amount in turnover.items():
        broker_totals[broker] += amount
    top_brokers = [
        broker for broker, _ in sorted(
            broker_totals.items(), key=lambda item: item[1], reverse=True
        )[:top]
    ]

    def period_key(day):
        if granularity == 'week':
            iso = day.isocalendar()
            return f'{iso[0]}-W{iso[1]:02d}'
        return day.isoformat()

    period_totals = defaultdict(float)
    broker_period = defaultdict(float)
    for (broker, day), amount in turnover.items():
        key = period_key(day)
        period_totals[key] += amount
        if broker in top_brokers:
            broker_period[(broker, key)] += amount

    periods = sorted(period_totals)
    series = []
    for broker in top_brokers:
        series.append({
            'broker': broker,
            'values': [
                round(
                    broker_period.get((broker, key), 0) / period_totals[key] * 100,
                    2,
                ) if period_totals[key] else 0
                for key in periods
            ],
        })

    return {
        'date_range': {'start': start_date.isoformat(), 'end': end_date.isoformat()},
        'granularity': granularity,
        'periods': periods,
        'series': series,
    }


def compute_self_trades(
    start_date,
    end_date,
    stock_type='stock',
    sector=None,
    limit=50,
):
    base = FloorsheetData.objects.filter(
        transaction_date__gte=start_date,
        transaction_date__lte=end_date,
    )
    base = _stock_type_filter(base, stock_type, sector)

    self_rows = base.filter(buyer_broker=F('seller_broker'))
    by_stock = {
        row['stock_id']: row
        for row in self_rows.values('stock_id').annotate(
            self_qty=Sum('quantity'), self_amount=Sum('amount'), self_count=Count('id')
        )
    }
    total_by_stock = {
        row['stock_id']: row
        for row in base.values('stock_id').annotate(
            total_qty=Sum('quantity'), total_count=Count('id')
        )
    }
    brokers_by_stock = defaultdict(set)
    for row in self_rows.values('stock_id', 'buyer_broker'):
        brokers_by_stock[row['stock_id']].add(row['buyer_broker'])

    stock_ids = set(by_stock)
    stocks = _stock_meta(stock_ids)
    rows = []
    for stock_id, row in by_stock.items():
        total = total_by_stock.get(stock_id, {})
        stock = stocks.get(stock_id, {})
        rows.append({
            'symbol': stock.get('symbol'),
            'security_name': stock.get('security_name'),
            'stock_type': stock.get('stock_type'),
            'sector': stock.get('sector') or '',
            'self_qty': row['self_qty'] or 0,
            'self_amount': round(_float(row['self_amount']), 2),
            'self_count': row['self_count'] or 0,
            'total_qty': total.get('total_qty') or 0,
            'total_count': total.get('total_count') or 0,
            'self_qty_pct': round(
                (row['self_qty'] or 0) / (total.get('total_qty') or 1) * 100, 2
            ),
            'brokers': sorted(brokers_by_stock[stock_id]),
        })

    rows.sort(key=lambda item: (item['self_qty_pct'], item['self_count']), reverse=True)
    return {
        'date_range': {'start': start_date.isoformat(), 'end': end_date.isoformat()},
        'count': len(rows[:limit]),
        'stocks': rows[:limit],
        'label': 'possible self-trades — not confirmed wash trades',
    }


def compute_sector_flow(start_date, end_date, stock_type='stock', limit=50):
    """Sector-level net broker flow summary."""
    base = _stock_type_filter(
        FloorsheetData.objects.filter(
            transaction_date__gte=start_date,
            transaction_date__lte=end_date,
        ),
        stock_type,
    )
    base = _self_trade_filter(base, True)

    buy = defaultdict(int)
    sell = defaultdict(int)
    turnover = defaultdict(float)
    for row in base.values('stock__sector', 'buyer_broker').annotate(
        qty=Sum('quantity'), amount=Sum('amount')
    ):
        sector = row['stock__sector'] or 'Unclassified'
        buy[sector] += row['qty'] or 0
        turnover[sector] += _float(row['amount'])
    for row in base.values('stock__sector', 'seller_broker').annotate(
        qty=Sum('quantity'), amount=Sum('amount')
    ):
        sector = row['stock__sector'] or 'Unclassified'
        sell[sector] += row['qty'] or 0
        turnover[sector] += _float(row['amount'])

    rows = []
    for sector in set(buy) | set(sell):
        rows.append({
            'sector': sector,
            'bought_qty': buy[sector],
            'sold_qty': sell[sector],
            'net_qty': buy[sector] - sell[sector],
            'turnover': round(turnover[sector], 2),
        })
    rows.sort(key=lambda item: abs(item['net_qty']), reverse=True)
    return {
        'date_range': {'start': start_date.isoformat(), 'end': end_date.isoformat()},
        'sectors': rows[:limit],
    }
