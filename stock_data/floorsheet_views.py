"""
API views for floorsheet data management.

Provides endpoints to:
- Upload and parse floorsheet HTML from merolagani.com
- Retrieve stored floorsheet data
- Analyze floorsheet patterns (broker activity, self-trades, etc.)
"""
import logging
import math
from datetime import datetime, timedelta
from decimal import Decimal

from django.core.cache import cache
from django.db.models import Sum, Count, Avg, Max, F, Q

from rest_framework import status
from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework.permissions import AllowAny

from .models import Stock, FloorsheetData, StockData
from .floorsheet_scraper import (
    MerolaganiFloorsheetScraper,
    parse_floorsheet_html,
    save_floorsheet_to_db
)
from .nepalstock_floorsheet_scraper import NepalstockFloorsheetScraper
from .broker_holdings import (
    compute_broker_holdings,
    compute_price_context,
    resolve_date_range,
)
from .broker_market import broker_name_map

logger = logging.getLogger(__name__)


class FloorsheetUploadView(APIView):
    """
    Upload and parse floorsheet HTML content.
    
    POST /api/stock_data/floorsheet/upload/
    
    Body:
        {
            "symbol": "MBJC",
            "html_content": "<html>...</html>"
        }
    
    Returns parsed transactions and saves to database.
    """
    
    def post(self, request):
        symbol = request.data.get('symbol')
        html_content = request.data.get('html_content')
        save_to_db = request.data.get('save_to_db', True)
        
        if not symbol:
            return Response(
                {'error': 'symbol is required'},
                status=status.HTTP_400_BAD_REQUEST
            )
        
        if not html_content:
            return Response(
                {'error': 'html_content is required'},
                status=status.HTTP_400_BAD_REQUEST
            )
        
        # Verify stock exists
        try:
            stock = Stock.objects.get(symbol=symbol.upper())
        except Stock.DoesNotExist:
            return Response(
                {'error': f"Stock with symbol '{symbol}' not found"},
                status=status.HTTP_404_NOT_FOUND
            )
        
        # Parse HTML using classmethod (no need to instantiate)
        transactions, metadata = MerolaganiFloorsheetScraper.scrape_from_html(
            html_content, symbol.upper()
        )
        
        # Save to database if requested (use bulk insert for better performance)
        save_stats = None
        if save_to_db and transactions:
            save_stats = save_floorsheet_to_db(
                transactions, 
                symbol.upper(), 
                skip_existing=True,
                bulk_insert=True  # Use bulk insert for better performance
            )
        
        # Prepare response
        response_data = {
            'symbol': symbol.upper(),
            'parse_metadata': metadata,
            'transactions_count': len(transactions),
        }
        
        if save_stats:
            response_data['save_stats'] = save_stats
        
        # Include sample transactions (first 10)
        if transactions:
            response_data['sample_transactions'] = [
                {
                    'transaction_date': t.transaction_date.strftime('%Y-%m-%d'),
                    'transaction_no': t.transaction_no,
                    'buyer_broker': t.buyer_broker,
                    'seller_broker': t.seller_broker,
                    'quantity': t.quantity,
                    'rate': float(t.rate),
                    'amount': float(t.amount),
                }
                for t in transactions[:10]
            ]
        
        return Response(response_data)


