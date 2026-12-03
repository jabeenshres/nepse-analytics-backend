"""
HTTP endpoints for market-wide broker analytics.
"""
import logging
from datetime import datetime

from django.core.cache import cache
from django.db.models import Max
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView

from .broker_analytics import (
    METRICS,
    SORT_OPTIONS,
    compute_broker_detail,
    compute_leaderboard,
)
from .broker_holdings import resolve_date_range
from .broker_market import broker_name_map
from .models import FloorsheetData

logger = logging.getLogger(__name__)

DATE_FORMAT = '%Y-%m-%d'
CACHE_SECONDS = 300


class BrokerAnalyticsBaseView(APIView):
    """Shared feature gate and data-relative range resolution."""

    required_features = ('broker_holdings',)

    @staticmethod
    def _parse_date(value):
        if not value:
            return None
        try:
            return datetime.strptime(value, DATE_FORMAT).date()
        except ValueError:
            raise ValueError(f"Invalid date '{value}'. Use YYYY-MM-DD.")

    @classmethod
    def _resolve_range(cls, request):
        latest = FloorsheetData.objects.aggregate(
            latest=Max('transaction_date')
        )['latest']
        if latest is None:
            return None, None, None, None, latest

        explicit_start = cls._parse_date(request.query_params.get('start_date'))
        explicit_end = cls._parse_date(request.query_params.get('end_date'))
        preset = request.query_params.get('preset') or (
            'custom' if (explicit_start or explicit_end) else 'today'
        )

        start_date, end_date, preset, preset_label = resolve_date_range(
            stock=None,
            latest_date=latest,
            preset=preset,
            start_date=explicit_start,
            end_date=explicit_end,
        )
        return start_date, end_date, preset, preset_label, latest


class BrokerAnalyticsLeaderboardView(BrokerAnalyticsBaseView):
    """
    GET /api/stock-data/broker-analytics/leaderboard/
        ?preset=today&sort=turnover&limit=100
    """

    def get(self, request):
        try:
            start_date, end_date, preset, preset_label, _latest = (
                self._resolve_range(request)
            )
        except ValueError as exc:
            return Response(
                {'error': str(exc)}, status=status.HTTP_400_BAD_REQUEST
            )

        if start_date is None:
            return Response({
                'preset': None,
                'preset_label': None,
                'date_range': None,
                'count': 0,
                'brokers': [],
                'message': 'No floorsheet data is available',
            })

        sort_by = request.query_params.get('sort', 'turnover')
        if sort_by not in SORT_OPTIONS:
            sort_by = 'turnover'

        try:
            limit = int(request.query_params.get('limit', 100))
        except (TypeError, ValueError):
            limit = 100
        limit = max(1, min(limit, 100))

        exclude_self_trades = request.query_params.get(
            'exclude_self_trades', 'true'
        ).lower() not in ('false', '0', 'no')

        cache_key = (
            f'broker-leaderboard:{start_date}:{end_date}:{sort_by}:{limit}:'
            f'{exclude_self_trades}'
        )
        try:
            cached = cache.get(cache_key)
        except Exception as exc:  # noqa: BLE001 - cache is best effort
            logger.warning('Broker leaderboard cache read failed: %s', exc)
            cached = None

        if cached is not None:
            return Response(cached)

        brokers = compute_leaderboard(
            start_date=start_date,
            end_date=end_date,
            sort_by=sort_by,
            limit=limit,
            exclude_self_trades=exclude_self_trades,
        )

        payload = {
            'preset': preset,
            'preset_label': preset_label,
            'date_range': {
                'start': start_date.isoformat(),
                'end': end_date.isoformat(),
            },
            'count': len(brokers),
            'sort': sort_by,
            'exclude_self_trades': exclude_self_trades,
            'broker_names': broker_name_map(),
            'brokers': brokers,
        }

        try:
            cache.set(cache_key, payload, CACHE_SECONDS)
        except Exception as exc:  # noqa: BLE001
            logger.warning('Broker leaderboard cache write failed: %s', exc)

        return Response(payload)


class BrokerAnalyticsDetailView(BrokerAnalyticsBaseView):
    """
    GET /api/stock-data/broker-analytics/detail/
        ?broker=57&preset=today&metric=quantity&limit=10
    """

    def get(self, request):
        broker = request.query_params.get('broker')
        if not broker:
            return Response(
                {'error': 'broker query parameter is required'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        try:
            broker_num = int(broker)
        except ValueError:
            return Response(
                {'error': 'broker must be a number'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if broker_num < 1:
            return Response(
                {'error': 'broker must be a positive number'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            start_date, end_date, preset, preset_label, _latest = (
                self._resolve_range(request)
            )
        except ValueError as exc:
            return Response(
                {'error': str(exc)}, status=status.HTTP_400_BAD_REQUEST
            )

        if start_date is None:
            return Response({
                'broker': broker_num,
                'preset': None,
                'preset_label': None,
                'date_range': None,
                'summary': None,
                'top_buys': [],
                'top_sells': [],
                'top_net': [],
                'daily': [],
                'message': 'No floorsheet data is available',
            })

        metric = request.query_params.get('metric', 'quantity')
        if metric not in METRICS:
            metric = 'quantity'

        try:
            limit = int(request.query_params.get('limit', 10))
        except (TypeError, ValueError):
            limit = 10
        limit = max(1, min(limit, 50))

        exclude_self_trades = request.query_params.get(
            'exclude_self_trades', 'true'
        ).lower() not in ('false', '0', 'no')

        cache_key = (
            f'broker-detail:{broker_num}:{start_date}:{end_date}:{metric}:'
            f'{limit}:{exclude_self_trades}'
        )
        try:
            cached = cache.get(cache_key)
        except Exception as exc:  # noqa: BLE001
            logger.warning('Broker detail cache read failed: %s', exc)
            cached = None

        if cached is not None:
            return Response(cached)

        result = compute_broker_detail(
            broker=broker_num,
            start_date=start_date,
            end_date=end_date,
            limit=limit,
            metric=metric,
            exclude_self_trades=exclude_self_trades,
        )

        payload = {
            'broker': broker_num,
            'preset': preset,
            'preset_label': preset_label,
            'date_range': {
                'start': start_date.isoformat(),
                'end': end_date.isoformat(),
            },
            'metric': metric,
            'exclude_self_trades': exclude_self_trades,
            'broker_names': broker_name_map(),
            **result,
        }

        try:
            cache.set(cache_key, payload, CACHE_SECONDS)
        except Exception as exc:  # noqa: BLE001
            logger.warning('Broker detail cache write failed: %s', exc)

        return Response(payload)
