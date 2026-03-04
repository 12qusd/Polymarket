# Polymarket Arbitrage System

## Architecture
- **Backend**: FastAPI (Python 3.11+) with async throughout
- **Frontend**: React + Tailwind CSS (Vite, port 3000, proxies to backend 8000)
- **Database**: SQLite with WAL mode (`data/polymarket.db`)
- **External APIs**: Polymarket Gamma API, CLOB API, Data API

## Key Constraints
- All Polymarket API calls MUST route through configured proxy (`PROXY_URL` in `.env`)
- Never store private keys in plaintext — use environment variables only
- ROI calculations MUST use ask-side prices and include 2% taker fee per leg
- Paper trading mode is the default; live execution requires `EXECUTION_MODE=live`
- SQLite WAL mode for all database operations

## Project Structure
```
polymarket/          # Data ingestion layer
  client.py          # Async API client (httpx + py_clob_client)
  normalizer.py      # Raw → NormalizedMarket conversion
  scheduler.py       # APScheduler for periodic refresh
  models.py          # Shared data models (NormalizedMarket, ArbOpportunity, etc.)
  config.py          # Config from env vars
  database.py        # SQLite WAL database layer

arb_engine/          # Arbitrage detection
  strategies/        # 5 strategy implementations (2A-2E)
  feasibility.py     # Liquidity, slippage, staleness checks
  roi.py             # ROI calculator (annualized)
  scanner.py         # Orchestrator that runs all strategies

execution/           # Trade execution
  wallet.py          # Wallet/auth via py_clob_client
  executor.py        # Order placement (paper + live)
  risk.py            # Position limits, kill switch
  positions.py       # Position tracking and PnL

api/                 # FastAPI backend
  main.py            # App entry point with WebSocket
  routes/            # REST endpoints (markets, arbitrage, execution, positions)

frontend/            # React + Tailwind
  src/components/polymarket/  # Dashboard, ArbScanner, OpportunityDetail, ExecutionLog

infra/               # Infrastructure
  proxy_health.py    # Proxy verification
  wireguard/         # VPN setup scripts
```

## Running
```bash
# Backend
pip install -e .
uvicorn api.main:app --reload --port 8000

# Frontend
cd frontend && npm install && npm run dev

# Scanner (standalone)
python -m polymarket.scheduler
```

## Testing
```bash
pytest tests/ -v
```