class FloorsheetScrapeView(APIView):
    """
    Scrape floorsheet data directly from merolagani.com using Selenium.
    
    POST /api/stock_data/floorsheet/scrape/
    
    Body (single symbol):
        {
            "symbol": "MBJC",
            "date_from": "01/22/2026",  // Optional: MM/DD/YYYY format
            "date_to": "02/01/2026",    // Optional: MM/DD/YYYY format
            "save_to_db": true,
            "scrape_all_pages": true
        }
    
    Body (multiple symbols):
        {
            "symbols": ["MBJC", "NABIL", "NICA"],
            "date_from": "01/22/2026",
            "date_to": "02/01/2026",
            "save_to_db": true,
            "scrape_all_pages": true
        }
    
    Body (ALL symbols - no symbol/symbols provided):
        {
            "date_from": "01/22/2026",
            "date_to": "02/01/2026",
            "save_to_db": true
        }
    
    Symbol Handling:
        - If 'symbol' provided: scrapes single symbol
        - If 'symbols' provided (list or comma-separated string): scrapes multiple symbols
        - If neither provided: scrapes ALL symbols from Stock table
    
    Date Handling:
        - If no dates provided: fetches data for the last 10 days
        - Dates must be in MM/DD/YYYY format (e.g., "02/01/2026", "12/31/2025")
        - Dates already in database are automatically skipped
    
    This uses Selenium WebDriver to:
    1. Loop through each symbol
    2. Loop through each date in the range
    3. Skip dates that already have data in database
    4. Scrape ALL pages of data (handles pagination)
    5. Save only new transactions to database
    """
    
    # Date format expected by merolagani.com
    DATE_FORMAT = "%m/%d/%Y"
    
    def post(self, request):
        # Accept either 'symbol' (string) or 'symbols' (list)
        # If neither provided, scrape ALL symbols from Stock table
        symbol = request.data.get('symbol')
        symbols = request.data.get('symbols', [])
        date_from = request.data.get('date_from')
        date_to = request.data.get('date_to')
        save_to_db = request.data.get('save_to_db', True)
        scrape_all_pages = request.data.get('scrape_all_pages', True)
        
        # Build symbols list
        if symbol and not symbols:
            symbols = [symbol]
        elif isinstance(symbols, str):
            # Handle comma-separated string
            symbols = [s.strip() for s in symbols.split(',') if s.strip()]
        
        # If no symbols provided, fetch ALL symbols from Stock table
        # Filter to only regular stocks (stock_type == 'stock'), not mutual funds or others
        if not symbols:
            all_stocks = Stock.objects.filter(stock_type='stock').values_list('symbol', flat=True)
            symbols = list(all_stocks)
            
            if not symbols:
                return Response(
                    {'error': 'No stocks found in database (filtered by stock_type=stock)'},
                    status=status.HTTP_404_NOT_FOUND
                )
            
            print(f"No symbols provided - scraping ALL {len(symbols)} stocks (stock_type=stock) from database")
        
        # Verify all stocks exist
        invalid_symbols = []
        valid_symbols = []
        for sym in symbols:
            try:
                Stock.objects.get(symbol=sym.upper())
                valid_symbols.append(sym.upper())
            except Stock.DoesNotExist:
                invalid_symbols.append(sym)
        
        if invalid_symbols and not valid_symbols:
            return Response(
                {'error': f"No valid stocks found. Invalid symbols: {', '.join(invalid_symbols)}"},
                status=status.HTTP_404_NOT_FOUND
            )
        
        if invalid_symbols:
            print(f"Warning: Skipping invalid symbols: {', '.join(invalid_symbols)}")
        
        # If no dates provided, default to last 10 days
        if not date_from and not date_to:
            today = datetime.now()
            date_to = today.strftime(self.DATE_FORMAT)
            date_from = (today - timedelta(days=10)).strftime(self.DATE_FORMAT)
        
        # Validate date format if provided
        if date_from:
            try:
                datetime.strptime(date_from, self.DATE_FORMAT)
            except ValueError:
                return Response(
                    {'error': f"Invalid date_from format. Use MM/DD/YYYY (e.g., '02/01/2026')"},
                    status=status.HTTP_400_BAD_REQUEST
                )
        
        if date_to:
            try:
                datetime.strptime(date_to, self.DATE_FORMAT)
            except ValueError:
                return Response(
                    {'error': f"Invalid date_to format. Use MM/DD/YYYY (e.g., '02/01/2026')"},
                    status=status.HTTP_400_BAD_REQUEST
                )
        
        # Initialize scraper
        scraper = MerolaganiFloorsheetScraper(headless=True)
        
        try:
            # Handle multiple symbols
            if len(valid_symbols) > 1:
                results = scraper.scrape_multiple_symbols(
                    symbols=valid_symbols,
                    date_from=date_from,
                    date_to=date_to,
                    scrape_all_pages=scrape_all_pages,
                    skip_existing_dates=True,
                    save_to_db=save_to_db
                )
                
                response_data = {
                    'date_range': {'from': date_from, 'to': date_to},
                    'results': results
                }
                
                if invalid_symbols:
                    response_data['skipped_invalid_symbols'] = invalid_symbols
                
                return Response(response_data)
            
            # Single symbol - original behavior
            symbol = valid_symbols[0]
            transactions, metadata = scraper.scrape_from_url(
                symbol=symbol,
                date_from=date_from,
                date_to=date_to,
                scrape_all_pages=scrape_all_pages,
                skip_existing_dates=True
            )
            
            # Save to database if requested
            save_stats = None
            if save_to_db and transactions:
                save_stats = save_floorsheet_to_db(transactions, symbol.upper())
            
            # Prepare response
            response_data = {
                'symbol': symbol.upper(),
                'date_range': {
                    'from': date_from,
                    'to': date_to
                },
                'scrape_metadata': metadata,
                'transactions_count': len(transactions),
            }
            
            if save_stats:
                response_data['save_stats'] = save_stats
            
            # Include sample transactions (first 10)
            if transactions:
                response_data['sample_transactions'] = [
                    {
                        'transaction_date': t.transaction_date.strftime('%Y-%m-%d'),
                        'transaction_no': t.transaction_no,
                        'buyer_broker': t.buyer_broker,
                        'seller_broker': t.seller_broker,
                        'quantity': t.quantity,
                        'rate': float(t.rate),
                        'amount': float(t.amount),
                    }
                    for t in transactions[:10]
                ]
            
            return Response(response_data)
            
        except Exception as e:
            return Response(
                {'error': f'Scraping failed: {str(e)}'},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )
        finally:
            # Always close the WebDriver
            scraper.close()


