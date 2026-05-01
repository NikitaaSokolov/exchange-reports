#!/usr/bin/env python3
"""
Выгрузка закрытых сделок за последний месяц из Bybit → лист "История сделок".
Запускать локально: python export_history.py
"""

import os
import time
import logging
from datetime import datetime, timezone, timedelta

import gspread
import requests
from google.oauth2.service_account import Credentials
from pybit.unified_trading import HTTP
from dotenv import load_dotenv

load_dotenv()

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
log = logging.getLogger(__name__)

BYBIT_API_KEY    = os.getenv("BYBIT_API_KEY")
BYBIT_API_SECRET = os.getenv("BYBIT_API_SECRET")
BYBIT_TESTNET    = os.getenv("BYBIT_TESTNET", "false").lower() == "true"
SHEET_ID         = os.getenv("GOOGLE_SHEET_ID")
_creds_env = os.getenv("GOOGLE_CREDS_FILE", "service_account.json")
CREDS_FILE = _creds_env if os.path.exists(_creds_env) else os.path.join(os.path.dirname(__file__), "service_account.json")

SHEET_NAME = "История сделок"

HEADERS = [
    "№", "Токен", "Направление", "Дата открытия", "Дата закрытия",
    "Длительность", "Цена входа", "Цена выхода", "Маржа", "P&L $",
    "P&L %", "Фандинг", "Итог", "Сумма в рублях",
]


def fmt_dt(ts_ms):
    return datetime.fromtimestamp(int(ts_ms) / 1000, tz=timezone.utc).strftime("%d.%m.%Y %H:%M")


def get_usd_rub() -> float:
    try:
        r = requests.get("https://www.cbr-xml-daily.ru/daily_json.js", timeout=10)
        return float(r.json()["Valute"]["USD"]["Value"])
    except Exception as e:
        log.warning(f"ЦБ РФ недоступен ({e}), fallback=90")
        return 90.0


def fetch_all_closed_pnl(session: HTTP, start_ms: int, end_ms: int) -> list:
    """Получает все закрытые позиции за период. Bybit ограничивает запрос до 7 дней — бьём на чанки."""
    results = []
    chunk_ms = 7 * 24 * 60 * 60 * 1000  # 7 дней в мс

    chunk_start = start_ms
    while chunk_start < end_ms:
        chunk_end = min(chunk_start + chunk_ms, end_ms)
        cursor = None

        while True:
            params = dict(
                category="linear",
                startTime=chunk_start,
                endTime=chunk_end,
                limit=100,
            )
            if cursor:
                params["cursor"] = cursor

            res = session.get_closed_pnl(**params)
            items = res.get("result", {}).get("list", [])
            results.extend(items)
            log.info(f"  чанк {fmt_dt(chunk_start)}–{fmt_dt(chunk_end)}: +{len(items)} сделок")

            cursor = res.get("result", {}).get("nextPageCursor", "")
            if not cursor or not items:
                break
            time.sleep(0.3)

        chunk_start = chunk_end
        time.sleep(0.3)

    return results


_funding_debug_done = False

def fetch_funding(session: HTTP, symbol: str, start_ms: int, end_ms: int) -> float:
    """Фандинг за период позиции."""
    global _funding_debug_done
    try:
        res = session.get_transaction_log(
            accountType="UNIFIED",
            category="linear",
            type="SETTLEMENT",
            symbol=symbol,
            startTime=int(start_ms),
            endTime=int(end_ms),
            limit=100,
        )
        items = res.get("result", {}).get("list", [])
        if not _funding_debug_done:
            log.info(f"[DEBUG] funding {symbol} {fmt_dt(start_ms)}→{fmt_dt(end_ms)}: retCode={res.get('retCode')} items={len(items)}")
            if items:
                log.info(f"[DEBUG] keys: {list(items[0].keys())}")
                log.info(f"[DEBUG] item: {items[0]}")
            else:
                # Проверим есть ли вообще SETTLEMENT записи без фильтра
                r2 = session.get_transaction_log(accountType="UNIFIED", category="linear", type="SETTLEMENT", limit=3)
                i2 = r2.get("result", {}).get("list", [])
                log.info(f"[DEBUG] SETTLEMENT без фильтра: {len(i2)} записей")
                if i2:
                    log.info(f"[DEBUG] пример: {i2[0]}")
            _funding_debug_done = True
        return sum(float(x.get("funding", 0)) for x in items)
    except Exception as e:
        log.warning(f"funding error ({symbol}): {e}")
        return 0.0


