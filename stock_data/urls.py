from django.urls import path, include
from rest_framework.routers import DefaultRouter
from .views import (
    StockDataViewSet,
    StockViewSet,
    LoadStockDataView,
    StructuredDataView,
    StockSectorsView,
    MarketBreadthView,
    StockCompareView,
    LatestStockDataViewSet
)
from .analysis_views import (
    TechnicalIndicatorsView,
    TradingSignalsView,
    StockScreenerView,
    BacktestStrategyView,
    PortfolioViewSet,
    PortfolioHoldingViewSet,
    TradeViewSet,
    PortfolioPerformanceView,
    BacktestResultViewSet,
    WatchlistViewSet,
    WatchlistAlertViewSet,
)
from .unusual_activity_views import (
    UnusualActivityDetectorView,
    AccumulationAlertView,
    BreakoutWatchlistView,
    TopStocksToWatchView,
    VolumeSpikeDetectorView,
    StockRecommendationsView,
)
from .floorsheet_views import (
    FloorsheetUploadView,
    FloorsheetScrapeView,
    NepalstockFloorsheetScrapeView,
    FloorsheetDataView,
    FloorsheetAnalysisView,
    BrokerActivityView,
    BrokerHoldingsView,
    StockSymbolsView,
)
from .nepse_indices_views import (
    NepseIndicesScrapeView,
    NepseIndicesDataView,
    NepseIndicesAnalysisView,
    NepseIndicesCompareView,
    NepseIndicesListView,
)
from .broker_analytics_views import (
    BrokerAnalyticsDetailView,
    BrokerAnalyticsLeaderboardView,
)
from .broker_market_views import (
    BrokerCompareView,
    BrokerConcentrationView,
    BrokerListView,
    BrokerMarketShareView,
    BrokerMatrixView,
    BrokerPairsView,
    BrokerSectorFlowView,
    BrokerStockFlowView,
    BrokerStreaksView,
    SelfTradesView,
)

router_stock_data = DefaultRouter()
router_stock_data.register(r"entries", StockDataViewSet, basename="stock-data-entry")

router_stock = DefaultRouter()
router_stock.register(r"", StockViewSet, basename="stock")

# Portfolio and analysis routers
router_portfolio = DefaultRouter()
router_portfolio.register(r"", PortfolioViewSet, basename="portfolio")

router_holdings = DefaultRouter()
router_holdings.register(r"", PortfolioHoldingViewSet, basename="holding")

router_trades = DefaultRouter()
router_trades.register(r"", TradeViewSet, basename="trade")

router_backtest_results = DefaultRouter()
router_backtest_results.register(r"", BacktestResultViewSet, basename="backtest-result")

router_watchlist = DefaultRouter()
router_watchlist.register(r"", WatchlistViewSet, basename="watchlist")

router_watchlist_alerts = DefaultRouter()
router_watchlist_alerts.register(r"", WatchlistAlertViewSet, basename="watchlist-alert")

