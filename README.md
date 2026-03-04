# Polymarket Arbitrage

Data fetching, visualization, and automated trade execution for Polymarket prediction markets.

## Features

- **Data fetching** – Markets from Gamma API, order books from CLOB API
- **Arbitrage detection** – YES+NO lock-in when `ask_yes + ask_no < 1.0`
- **Visualization** – Plotly charts and HTML reports
- **Trade execution** – Automated execution via py-clob-client (requires credentials)
- **Web frontend** – Streamlit app for interactive viewing

## Quick Start

### Install

```bash
pip install -r requirements.txt
# or
pip install -e .
```

### Run the web frontend

```bash
streamlit run app.py
```

Open [http://localhost:8501](http://localhost:8501) in your browser.

### CLI

```bash
polymarket-arb fetch-markets --limit 50
polymarket-arb scan-arbitrage --limit 50 --min-profit 0.5
polymarket-arb visualize --output report.html
polymarket-arb execute --dry-run  # dry run (no real trades)
```

## Web Frontend

The Streamlit app (`app.py`) provides:

| Page | Description |
|------|-------------|
| **Markets** | Fetch and browse markets; download CSV |
| **Arbitrage Scan** | Scan for opportunities; view table and chart |
| **Order Book** | View order book depth for a token ID |
| **Summary** | Quick stats, top opportunity, export HTML report |

Run with:

```bash
streamlit run app.py
```

## Configuration

For **read-only** use (markets, arbitrage scan, visualizations): no configuration needed.

For **trade execution**: set in `.env` (copy from `.env.example`):

- `PRIVATE_KEY` – Wallet private key
- `POLYMARKET_FUNDER_ADDRESS` – Proxy/funder address

See [Polymarket Authentication](https://docs.polymarket.com/developers/CLOB/authentication) for setup.

## Documentation

- [docs/SPECIFICATION.md](docs/SPECIFICATION.md) – Function specifications for agent handoff