class NepalstockFloorsheetScrapeView(APIView):
    """
    Scrape ALL floorsheet data directly from nepalstock.com using Selenium.
    
    POST /api/stock_data/floorsheet/nepalstock-scrape/
    
    Body:
        {
            "save_to_db": true,  // Optional: Save to database (default: true)
            "headless": true     // Optional: Run in headless mode (default: true)
        }
    
    This scraper:
    1. Loads the nepalstock.com floorsheet page (no filters)
    2. Sets "Items Per Page" to 500
    3. Clicks the "Filter" button
    4. Extracts ALL data from the table (all symbols)
    5. Maps "Contract Number" to transaction_no
    6. Extracts symbol from each row
    7. Saves to database grouped by symbol using FloorsheetData model
    
    Note: The scraper uses the same FloorsheetData model as merolagani.com scraper.
    No symbol or date filters are applied - it scrapes ALL available data.
    """
    
    def post(self, request):
        save_to_db = request.data.get('save_to_db', True)
        headless = request.data.get('headless', False)  # Default to False for easier debugging
        
        scraper = None
        try:
            scraper = NepalstockFloorsheetScraper(headless=headless)
            
            # Scrape all data (no symbol/date filters)
            transactions, metadata = scraper.scrape_from_url(
                save_to_db=save_to_db
            )
            
            # Build response
            response_data = {
                'success': True,
                'transactions_count': len(transactions),
                'symbols_found': metadata.get('symbols_found', []),
                'metadata': metadata,
            }
            
            if save_to_db:
                response_data['save_info'] = {
                    'saved_to_db': True,
                    'symbols_saved': len(metadata.get('symbols_found', []))
                }
            
            # Include sample transactions (first 5)
            if transactions:
                response_data['sample_transactions'] = [
                    {
                        'symbol': item.get('symbol', 'UNKNOWN'),
                        'transaction_date': item['transaction'].transaction_date.strftime('%Y-%m-%d'),
                        'transaction_no': item['transaction'].transaction_no,
                        'buyer_broker': item['transaction'].buyer_broker,
                        'seller_broker': item['transaction'].seller_broker,
                        'quantity': item['transaction'].quantity,
                        'rate': float(item['transaction'].rate),
                        'amount': float(item['transaction'].amount),
                    }
                    for item in transactions[:5]
                ]
            
            return Response(response_data, status=status.HTTP_200_OK)
            
        except Exception as e:
            return Response(
                {'error': f'Scraping failed: {str(e)}'},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )
        finally:
            # Always close the WebDriver
            if scraper:
                scraper.close()


