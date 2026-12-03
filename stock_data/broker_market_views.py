"""
HTTP endpoints for market-wide broker screens (Phase 3).

All endpoints are gated by ``broker_holdings``, use the latest FloorsheetData
date for relative presets, and cache their payloads for 300 seconds.
"""
import logging
from datetime import datetime

from django.core.cache import cache
from django.db.models import Max
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView

from .broker_holdings import resolve_date_range
from .broker_market import (
    compute_broker_compare,
    compute_concentration,
    compute_market_share,
    compute_matrix,
    compute_pairs,
    compute_self_trades,
    compute_sector_flow,
    compute_stock_flow,
    compute_streaks,
    broker_name_map,
)
from .models import Broker, FloorsheetData, Stock

logger = logging.getLogger(__name__)
DATE_FORMAT = '%Y-%m-%d'
CACHE_SECONDS = 300


def _parse_date(value, field='date'):
    if not value:
        return None
    try:
        return datetime.strptime(value, DATE_FORMAT).date()
    except ValueError as exc:
        raise ValueError(f"Invalid {field} '{value}'. Use YYYY-MM-DD.") from exc


def _parse_bool(value, default=True):
    if value is None:
        return default
    return str(value).lower() not in ('false', '0', 'no')


def _parse_int(value, default, minimum=None, maximum=None):
    try:
        parsed = int(value) if value is not None and value != '' else default
    except (TypeError, ValueError) as exc:
        raise ValueError('Numeric query parameter is invalid.') from exc
    if minimum is not None:
        parsed = max(parsed, minimum)
    if maximum is not None:
        parsed = min(parsed, maximum)
    return parsed


class BrokerMarketBaseView(APIView):
    required_features = ('broker_holdings',)

    @classmethod
    def resolve_range(cls, request, default='latest_30'):
        latest = FloorsheetData.objects.aggregate(
            latest=Max('transaction_date')
        )['latest']
        if latest is None:
            return None, None, None, None, latest

        start = _parse_date(request.query_params.get('start_date'), 'start_date')
        end = _parse_date(request.query_params.get('end_date'), 'end_date')
        preset = request.query_params.get('preset') or (
            'custom' if (start or end) else default
        )
        start_date, end_date, preset, label = resolve_date_range(
            stock=None,
            latest_date=latest,
            preset=preset,
            start_date=start,
            end_date=end,
        )
        return start_date, end_date, preset, label, latest

    @classmethod
    def resolve_flow_range(cls, request):
        preset = request.query_params.get('preset') or '1d'
        if preset in ('1d', '5d', '20d'):
            days = int(preset[:-1])
            dates = list(
                FloorsheetData.objects.order_by()
                .values_list('transaction_date', flat=True)
                .distinct()
                .order_by('-transaction_date')[:days]
            )
            if not dates:
                return None, None, preset, None, None
            return min(dates), max(dates), preset, f'Latest {days} trading days', max(dates)
        return cls.resolve_range(request, default='latest_30')

    def no_data(self, **extra):
        return Response({
            'date_range': None,
            'message': 'No floorsheet data is available',
            **extra,
        })

    @staticmethod
    def cache_get(key):
        try:
            return cache.get(key)
        except Exception as exc:  # noqa: BLE001
            logger.warning('Broker market cache read failed: %s', exc)
            return None

    @staticmethod
    def cache_set(key, payload):
        payload['broker_names'] = broker_name_map()
        try:
            cache.set(key, payload, CACHE_SECONDS)
        except Exception as exc:  # noqa: BLE001
            logger.warning('Broker market cache write failed: %s', exc)