def init_sheet(sh: gspread.Spreadsheet) -> gspread.Worksheet:
    try:
        ws = sh.worksheet(SHEET_NAME)
        ws.clear()
        log.info(f"Лист '{SHEET_NAME}' очищен")
    except gspread.WorksheetNotFound:
        ws = sh.add_worksheet(title=SHEET_NAME, rows=2000, cols=len(HEADERS))
        log.info(f"Лист '{SHEET_NAME}' создан")
    ws.update(values=[HEADERS], range_name=f"A1:{chr(64 + len(HEADERS))}1")
    return ws


def main():
    now_ms    = int(time.time() * 1000)
    start_ms  = int((datetime.now(timezone.utc) - timedelta(days=30)).timestamp() * 1000)

    log.info(f"Период: {fmt_dt(start_ms)} — {fmt_dt(now_ms)}")

    # Bybit
    session = HTTP(
        testnet=BYBIT_TESTNET,
        api_key=BYBIT_API_KEY,
        api_secret=BYBIT_API_SECRET,
    )

    log.info("Загружаю закрытые позиции с Bybit...")
    trades = fetch_all_closed_pnl(session, start_ms, now_ms)
    log.info(f"Найдено сделок: {len(trades)}")

    if not trades:
        log.info("Нет сделок за последний месяц.")
        return

    # Курс USD/RUB
    rate = get_usd_rub()
    log.info(f"Курс USD/RUB: {rate}")

    # Google Sheets
    scopes = [
        "https://www.googleapis.com/auth/spreadsheets",
        "https://www.googleapis.com/auth/drive",
    ]
    creds = Credentials.from_service_account_file(CREDS_FILE, scopes=scopes)
    gc = gspread.authorize(creds)
    sh = gc.open_by_key(SHEET_ID)
    ws = init_sheet(sh)

    # Формируем строки
    rows = []
    for i, t in enumerate(trades, start=1):
        symbol     = t.get("symbol", "")
        token      = symbol.replace("USDT", "").replace("PERP", "")
        side       = t.get("side", "")
        direction  = "Short" if side == "Buy" else "Long"
        open_ms    = int(t.get("createdTime", 0) or 0)
        close_ms   = int(t.get("updatedTime", 0) or 0)
        entry      = float(t.get("avgEntryPrice", 0) or 0)
        exit_p     = float(t.get("avgExitPrice", 0) or 0)
        pnl        = float(t.get("closedPnl", 0) or 0)
        pos_val    = float(t.get("cumEntryValue", 0) or 0)
        lev        = float(t.get("leverage", 1) or 1)
        margin     = pos_val / lev if lev else 0
        if open_ms and close_ms:
            diff_sec   = (close_ms - open_ms) / 1000
            hours      = int(diff_sec // 3600)
            minutes    = int((diff_sec % 3600) // 60)
            duration   = f"{hours}ч {minutes:02d}м"
        else:
            duration   = ""
        pnl_pct    = (pnl / margin * 100) if margin else 0

        log.info(f"  [{i}/{len(trades)}] {symbol} {direction} pnl={pnl:.2f} duration={duration} — загружаю фандинг...")
        funding    = fetch_funding(session, symbol, open_ms, close_ms) if open_ms and close_ms else 0.0
        log.info(f"    funding={funding}")
        net_pnl    = pnl + funding
        result     = margin + net_pnl
        rub_val    = net_pnl * rate

        time.sleep(0.2)

        rows.append([
            i,
            token,
            direction,
            fmt_dt(open_ms) if open_ms else "",
            fmt_dt(close_ms) if close_ms else "",
            duration,
            entry,
            exit_p,
            round(margin, 2),
            round(net_pnl, 2),
            round(pnl_pct / 100, 6),
            round(funding, 2),
            round(result, 2),
            round(rub_val, 2),
        ])

    # Записываем все строки за раз
    ws.update(
        values=rows,
        range_name=f"A2:{chr(64 + len(HEADERS))}{1 + len(rows)}",
        value_input_option="USER_ENTERED",
    )

    log.info(f"Готово! Записано {len(rows)} сделок в лист '{SHEET_NAME}'")


if __name__ == "__main__":
    main()