class FloorsheetDataView(APIView):
    """
    Paginated floorsheet transactions for one stock.

    GET /api/stock-data/floorsheet/data/?symbol=CITY&preset=today&page=1&page_size=100

    Query Parameters:
        - symbol: Stock symbol (required)
        - preset: today (default) | yesterday | this_week | last_week |
          this_month | last_month | latest_30 | custom. Presets are
          data-relative to the stock's newest floorsheet date.
        - start_date / end_date: explicit range (implies preset=custom)
        - page: 1-based page number
        - page_size: 1-500 (default 100)
        - buyer / seller: optional broker filters

    The summary always describes the whole filtered range, not just the page.
    """

    DATE_FORMAT = '%Y-%m-%d'
    DEFAULT_PAGE_SIZE = 100
    MAX_PAGE_SIZE = 500

    def _parse_date(self, value):
        if not value:
            return None
        try:
            return datetime.strptime(value, self.DATE_FORMAT).date()
        except ValueError:
            raise ValueError(f"Invalid date '{value}'. Use YYYY-MM-DD.")

    @staticmethod
    def _int_param(value, default):
        try:
            return int(value)
        except (TypeError, ValueError):
            return default

    def get(self, request):
        cache_key = f"floorsheet-data:{request.get_full_path()}"
        try:
            cached = cache.get(cache_key)
        except Exception:  # noqa: BLE001 - cache is best effort
            cached = None
        if cached is not None:
            return Response(cached)

        symbol = request.query_params.get('symbol')

        if not symbol:
            return Response(
                {'error': 'symbol query parameter is required'},
                status=status.HTTP_400_BAD_REQUEST
            )

        try:
            stock = Stock.objects.get(symbol=symbol.upper())
        except Stock.DoesNotExist:
            return Response(
                {'error': f"Stock with symbol '{symbol}' not found"},
                status=status.HTTP_404_NOT_FOUND
            )

        latest = (
            FloorsheetData.objects.filter(stock=stock)
            .aggregate(latest=Max('transaction_date'))['latest']
        )
        if latest is None:
            return Response({
                'symbol': stock.symbol,
                'security_name': stock.security_name,
                'stock_type': stock.stock_type,
                'message': 'No floorsheet data found for this stock',
                'date_range': None,
                'count': 0,
                'page': 1,
                'page_size': self.DEFAULT_PAGE_SIZE,
                'total_pages': 0,
                'has_next': False,
                'has_previous': False,
                'summary': None,
                'transactions': [],
            })

        try:
            explicit_start = self._parse_date(request.query_params.get('start_date'))
            explicit_end = self._parse_date(request.query_params.get('end_date'))
        except ValueError as exc:
            return Response(
                {'error': str(exc)},
                status=status.HTTP_400_BAD_REQUEST,
            )

        preset = request.query_params.get('preset') or (
            'custom' if (explicit_start or explicit_end) else 'today'
        )

        try:
            start_date, end_date, preset, preset_label = resolve_date_range(
                stock=stock,
                latest_date=latest,
                preset=preset,
                start_date=explicit_start,
                end_date=explicit_end,
            )
        except ValueError as exc:
            return Response(
                {'error': str(exc)},
                status=status.HTTP_400_BAD_REQUEST,
            )

        queryset = FloorsheetData.objects.filter(
            stock=stock,
            transaction_date__gte=start_date,
            transaction_date__lte=end_date,
        )

        buyer = request.query_params.get('buyer')
        seller = request.query_params.get('seller')
        if buyer:
            try:
                buyer_num = int(buyer)
            except (TypeError, ValueError):
                return Response(
                    {'error': 'buyer must be an integer'},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            queryset = queryset.filter(buyer_broker=buyer_num)
        if seller:
            try:
                seller_num = int(seller)
            except (TypeError, ValueError):
                return Response(
                    {'error': 'seller must be an integer'},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            queryset = queryset.filter(seller_broker=seller_num)

        page_size = self._int_param(
            request.query_params.get('page_size'), self.DEFAULT_PAGE_SIZE
        )
        page_size = max(1, min(page_size, self.MAX_PAGE_SIZE))

        page = max(1, self._int_param(request.query_params.get('page'), 1))

        summary = queryset.aggregate(
            transaction_count=Count('id'),
            total_quantity=Sum('quantity'),
            total_amount=Sum('amount'),
            avg_rate=Avg('rate'),
            unique_buyers=Count('buyer_broker', distinct=True),
            unique_sellers=Count('seller_broker', distinct=True),
        )
        count = summary.get('transaction_count') or 0

        total_pages = math.ceil(count / page_size) if count else 0
        if total_pages and page > total_pages:
            page = total_pages

        offset = (page - 1) * page_size
        rows = list(
            queryset
            .order_by('-transaction_date', '-transaction_no')
            .values(
                'transaction_date',
                'transaction_no',
                'buyer_broker',
                'seller_broker',
                'quantity',
                'rate',
                'amount',
            )[offset:offset + page_size]
        )

        for row in rows:
            row['transaction_date'] = row['transaction_date'].isoformat()
            row['rate'] = float(row['rate'])
            row['amount'] = float(row['amount'])

        for key in ('total_amount', 'avg_rate'):
            if summary.get(key) is not None:
                summary[key] = float(summary[key])
        summary['total_quantity'] = summary['total_quantity'] or 0
        summary['unique_buyers'] = summary['unique_buyers'] or 0
        summary['unique_sellers'] = summary['unique_sellers'] or 0

        payload = {
            'symbol': stock.symbol,
            'security_name': stock.security_name,
            'stock_type': stock.stock_type,
            'preset': preset,
            'preset_label': preset_label,
            'date_range': {
                'start': start_date.isoformat(),
                'end': end_date.isoformat(),
            },
            'count': count,
            'page': page,
            'page_size': page_size,
            'total_pages': total_pages,
            'has_next': page < total_pages,
            'has_previous': page > 1,
            'summary': summary,
            'transactions': rows,
        }
        try:
            cache.set(cache_key, payload, 20)
        except Exception:  # noqa: BLE001 - cache is best effort
            pass
        return Response(payload)


class FloorsheetAnalysisView(APIView):
    """
    Analyze floorsheet patterns for a stock.
    
    GET /api/stock_data/floorsheet/analysis/?symbol=MBJC&days=30
    
    Provides:
        - Broker activity analysis (most active buyers/sellers)
        - Self-trade detection (same broker on both sides)
        - Large block trades
        - Daily volume patterns
    """
    
    def get(self, request):
        symbol = request.query_params.get('symbol')
        if not symbol:
            return Response(
                {'error': 'symbol query parameter is required'},
                status=status.HTTP_400_BAD_REQUEST
            )

        try:
            days = int(request.query_params.get('days', 30))
        except (TypeError, ValueError):
            return Response(
                {'error': 'days must be an integer'},
                status=status.HTTP_400_BAD_REQUEST
            )
        days = max(1, min(days, 3650))

        try:
            stock = Stock.objects.get(symbol=symbol.upper())
        except Stock.DoesNotExist:
            return Response(
                {'error': f"Stock with symbol '{symbol}' not found"},
                status=status.HTTP_404_NOT_FOUND
            )

        # Anchor the window to the stock's newest floorsheet date, never to the
        # calendar day: the scrape can lag by a day (or much longer historically).
        latest_date = (
            FloorsheetData.objects.filter(stock=stock)
            .aggregate(latest=Max('transaction_date'))['latest']
        )
        if latest_date is None:
            return Response({
                'symbol': stock.symbol,
                'message': 'No floorsheet data found for this stock',
                'date_range': None,
            })

        raw_start = request.query_params.get('start_date')
        raw_end = request.query_params.get('end_date')
        explicit_start = None
        explicit_end = None
        for raw, field in ((raw_start, 'start_date'), (raw_end, 'end_date')):
            if not raw:
                continue
            try:
                parsed = datetime.strptime(raw, '%Y-%m-%d').date()
            except ValueError:
                return Response(
                    {'error': f'Invalid {field} format. Use YYYY-MM-DD'},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            if field == 'start_date':
                explicit_start = parsed
            else:
                explicit_end = parsed

        preset = request.query_params.get('preset') or (
            'custom' if (explicit_start or explicit_end) else 'latest_30'
        )

        try:
            start_date, end_date, preset, preset_label = resolve_date_range(
                stock=stock,
                latest_date=latest_date,
                preset=preset,
                start_date=explicit_start,
                end_date=explicit_end,
                default_days=days,
            )
        except ValueError as exc:
            return Response(
                {'error': str(exc)},
                status=status.HTTP_400_BAD_REQUEST,
            )

        queryset = FloorsheetData.objects.filter(
            stock=stock,
            transaction_date__gte=start_date,
            transaction_date__lte=end_date
        )

        buyer = request.query_params.get('buyer')
        seller = request.query_params.get('seller')
        if buyer:
            try:
                buyer_num = int(buyer)
            except (TypeError, ValueError):
                return Response(
                    {'error': 'buyer must be an integer'},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            queryset = queryset.filter(buyer_broker=buyer_num)
        if seller:
            try:
                seller_num = int(seller)
            except (TypeError, ValueError):
                return Response(
                    {'error': 'seller must be an integer'},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            queryset = queryset.filter(seller_broker=seller_num)
        
        if not queryset.exists():
            return Response({
                'symbol': symbol.upper(),
                'message': 'No floorsheet data found for the specified period',
                'date_range': {
                    'start': start_date.isoformat(),
                    'end': end_date.isoformat()
                }
            })
        
        # Analyze broker activity
        top_buyers = list(queryset.values('buyer_broker').annotate(
            total_quantity=Sum('quantity'),
            total_amount=Sum('amount'),
            transaction_count=Count('id')
        ).order_by('-total_quantity')[:10])
        
        top_sellers = list(queryset.values('seller_broker').annotate(
            total_quantity=Sum('quantity'),
            total_amount=Sum('amount'),
            transaction_count=Count('id')
        ).order_by('-total_quantity')[:10])
        
        # Self-trades (same broker on both sides)
        self_trades = queryset.filter(
            buyer_broker=F('seller_broker')
        ).aggregate(
            count=Count('id'),
            total_quantity=Sum('quantity'),
            total_amount=Sum('amount')
        )
        
        total_stats = queryset.aggregate(
            total_trades=Count('id'),
            total_quantity=Sum('quantity'),
            total_amount=Sum('amount')
        )
        
        self_trade_percentage = 0
        if total_stats['total_quantity']:
            self_trade_percentage = (
                (self_trades['total_quantity'] or 0) / total_stats['total_quantity']
            ) * 100
        
        # Large block trades (top 1% by quantity)
        avg_qty = queryset.aggregate(avg=Avg('quantity'))['avg'] or 0
        large_trade_threshold = avg_qty * 5  # 5x average
        
        large_trades = list(queryset.filter(
            quantity__gte=large_trade_threshold
        ).order_by('-quantity').values(
            'transaction_date',
            'transaction_no',
            'buyer_broker',
            'seller_broker',
            'quantity',
            'rate',
            'amount'
        )[:20])
        
        # Daily volume pattern. ``transaction_date`` is already a DateField, so
        # group on it directly. TruncDate() on a DateField with USE_TZ=True crashes
        # Django's SQLite date UDF ("user-defined function raised exception").
        daily_volume = list(queryset.values('transaction_date').annotate(
            total_quantity=Sum('quantity'),
            total_amount=Sum('amount'),
            trade_count=Count('id'),
            avg_rate=Avg('rate')
        ).order_by('transaction_date'))
        for row in daily_volume:
            row['date'] = row.pop('transaction_date')
        
        # Broker concentration (Herfindahl-Hirschman Index approximation)
        buyer_shares = queryset.values('buyer_broker').annotate(
            share=Sum('quantity')
        )
        total_qty = sum(b['share'] for b in buyer_shares) or 1
        buyer_hhi = sum((b['share'] / total_qty * 100) ** 2 for b in buyer_shares)
        
        return Response({
            'symbol': symbol.upper(),
            'preset': preset,
            'preset_label': preset_label,
            'date_range': {
                'start': start_date.isoformat(),
                'end': end_date.isoformat()
            },
            'overview': {
                'total_trades': total_stats['total_trades'],
                'total_quantity': total_stats['total_quantity'],
                'total_amount': float(total_stats['total_amount'] or 0),
                'unique_buyers': queryset.values('buyer_broker').distinct().count(),
                'unique_sellers': queryset.values('seller_broker').distinct().count(),
            },
            'top_buyers': top_buyers,
            'top_sellers': top_sellers,
            'self_trades': {
                'count': self_trades['count'],
                'total_quantity': self_trades['total_quantity'],
                'total_amount': float(self_trades['total_amount'] or 0),
                'percentage_of_volume': round(self_trade_percentage, 2)
            },
            'large_block_trades': {
                'threshold_quantity': round(large_trade_threshold, 0),
                'trades': large_trades
            },
            'daily_volume': daily_volume,
            'concentration': {
                'buyer_hhi': round(buyer_hhi, 2),
                'interpretation': (
                    'Highly concentrated' if buyer_hhi > 2500 
                    else 'Moderately concentrated' if buyer_hhi > 1500 
                    else 'Competitive/Distributed'
                )
            }
        })


class BrokerActivityView(APIView):
    """
    Track specific broker's activity across stocks.
    
    GET /api/stock_data/floorsheet/broker/?broker=57&days=30
    
    Query Parameters:
        - broker: Broker number (required)
        - days: Number of days (default: 30)
        - symbol: Optional - filter to specific stock
        - role: 'buyer', 'seller', or 'both' (default: 'both')
    """
    
    def get(self, request):
        broker = request.query_params.get('broker')
        
        if not broker:
            return Response(
                {'error': 'broker query parameter is required'},
                status=status.HTTP_400_BAD_REQUEST
            )
        
        try:
            broker_num = int(broker)
        except (TypeError, ValueError):
            return Response(
                {'error': 'broker must be a number'},
                status=status.HTTP_400_BAD_REQUEST
            )

        try:
            days = int(request.query_params.get('days', 30))
        except (TypeError, ValueError):
            return Response(
                {'error': 'days must be an integer'},
                status=status.HTTP_400_BAD_REQUEST
            )
        days = max(1, min(days, 3650))

        role = request.query_params.get('role', 'both')
        if role not in ('buyer', 'seller', 'both'):
            return Response(
                {'error': "role must be one of: buyer, seller, both"},
                status=status.HTTP_400_BAD_REQUEST
            )

        symbol = request.query_params.get('symbol')
        stock = None
        if symbol:
            try:
                stock = Stock.objects.get(symbol=symbol.upper())
            except Stock.DoesNotExist:
                return Response(
                    {'error': f"Stock with symbol '{symbol}' not found"},
                    status=status.HTTP_404_NOT_FOUND
                )

        # Anchor to the newest transaction date in the same scope (stock or
        # market) instead of the calendar day.
        latest_scope = (
            FloorsheetData.objects.filter(stock=stock)
            if stock is not None
            else FloorsheetData.objects.all()
        )
        latest_date = latest_scope.aggregate(latest=Max('transaction_date'))['latest']
        if latest_date is None:
            return Response({
                'broker': broker_num,
                'message': 'No floorsheet data found for the specified period',
                'date_range': None,
                'positions': [],
            })

        try:
            start_date, end_date, _, _ = resolve_date_range(
                stock=stock,
                latest_date=latest_date,
                preset='latest_30',
                default_days=days,
            )
        except ValueError as exc:
            return Response(
                {'error': str(exc)},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # Build base query
        base_filter = {
            'transaction_date__gte': start_date,
            'transaction_date__lte': end_date
        }
        if stock is not None:
            base_filter['stock'] = stock
        
        # Filter by role
        if role == 'buyer':
            queryset = FloorsheetData.objects.filter(
                buyer_broker=broker_num, **base_filter
            )
        elif role == 'seller':
            queryset = FloorsheetData.objects.filter(
                seller_broker=broker_num, **base_filter
            )
        else:  # both
            queryset = FloorsheetData.objects.filter(
                Q(buyer_broker=broker_num) | Q(seller_broker=broker_num),
                **base_filter
            )
        
        # Aggregate by stock
        stocks_as_buyer = FloorsheetData.objects.filter(
            buyer_broker=broker_num, **base_filter
        ).values(
            'stock__symbol'
        ).annotate(
            bought_quantity=Sum('quantity'),
            bought_amount=Sum('amount'),
            buy_count=Count('id')
        ).order_by('-bought_quantity')
        
        stocks_as_seller = FloorsheetData.objects.filter(
            seller_broker=broker_num, **base_filter
        ).values(
            'stock__symbol'
        ).annotate(
            sold_quantity=Sum('quantity'),
            sold_amount=Sum('amount'),
            sell_count=Count('id')
        ).order_by('-sold_quantity')
        
        # Combine into net position
        net_positions = {}
        
        for item in stocks_as_buyer:
            sym = item['stock__symbol']
            net_positions[sym] = {
                'symbol': sym,
                'bought_quantity': item['bought_quantity'],
                'bought_amount': float(item['bought_amount'] or 0),
                'buy_count': item['buy_count'],
                'sold_quantity': 0,
                'sold_amount': 0,
                'sell_count': 0
            }
        
        for item in stocks_as_seller:
            sym = item['stock__symbol']
            if sym in net_positions:
                net_positions[sym]['sold_quantity'] = item['sold_quantity']
                net_positions[sym]['sold_amount'] = float(item['sold_amount'] or 0)
                net_positions[sym]['sell_count'] = item['sell_count']
            else:
                net_positions[sym] = {
                    'symbol': sym,
                    'bought_quantity': 0,
                    'bought_amount': 0,
                    'buy_count': 0,
                    'sold_quantity': item['sold_quantity'],
                    'sold_amount': float(item['sold_amount'] or 0),
                    'sell_count': item['sell_count']
                }
        
        # Calculate net
        for sym in net_positions:
            pos = net_positions[sym]
            pos['net_quantity'] = pos['bought_quantity'] - pos['sold_quantity']
            pos['net_amount'] = pos['bought_amount'] - pos['sold_amount']
            pos['net_position'] = 'ACCUMULATING' if pos['net_quantity'] > 0 else 'DISTRIBUTING'
        
        # Sort by absolute net quantity
        sorted_positions = sorted(
            net_positions.values(),
            key=lambda x: abs(x['net_quantity']),
            reverse=True
        )
        
        # Summary stats
        total_bought = sum(p['bought_quantity'] for p in net_positions.values())
        total_sold = sum(p['sold_quantity'] for p in net_positions.values())
        
        return Response({
            'broker': broker_num,
            'date_range': {
                'start': start_date.isoformat(),
                'end': end_date.isoformat()
            },
            'summary': {
                'total_bought_quantity': total_bought,
                'total_sold_quantity': total_sold,
                'net_quantity': total_bought - total_sold,
                'overall_position': 'ACCUMULATING' if total_bought > total_sold else 'DISTRIBUTING',
                'stocks_traded': len(net_positions)
            },
            'positions': sorted_positions
        })


class StockSymbolsView(APIView):
    """
    Lightweight symbol index for the Floorsheet, Broker Holdings and Portfolio pickers.

    GET /api/stock-data/symbols/

    Returns every stock once so the frontend can filter locally while the user
    types - no request per keystroke. Cached for an hour; the daily scrape clears
    the cache.
    """

    required_features = ('floorsheet', 'broker_holdings', 'sharelist', 'portfolio')
    CACHE_KEY = 'stock-symbols-v2'
    CACHE_SECONDS = 3600

    @staticmethod
    def _suggested_symbols(symbols):
        """Pick six symbols for the empty picker, with graceful fallbacks.

        Price data is cheapest, then the floorsheet, then the symbol index
        itself. Falling all the way back to the index means the picker is never
        empty just because a scrape failed.
        """
        latest_price = StockData.objects.aggregate(latest=Max('date'))['latest']
        if latest_price is not None:
            rows = [
                row['stock__symbol']
                for row in (
                    StockData.objects
                    .filter(date=latest_price, stock__stock_type='stock')
                    .values('stock__symbol')
                    .annotate(qty=Sum('total_traded_quantity'))
                    .order_by('-qty')[:6]
                )
            ]
            if rows:
                return rows

        latest_trade = FloorsheetData.objects.aggregate(
            latest=Max('transaction_date')
        )['latest']
        if latest_trade is not None:
            rows = [
                row['stock__symbol']
                for row in (
                    FloorsheetData.objects
                    .filter(
                        transaction_date=latest_trade,
                        stock__stock_type='stock',
                    )
                    .values('stock__symbol')
                    .annotate(qty=Sum('quantity'))
                    .order_by('-qty')[:6]
                )
            ]
            if rows:
                return rows

        return [
            item['symbol']
            for item in symbols
            if item['stock_type'] == 'stock'
        ][:6]

    def get(self, request):
        # The symbol index is the critical part. Cache and suggestion failures
        # must degrade gracefully instead of returning a 500 to the picker.
        try:
            cached = cache.get(self.CACHE_KEY)
        except Exception as exc:  # noqa: BLE001 - cache is best effort
            logger.warning('Symbol cache read failed: %s', exc)
            cached = None

        if cached is not None:
            return Response(cached)

        symbols = list(
            Stock.objects.order_by('symbol').values(
                'id', 'symbol', 'security_name', 'stock_type'
            )
        )

        try:
            suggested = self._suggested_symbols(symbols)
        except Exception as exc:  # noqa: BLE001 - suggestions are optional
            logger.warning('Symbol suggestions failed: %s', exc)
            suggested = [
                item['symbol']
                for item in symbols
                if item['stock_type'] == 'stock'
            ][:6]

        payload = {
            'count': len(symbols),
            'suggested': suggested,
            'symbols': symbols,
        }

        try:
            cache.set(self.CACHE_KEY, payload, self.CACHE_SECONDS)
        except Exception as exc:  # noqa: BLE001 - cache is best effort
            logger.warning('Symbol cache write failed: %s', exc)

        return Response(payload)


class BrokerHoldingsView(APIView):
    """
    Per-broker bought / sold / net holdings for one stock over a date range.

    GET /api/stock-data/floorsheet/broker-holdings/?symbol=KKHC&start_date=&end_date=

    Query Parameters:
        - symbol: Stock symbol (required)
        - preset: latest_30 (default) | today | yesterday | this_week | last_week
          | this_month | last_month | custom. Presets are data-relative: they end
          on the stock's newest floorsheet date, so they never render an empty
          page just because the scrape is a day behind.
        - start_date: Range start, YYYY-MM-DD (implies preset=custom)
        - end_date: Range end, YYYY-MM-DD (implies preset=custom)
        - lookback_days: Cap how far back the carry-forward baseline reaches.
          0 (default) uses all available history before start_date.
        - exclude_self_trades: Exclude trades where buyer == seller (default: true)
        - min_net_qty: Drop brokers whose absolute net is below this (default: 0)
        - sort_by: net | bought | sold | broker (default: net)
        - limit: Max brokers returned (default: 50)

    Range analytics (bought / sold / net) are exact for the selected range. The
    carry-forward holdings figure is an estimate that needs floorsheet rows from
    before start_date; where those are missing, `estimated_holding_qty` is null and
    `holdings_reliability` is reported as `none` rather than returning a number
    that looks authoritative but is not.
    """

    DATE_FORMAT = '%Y-%m-%d'
    DEFAULT_RANGE_DAYS = 30

    def _parse_date(self, value, field):
        """Parse a YYYY-MM-DD query param, or return None when absent/invalid."""
        if not value:
            return None
        try:
            return datetime.strptime(value, self.DATE_FORMAT).date()
        except ValueError:
            return None

    def get(self, request):
        symbol = request.query_params.get('symbol')
        if not symbol:
            return Response(
                {'error': 'symbol query parameter is required'},
                status=status.HTTP_400_BAD_REQUEST
            )

        try:
            stock = Stock.objects.get(symbol=symbol.upper())
        except Stock.DoesNotExist:
            return Response(
                {'error': f"Stock with symbol '{symbol}' not found"},
                status=status.HTTP_404_NOT_FOUND
            )

        for field in ('start_date', 'end_date'):
            raw = request.query_params.get(field)
            if raw and self._parse_date(raw, field) is None:
                return Response(
                    {'error': f'Invalid {field} format. Use YYYY-MM-DD'},
                    status=status.HTTP_400_BAD_REQUEST
                )

        explicit_start = self._parse_date(
            request.query_params.get('start_date'), 'start_date'
        )
        explicit_end = self._parse_date(
            request.query_params.get('end_date'), 'end_date'
        )

        # Every preset is relative to this stock's newest floorsheet date, so
        # "Today" means the latest available session rather than an empty day.
        latest_floorsheet = (
            FloorsheetData.objects.filter(stock=stock)
            .aggregate(latest=Max('transaction_date'))['latest']
        )
        if latest_floorsheet is None:
            return Response({
                'symbol': stock.symbol,
                'security_name': stock.security_name,
                'message': 'No floorsheet data found for this stock',
                'brokers': [],
            })

        preset = request.query_params.get('preset') or (
            'custom' if (explicit_start or explicit_end) else 'latest_30'
        )

        try:
            start_date, end_date, preset, preset_label = resolve_date_range(
                stock=stock,
                latest_date=latest_floorsheet,
                preset=preset,
                start_date=explicit_start,
                end_date=explicit_end,
                default_days=self.DEFAULT_RANGE_DAYS,
            )
        except ValueError as exc:
            return Response(
                {'error': str(exc)},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            lookback_days = int(request.query_params.get('lookback_days', 0))
        except ValueError:
            lookback_days = 0
        try:
            min_net_qty = int(request.query_params.get('min_net_qty', 0))
        except ValueError:
            min_net_qty = 0
        try:
            limit = int(request.query_params.get('limit', 50))
        except ValueError:
            limit = 50

        exclude_self_trades = request.query_params.get(
            'exclude_self_trades', 'true'
        ).lower() not in ('false', '0', 'no')

        result = compute_broker_holdings(
            stock=stock,
            start_date=start_date,
            end_date=end_date,
            lookback_days=lookback_days,
            exclude_self_trades=exclude_self_trades,
            min_net_qty=min_net_qty,
            sort_by=request.query_params.get('sort_by', 'net'),
            limit=max(1, min(limit, 500)),
        )

        # Preset metadata + recent OHLC for the selected range.
        result['preset'] = preset
        result['preset_label'] = preset_label
        result['broker_names'] = broker_name_map()
        result['price_context'] = compute_price_context(
            stock,
            start_date,
            end_date,
            floorsheet_latest=latest_floorsheet,
        )

        # Cost-basis vs latest close. The estimate is only as good as the
        # floorsheet history available for the stock.
        current_close = (result.get('price_context') or {}).get('close')
        for record in result['brokers']:
            avg_buy = record.get('avg_buy_rate')
            record['ltp'] = current_close
            record['unrealized_pct'] = (
                round((current_close - avg_buy) / avg_buy * 100, 2)
                if current_close and avg_buy
                else None
            )

        # JSON-safe dates
        result['date_range']['start'] = start_date.isoformat()
        result['date_range']['end'] = end_date.isoformat()
        if result['baseline']['first_data_date']:
            result['baseline']['first_data_date'] = result['baseline']['first_data_date'].isoformat()
        result['coverage']['missing_days'] = [
            d.isoformat() for d in result['coverage']['missing_days']
        ]
        for record in result['brokers']:
            record['daily_net'] = [
                {'date': point['date'].isoformat(), 'net_qty': point['net_qty']}
                for point in record['daily_net']
            ]

        return Response(result)
