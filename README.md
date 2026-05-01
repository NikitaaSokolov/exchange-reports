# Exchange Reports -- Real-Time Trading Dashboard

Automatically syncs trading positions from **Bybit** and **BingX** exchanges to Google Sheets in real-time. Tracks open/closed trades, P&L, drawdowns, and MAE metrics.

## Features

- **Real-time position tracking** via WebSocket (Bybit) and REST polling (BingX)
- **Automatic Google Sheets sync** with 3 sheets: Trades, Analytics, General Analytics
- **MAE (Maximum Adverse Excursion) tracking** -- monitors how far price moves against your position
- **Multi-exchange support** -- Bybit and BingX with unified data pipeline
- **USD/RUB conversion** via Central Bank of Russia API
- **Funding rate tracking** for both exchanges
- **Auto-restore** -- recovers open positions from the spreadsheet on restart

## How It Works

1. **Bybit** positions are tracked via a private WebSocket stream. A public WebSocket subscribes to tickers for real-time MAE/drawdown updates.
2. **BingX** positions are polled every 30 seconds via REST API with HMAC-SHA256 authentication.
3. When a position opens, a new row is written to all 3 sheets. When it closes, the row is updated with final P&L, funding, exit price, and duration.
4. Drawdown metrics (max drawdown in USD, drawdown % of position, price move % against position) are updated on every tick and persisted every 15 minutes.

## Tech Stack

- **Python 3**, asyncio, threading
- **pybit** -- Bybit WebSocket + REST API
- **requests** -- BingX REST API (HMAC-SHA256 signed)
- **gspread** + **google-auth** -- Google Sheets API
- **python-dotenv** -- environment configuration
- Deployed as a **systemd service** on a Linux VPS

## Google Sheets Structure

### Sheet 1: Trades (19 columns)
| # | Status | Token | Open Date | Margin | Close Date | Result | Profit $ | P&L % | Days | RUB | Funding | Entry Price | Exit Price | Direction | Max Drawdown $ | Drawdown % | Price Move Against % | Exchange |
|---|--------|-------|-----------|--------|------------|--------|----------|-------|------|-----|---------|-------------|------------|-----------|----------------|------------|----------------------|----------|

### Sheet 2: Analytics (17 columns)
Includes checkboxes for marking trades, weekday of entry, and formula-based columns for calculated fields.

### Sheet 3: General Analytics
Aggregated view across both exchanges.

## Setup

### 1. Clone the repository

```bash
git clone https://github.com/NikitaaSokolov/exchange-reports.git
cd exchange-reports
```

### 2. Install dependencies

```bash
pip install -r requirements.txt
```

### 3. Configure Google Sheets API

1. Go to [Google Cloud Console](https://console.cloud.google.com/)
2. Create a new project (or select an existing one)
3. Enable the **Google Sheets API** and **Google Drive API**
4. Create a **Service Account** and download the JSON credentials file
5. Save it as `service_account.json` in the project root
6. Share your Google Spreadsheet with the service account email (Editor access)

### 4. Set up environment variables

```bash
cp .env.example .env
```

Edit `.env` and fill in your API keys:

- **Bybit**: Get API keys from [Bybit API Management](https://www.bybit.com/app/user/api-management)
- **BingX**: Get API keys from [BingX API Management](https://bingx.com/en/account/api/) (optional -- if left empty, BingX is skipped)
- **Google Sheet ID**: The ID from your spreadsheet URL: `docs.google.com/spreadsheets/d/SHEET_ID_HERE/edit`

### 5. Run

```bash
python main.py
```

### 6. Deploy as a systemd service (optional)

Create `/etc/systemd/system/exchange-reports.service`:

```ini
[Unit]
Description=Exchange Reports Trading Dashboard
After=network.target

[Service]
Type=simple
WorkingDirectory=/path/to/exchange-reports
ExecStart=/usr/bin/python3 main.py
Restart=always
RestartSec=10
EnvironmentFile=/path/to/exchange-reports/.env

[Install]
WantedBy=multi-user.target
```

Then enable and start:

```bash
sudo systemctl daemon-reload
sudo systemctl enable exchange-reports
sudo systemctl start exchange-reports
```

## Project Structure

```
.
├── main.py              # Main application -- exchange tracking + Google Sheets sync
├── export_history.py    # Utility: export last 30 days of closed Bybit trades
├── fix_last_trade.py    # Utility: fix/patch the last trade record
├── fix_margin.py        # Utility: fix margin values in existing rows
├── requirements.txt     # Python dependencies
├── .env.example         # Environment variables template
└── service_account.json # Google API credentials (not tracked in git)
```

## Requirements

- Python 3.10+
- Bybit API key with read access to positions
- BingX API key (optional)
- Google Cloud service account with Sheets API enabled

## License

MIT

## Author

**Nikita Sokolov** -- [GitHub](https://github.com/NikitaaSokolov)