urlpatterns = [
    # Specific paths must come before router includes to avoid conflicts
    path('fetch/', LoadStockDataView.as_view(), name='fetch-stock-data'),
    path('structured/', StructuredDataView.as_view(), name='structured-data'),
    path('latest/', LatestStockDataViewSet.as_view({'get': 'list'}), name='latest-stock-data'),
    path('sectors/', StockSectorsView.as_view(), name='stock-sectors'),
    path('market-breadth/', MarketBreadthView.as_view(), name='market-breadth'),
    path('compare/', StockCompareView.as_view(), name='stock-compare'),
    
    # Technical Analysis endpoints
    path('analysis/indicators/', TechnicalIndicatorsView.as_view(), name='technical-indicators'),
    path('analysis/signals/', TradingSignalsView.as_view(), name='trading-signals'),
    path('analysis/screener/', StockScreenerView.as_view(), name='stock-screener'),
    path('analysis/backtest/', BacktestStrategyView.as_view(), name='backtest-strategy'),
    path('analysis/backtest-results/', include(router_backtest_results.urls)),
    
    # Unusual Activity Detection endpoints
    path('analysis/unusual-activity/', UnusualActivityDetectorView.as_view(), name='unusual-activity'),
    path('analysis/accumulation-alerts/', AccumulationAlertView.as_view(), name='accumulation-alerts'),
    path('analysis/breakout-watchlist/', BreakoutWatchlistView.as_view(), name='breakout-watchlist'),
    path('analysis/top-stocks/', TopStocksToWatchView.as_view(), name='top-stocks-to-watch'),
    path('analysis/volume-spikes/', VolumeSpikeDetectorView.as_view(), name='volume-spikes'),
    path('analysis/recommendations/', StockRecommendationsView.as_view(), name='stock-recommendations'),
    
    # Portfolio management endpoints
    path('portfolios/', include(router_portfolio.urls)),
    path('holdings/', include(router_holdings.urls)),
    path('trades/', include(router_trades.urls)),
    path('portfolio-performance/', PortfolioPerformanceView.as_view(), name='portfolio-performance'),
    path('watchlist/', include(router_watchlist.urls)),
    path('watchlist-alerts/', include(router_watchlist_alerts.urls)),
    
    # Lightweight stock index for autocomplete
    path('symbols/', StockSymbolsView.as_view(), name='stock-symbols'),

    # Market-wide broker analytics
    path(
        'broker-analytics/leaderboard/',
        BrokerAnalyticsLeaderboardView.as_view(),
        name='broker-analytics-leaderboard',
    ),
    path(
        'broker-analytics/detail/',
        BrokerAnalyticsDetailView.as_view(),
        name='broker-analytics-detail',
    ),
    path(
        'broker-analytics/streaks/',
        BrokerStreaksView.as_view(),
        name='broker-analytics-streaks',
    ),
    path(
        'broker-analytics/concentration/',
        BrokerConcentrationView.as_view(),
        name='broker-analytics-concentration',
    ),
    path(
        'broker-analytics/stock-flow/',
        BrokerStockFlowView.as_view(),
        name='broker-analytics-stock-flow',
    ),
    path(
        'broker-analytics/compare/',
        BrokerCompareView.as_view(),
        name='broker-analytics-compare',
    ),
    path(
        'broker-analytics/pairs/',
        BrokerPairsView.as_view(),
        name='broker-analytics-pairs',
    ),
    path(
        'broker-analytics/matrix/',
        BrokerMatrixView.as_view(),
        name='broker-analytics-matrix',
    ),
    path(
        'broker-analytics/market-share/',
        BrokerMarketShareView.as_view(),
        name='broker-analytics-market-share',
    ),
    path(
        'broker-analytics/sector-flow/',
        BrokerSectorFlowView.as_view(),
        name='broker-analytics-sector-flow',
    ),
    path(
        'broker-analytics/brokers/',
        BrokerListView.as_view(),
        name='broker-analytics-brokers',
    ),
    path(
        'floorsheet/self-trades/',
        SelfTradesView.as_view(),
        name='floorsheet-self-trades',
    ),

    # Floorsheet data endpoints
    path('floorsheet/upload/', FloorsheetUploadView.as_view(), name='floorsheet-upload'),
    path('floorsheet/scrape/', FloorsheetScrapeView.as_view(), name='floorsheet-scrape'),
    path('floorsheet/nepalstock-scrape/', NepalstockFloorsheetScrapeView.as_view(), name='nepalstock-floorsheet-scrape'),
    path('floorsheet/data/', FloorsheetDataView.as_view(), name='floorsheet-data'),
    path('floorsheet/analysis/', FloorsheetAnalysisView.as_view(), name='floorsheet-analysis'),
    path('floorsheet/broker/', BrokerActivityView.as_view(), name='broker-activity'),
    path('floorsheet/broker-holdings/', BrokerHoldingsView.as_view(), name='broker-holdings'),
    
    # NEPSE Indices endpoints
    path('indices/scrape/', NepseIndicesScrapeView.as_view(), name='nepse-indices-scrape'),
    path('indices/data/', NepseIndicesDataView.as_view(), name='nepse-indices-data'),
    path('indices/analysis/', NepseIndicesAnalysisView.as_view(), name='nepse-indices-analysis'),
    path('indices/compare/', NepseIndicesCompareView.as_view(), name='nepse-indices-compare'),
    path('indices/list/', NepseIndicesListView.as_view(), name='nepse-indices-list'),
    
    # Router includes
    path('entries/', include(router_stock_data.urls)),
    path('', include(router_stock.urls)),
]
