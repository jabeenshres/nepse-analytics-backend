# Changelog — Phases 1–5

All changes are deterministic SQL/ORM aggregation and rule-based logic. No ML,
predictions, LSTM or Random Forest were added.

## Broker Holdings self-trade visibility

- Broker Holdings now always computes and returns per-broker self-trade
  aggregates even when `exclude_self_trades=true`:
  - `self_trade_qty`
  - `self_trade_amount`
  - `self_trade_count`
  - `self_trade_pct`
- Self-only brokers are included in the response with zero bought/sold/net but
  their self-trade quantities visible.
- Summary includes `self_trade_qty`, `self_trade_amount` and `self_trade_count`.
- Summary also exposes `gross_qty`, `gross_amount`, `qty_excl_self` and
  `amount_excl_self` so the Broker Holdings totals can be reconciled against
  the Floorsheet page.
- New sort option: `sort_by=self`.
- The `exclude_self_trades` toggle still controls whether self-trades are
  counted inside bought/sold/net; the Self columns are always populated.

## Phase 1 — bug fixes

- Stock detail route now resolves either a numeric stock ID or a symbol.
- Candlestick inputs are sorted ascending and deduplicated by date.
- Symbol index access accepts any of `floorsheet`, `broker_holdings`,
  `sharelist` or `portfolio`.
- Broker Analytics leaderboard/detail accept `exclude_self_trades`
  (default `true`) and include the flag in cache keys and responses.
- Broker Holdings `min_net_qty` input is debounced in the UI.
- Floorsheet analysis, broker activity and NEPSE index analysis/comparison
  windows are anchored to the latest stored data date.
- Numeric query parameters return HTTP 400 instead of raising 500.
- Indices cards open the Detailed Analysis tab.
- Users role toggle reverts and shows an inline error on failure.
- Top Stocks search input syncs with `?symbol=`.

## Phase 2 — existing backend wired into the UI

- Broker Analytics now renders the existing `daily` flow as net bars plus a
  cumulative line.
- Floorsheet buyer/seller broker filters are URL-backed and validated.
- Large-block panel on Floorsheet, using the existing 5× average quantity rule.
- Broker pairs panel on Floorsheet.
- New pages:
  - `/VolumeSpikes`
  - `/UnusualActivity`
  - `/Portfolio`
- New feature keys: `portfolio`.
- Portfolio page uses the existing portfolio, holding, trade and performance
  APIs; performance falls back to the latest `StockData` close when a holding
  has no stored current price.
- `live_total_return` added to the performance response.

## Phase 3 — broker market features

New endpoints, all gated by `broker_holdings` and cached for 300 seconds:

| Endpoint | Purpose |
|---|---|
| `/api/stock-data/broker-analytics/streaks/` | Consecutive net-buy/net-sell streaks |
| `/api/stock-data/broker-analytics/concentration/` | Top buyer/seller share + HHI per stock |
| `/api/stock-data/broker-analytics/stock-flow/` | Market-wide net accumulation/distribution |
| `/api/stock-data/broker-analytics/compare/` | 2–4 broker comparison + common stocks + daily flow |
| `/api/stock-data/broker-analytics/pairs/` | Buyer/seller broker pair flow |
| `/api/stock-data/broker-analytics/matrix/` | Broker × stock net-quantity matrix |
| `/api/stock-data/broker-analytics/market-share/` | Broker share of daily/weekly turnover |
| `/api/stock-data/broker-analytics/sector-flow/` | Sector-level net broker flow |
| `/api/stock-data/broker-analytics/brokers/` | Broker number/name directory |
| `/api/stock-data/floorsheet/self-trades/` | Possible self-trade report |

Other Phase 3 changes:

- Broker Holdings shows Avg Buy, Avg Sell, LTP and Unrealized %.
- Expanded broker rows show a cumulative net-quantity line from the baseline.
- `Broker` model, fixture and CSV import command:
  ```bash
  python manage.py import_brokers --csv brokers.csv
  ```
- Broker names are included in responses and shown next to broker numbers;
  unknown brokers fall back to the number.
- Self-trade results are labelled “possible”, never confirmed.

## Phase 4 — market and price features

- Dashboard market breadth: advancers, decliners, unchanged, turnover, volume,
  trades.
- Dashboard date picker (`/?date=YYYY-MM-DD`).
- `/Leaders` page for turnover, volume and trade count.
- Screener types `near_52w_high` and `near_52w_low` with a proximity threshold.
- `Stock.sector` field and `load_sectors` command:
  ```bash
  python manage.py load_sectors --csv sectors.csv
  ```
- Sector filters on Stock Prices, Screener and market-wide broker pages.
- `/api/stock-data/sectors/` directory endpoint.
- `/api/stock-data/compare/` and `/Compare` for 2–4 stocks.

## Phase 5 — UX / platform

- Stock detail gets a Brokers tab with date range, top 10 buyers/sellers,
  floorsheet summary and large-block trades.
- Shared CSV helper: `src/app/lib/exportCsv.js`.
- CSV export added across stock, screener, floorsheet, broker and new tables.
- Sorting added to Stock Prices, Screener and Floorsheet; broker leaderboard
  retains its server-side Rank by selector.
- Watchlist:
  - `Watchlist` model and API.
  - Star toggle on Stock Prices.
  - `/Watchlist` page.
- Rule-based alerts:
  - 5% daily move.
  - Volume ≥ 2× 20-day average.
  - Three consecutive broker net-buy days.
  - Evaluated after `run_daily_scrape`; shown on `/Watchlist`.
- Predictions tab and LSTM/RF detail columns hidden; AI copy removed from About.
- `TechnicalIndicatorsView` and `TradingSignalsView` added to `VIEW_FEATURES`.
- Removed `db.json` and `scrapdata/Scrapper.py` after confirming no imports.
- Legacy `StockData` app was left installed because it still owns historical
  tables/migrations.

## Migrations

- `accounts/0008_alter_rolefeatureaccess_feature.py` — portfolio key
- `accounts/0009_alter_rolefeatureaccess_feature.py` — watchlist key
- `stock_data/0010_broker_stock_sector.py` — Broker model + Stock.sector
- `stock_data/0011_watchlist_...py` — Watchlist
- `stock_data/0012_watchlistalert_...py` — WatchlistAlert

Apply with:

```bash
python manage.py migrate
```

## Notes / limitations

- Floorsheet history starts **2025-10-30**.
- Broker names are a partial seed; use `import_brokers` to complete.
- Sector data is user-maintained; the example CSV is not a complete mapping.
- Market-share aggregation over a 30-day range can take several seconds on the
  first uncached request.
- Alerts are in-app only; no email delivery.