class BrokerStreaksView(BrokerMarketBaseView):
    """GET /api/stock-data/broker-analytics/streaks/"""

    def get(self, request):
        try:
            start_date, end_date, _, label, _latest = self.resolve_range(request)
            min_streak = _parse_int(request.query_params.get('min_streak'), 3, 1, 365)
            limit = _parse_int(request.query_params.get('limit'), 50, 1, 200)
            side = request.query_params.get('side', 'buy')
            if side not in ('buy', 'sell'):
                return Response(
                    {'error': 'side must be buy or sell'},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            exclude_self = _parse_bool(
                request.query_params.get('exclude_self_trades'), True
            )
            stock_type = request.query_params.get('stock_type', 'stock')
            sector = request.query_params.get('sector', '').strip()
        except ValueError as exc:
            return Response({'error': str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        if start_date is None:
            return self.no_data(streaks=[])

        cache_key = (
            f'broker-streaks:{start_date}:{end_date}:{min_streak}:{side}:'
            f'{stock_type}:{sector}:{exclude_self}:{limit}'
        )
        cached = self.cache_get(cache_key)
        if cached is not None:
            return Response(cached)

        payload = compute_streaks(
            start_date,
            end_date,
            min_streak=min_streak,
            side=side,
            stock_type=stock_type,
            sector=sector,
            limit=limit,
            exclude_self_trades=exclude_self,
        )
        payload.update({
            'preset': request.query_params.get('preset') or 'latest_30',
            'preset_label': label,
        })
        self.cache_set(cache_key, payload)
        return Response(payload)


class BrokerConcentrationView(BrokerMarketBaseView):
    """GET /api/stock-data/broker-analytics/concentration/"""

    def get(self, request):
        try:
            start_date, end_date, _, label, _latest = self.resolve_range(request)
            min_turnover = _parse_int(
                request.query_params.get('min_turnover'), 0, 0
            )
            limit = _parse_int(request.query_params.get('limit'), 50, 1, 200)
            sort = request.query_params.get('sort', 'top3')
            stock_type = request.query_params.get('stock_type', 'stock')
            sector = request.query_params.get('sector', '').strip()
            exclude_self = _parse_bool(
                request.query_params.get('exclude_self_trades'), True
            )
        except ValueError as exc:
            return Response({'error': str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        if start_date is None:
            return self.no_data(stocks=[])

        cache_key = (
            f'broker-concentration:{start_date}:{end_date}:{min_turnover}:'
            f'{sort}:{limit}:{stock_type}:{sector}:{exclude_self}'
        )
        cached = self.cache_get(cache_key)
        if cached is not None:
            return Response(cached)

        payload = compute_concentration(
            start_date,
            end_date,
            min_turnover=min_turnover,
            sort=sort,
            limit=limit,
            stock_type=stock_type,
            sector=sector,
            exclude_self_trades=exclude_self,
        )
        payload.update({
            'preset': request.query_params.get('preset') or 'latest_30',
            'preset_label': label,
        })
        self.cache_set(cache_key, payload)
        return Response(payload)


class BrokerStockFlowView(BrokerMarketBaseView):
    """GET /api/stock-data/broker-analytics/stock-flow/"""

    def get(self, request):
        try:
            start_date, end_date, preset, label, _latest = self.resolve_flow_range(request)
            limit = _parse_int(request.query_params.get('limit'), 20, 1, 100)
            stock_type = request.query_params.get('stock_type', 'stock')
            sector = request.query_params.get('sector', '').strip()
            exclude_self = _parse_bool(
                request.query_params.get('exclude_self_trades'), True
            )
        except ValueError as exc:
            return Response({'error': str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        if start_date is None:
            return self.no_data(accumulated=[], distributed=[])

        cache_key = (
            f'broker-flow:{start_date}:{end_date}:{limit}:{stock_type}:'
            f'{sector}:{exclude_self}'
        )
        cached = self.cache_get(cache_key)
        if cached is not None:
            return Response(cached)

        payload = compute_stock_flow(
            start_date,
            end_date,
            stock_type=stock_type,
            sector=sector,
            limit=limit,
            exclude_self_trades=exclude_self,
        )
        payload.update({'preset': preset, 'preset_label': label})
        self.cache_set(cache_key, payload)
        return Response(payload)


class BrokerCompareView(BrokerMarketBaseView):
    """GET /api/stock-data/broker-analytics/compare/?brokers=12,34,58"""

    def get(self, request):
        raw = request.query_params.get('brokers', '')
        try:
            broker_ids = [int(part.strip()) for part in raw.split(',') if part.strip()]
        except ValueError:
            return Response(
                {'error': 'brokers must be a comma-separated list of integers'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if not 2 <= len(broker_ids) <= 4:
            return Response(
                {'error': 'Select between 2 and 4 brokers'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            start_date, end_date, _, label, _latest = self.resolve_range(request)
            exclude_self = _parse_bool(
                request.query_params.get('exclude_self_trades'), True
            )
        except ValueError as exc:
            return Response({'error': str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        if start_date is None:
            return self.no_data(brokers=[], common_stocks=[], daily={})

        cache_key = (
            f'broker-compare:{",".join(map(str, broker_ids))}:'
            f'{start_date}:{end_date}:{exclude_self}'
        )
        cached = self.cache_get(cache_key)
        if cached is not None:
            return Response(cached)

        payload = compute_broker_compare(
            broker_ids,
            start_date,
            end_date,
            exclude_self_trades=exclude_self,
        )
        payload.update({
            'preset': request.query_params.get('preset') or 'latest_30',
            'preset_label': label,
            'exclude_self_trades': exclude_self,
        })
        self.cache_set(cache_key, payload)
        return Response(payload)


class BrokerPairsView(BrokerMarketBaseView):
    """GET /api/stock-data/broker-analytics/pairs/?symbol=NABIL"""

    def get(self, request):
        symbol = request.query_params.get('symbol', '').strip()
        if not symbol:
            return Response(
                {'error': 'symbol is required'}, status=status.HTTP_400_BAD_REQUEST
            )
        try:
            stock = Stock.objects.get(symbol__iexact=symbol)
        except Stock.DoesNotExist:
            return Response(
                {'error': f"Stock '{symbol}' not found"},
                status=status.HTTP_404_NOT_FOUND,
            )
        try:
            start_date, end_date, _, label, _latest = self.resolve_range(request)
            limit = _parse_int(request.query_params.get('limit'), 20, 1, 100)
            exclude_self = _parse_bool(
                request.query_params.get('exclude_self_trades'), True
            )
        except ValueError as exc:
            return Response({'error': str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        if start_date is None:
            return self.no_data(pairs=[])

        cache_key = (
            f'broker-pairs:{stock.id}:{start_date}:{end_date}:{limit}:'
            f'{exclude_self}'
        )
        cached = self.cache_get(cache_key)
        if cached is not None:
            return Response(cached)

        payload = compute_pairs(
            stock,
            start_date,
            end_date,
            exclude_self_trades=exclude_self,
            limit=limit,
        )
        payload.update({
            'preset': request.query_params.get('preset') or 'latest_30',
            'preset_label': label,
        })
        self.cache_set(cache_key, payload)
        return Response(payload)


class BrokerMatrixView(BrokerMarketBaseView):
    """GET /api/stock-data/broker-analytics/matrix/?n=10&m=10"""

    def get(self, request):
        try:
            start_date, end_date, _, label, _latest = self.resolve_range(request)
            n = _parse_int(request.query_params.get('n'), 10, 1, 30)
            m = _parse_int(request.query_params.get('m'), 10, 1, 30)
            stock_type = request.query_params.get('stock_type', 'stock')
            sector = request.query_params.get('sector', '').strip()
            exclude_self = _parse_bool(
                request.query_params.get('exclude_self_trades'), True
            )
        except ValueError as exc:
            return Response({'error': str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        if start_date is None:
            return self.no_data(brokers=[], stocks=[], matrix=[])

        cache_key = (
            f'broker-matrix:{start_date}:{end_date}:{n}:{m}:{stock_type}:'
            f'{sector}:{exclude_self}'
        )
        cached = self.cache_get(cache_key)
        if cached is not None:
            return Response(cached)

        payload = compute_matrix(
            start_date,
            end_date,
            n=n,
            m=m,
            stock_type=stock_type,
            sector=sector,
            exclude_self_trades=exclude_self,
        )
        payload.update({
            'preset': request.query_params.get('preset') or 'latest_30',
            'preset_label': label,
        })
        self.cache_set(cache_key, payload)
        return Response(payload)


class BrokerMarketShareView(BrokerMarketBaseView):
    """GET /api/stock-data/broker-analytics/market-share/"""

    def get(self, request):
        try:
            start_date, end_date, _, label, _latest = self.resolve_range(request)
            granularity = request.query_params.get('granularity', 'day')
            if granularity not in ('day', 'week'):
                return Response(
                    {'error': 'granularity must be day or week'},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            top = _parse_int(request.query_params.get('top'), 10, 1, 30)
            exclude_self = _parse_bool(
                request.query_params.get('exclude_self_trades'), True
            )
        except ValueError as exc:
            return Response({'error': str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        if start_date is None:
            return self.no_data(periods=[], series=[])

        cache_key = (
            f'broker-share:{start_date}:{end_date}:{granularity}:{top}:'
            f'{exclude_self}'
        )
        cached = self.cache_get(cache_key)
        if cached is not None:
            return Response(cached)

        payload = compute_market_share(
            start_date,
            end_date,
            granularity=granularity,
            top=top,
            exclude_self_trades=exclude_self,
        )
        payload.update({
            'preset': request.query_params.get('preset') or 'latest_30',
            'preset_label': label,
            'exclude_self_trades': exclude_self,
        })
        self.cache_set(cache_key, payload)
        return Response(payload)


class SelfTradesView(BrokerMarketBaseView):
    """GET /api/stock-data/floorsheet/self-trades/"""

    def get(self, request):
        try:
            start_date, end_date, _, label, _latest = self.resolve_range(request)
            limit = _parse_int(request.query_params.get('limit'), 50, 1, 200)
            stock_type = request.query_params.get('stock_type', 'stock')
            sector = request.query_params.get('sector', '').strip()
        except ValueError as exc:
            return Response({'error': str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        if start_date is None:
            return self.no_data(stocks=[])

        cache_key = (
            f'self-trades:{start_date}:{end_date}:{limit}:{stock_type}:{sector}'
        )
        cached = self.cache_get(cache_key)
        if cached is not None:
            return Response(cached)

        payload = compute_self_trades(
            start_date, end_date, stock_type=stock_type, sector=sector, limit=limit
        )
        payload.update({
            'preset': request.query_params.get('preset') or 'latest_30',
            'preset_label': label,
        })
        self.cache_set(cache_key, payload)
        return Response(payload)


class BrokerSectorFlowView(BrokerMarketBaseView):
    """GET /api/stock-data/broker-analytics/sector-flow/"""

    def get(self, request):
        try:
            # Sector flow is shown alongside stock flow, which supports the
            # 1d / 5d / 20d trading-day presets.
            start_date, end_date, _, label, _latest = self.resolve_flow_range(request)
            limit = _parse_int(request.query_params.get('limit'), 50, 1, 200)
            stock_type = request.query_params.get('stock_type', 'stock')
        except ValueError as exc:
            return Response({'error': str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        if start_date is None:
            return self.no_data(sectors=[])

        cache_key = f'sector-flow:{start_date}:{end_date}:{limit}:{stock_type}'
        cached = self.cache_get(cache_key)
        if cached is not None:
            return Response(cached)

        payload = compute_sector_flow(
            start_date, end_date, stock_type=stock_type, limit=limit
        )
        payload.update({
            'preset': request.query_params.get('preset') or 'latest_30',
            'preset_label': label,
        })
        self.cache_set(cache_key, payload)
        return Response(payload)


class BrokerListView(APIView):
    """GET /api/stock-data/broker-analytics/brokers/"""

    required_features = ('broker_holdings',)

    def get(self, request):
        cache_key = 'broker-directory-v1'
        cached = BrokerMarketBaseView.cache_get(cache_key)
        if cached is not None:
            return Response(cached)
        brokers = list(Broker.objects.values('number', 'name', 'city'))
        payload = {'count': len(brokers), 'brokers': brokers}
        BrokerMarketBaseView.cache_set(cache_key, payload)
        return Response(payload)
