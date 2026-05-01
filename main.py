#!/usr/bin/env python3
import os, time, logging, hmac, hashlib, threading, json
from datetime import datetime, timezone, timedelta
import requests, gspread
from google.oauth2.service_account import Credentials
from pybit.unified_trading import WebSocket, HTTP
from dotenv import load_dotenv

load_dotenv()
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[
        logging.StreamHandler(),
        logging.FileHandler("trades.log", encoding="utf-8"),
    ],
)
log = logging.getLogger(__name__)

# ── Bybit ──
BYBIT_API_KEY    = os.getenv("BYBIT_API_KEY")
BYBIT_API_SECRET = os.getenv("BYBIT_API_SECRET")
BYBIT_TESTNET    = os.getenv("BYBIT_TESTNET", "false").lower() == "true"

# ── BingX ──
BINGX_API_KEY    = os.getenv("BINGX_API_KEY", "")
BINGX_API_SECRET = os.getenv("BINGX_API_SECRET", "")
BINGX_BASE       = "https://open-api.bingx.com"

# ── Google Sheets ──
SHEET_ID         = os.getenv("GOOGLE_SHEET_ID")
SHEET_NAME       = os.getenv("GOOGLE_SHEET_NAME", "Сделки")
SHEET2_NAME      = "Аналитика"
SHEET3_NAME      = "Общая аналитика"
CREDS_FILE       = os.getenv("GOOGLE_CREDS_FILE", "service_account.json")

# Лист 1 — столбцы (A–S, 19 столбцов)
S1_NUM=1;S1_STATUS=2;S1_TOKEN=3;S1_OPEN_DT=4;S1_MARGIN=5
S1_CLOSE_DT=6;S1_RESULT=7;S1_PROFIT=8;S1_PNL=9;S1_DAYS=10
S1_RUB=11;S1_FUND=12;S1_ENTRY=13;S1_EXIT=14;S1_DIR=15
S1_DRAWDOWN=16;S1_DRAWDOWN_PCT=17;S1_PRICE_ADV=18;S1_EXCHANGE=19
DATA1 = 2

HEADERS1 = ["№","Состояние","Токен","Дата/время начала","Сумма (маржа)",
            "Дата/время окончания","Итог сделки","Профит $","P&L %","Дни",
            "Сумма в рублях","Фандинг","Цена входа","Цена выхода","Направление",
            "Макс. просадка $","Просадка позиции %","Рост цены против позиции %","Биржа"]

# Лист 2 — столбцы (A–Q, 17 столбцов)
S2_NUM=1;S2_STATUS=2;S2_TOKEN=3;S2_OPEN_DT=4;S2_SUM=5
S2_CLOSE_DT=6;S2_RESULT=7;S2_PROFIT=8;S2_PNL=9;S2_DAYS=10
S2_RUB=11;S2_FUND=12;S2_WEEKDAY=13
S2_DRAWDOWN=14;S2_DRAWDOWN_PCT=15;S2_PRICE_ADV=16;S2_EXCHANGE=17
DATA2 = 4

HEADERS2 = ["№","Отмечено","Токен","Дата начала сделки","Сумма",
            "Дата окончания сделки","Итог сделки","Профит","P&L","Дни",
            "Рубли","Фандинг","День недели (вход в сделку)",
            "Макс. просадка $","Просадка позиции %","Рост цены против позиции %","Биржа"]

DAYS_RU = ["Понедельник","Вторник","Среда","Четверг","Пятница","Суббота","Воскресенье"]
MSK = timezone(timedelta(hours=3))

open_positions = {}
ws1 = ws2 = ws3 = http_session = ws_public = None
ticker_subscribed = set()


def fmt_dt(ts_ms):
    return datetime.fromtimestamp(int(ts_ms)/1000, tz=MSK).strftime("%d.%m.%Y %H:%M")

def fmt_date(ts_ms):
    return datetime.fromtimestamp(int(ts_ms)/1000, tz=MSK).strftime("%d.%m.%Y")

def day_of_week(ts_ms):
    dt = datetime.fromtimestamp(int(ts_ms)/1000, tz=MSK)
    return DAYS_RU[dt.weekday()]

def get_usd_rub():
    try:
        r = requests.get("https://www.cbr-xml-daily.ru/daily_json.js", timeout=10)
        return float(r.json()["Valute"]["USD"]["Value"])
    except Exception as e:
        log.warning(f"ЦБ РФ недоступен ({e}), fallback=90")
        return 90.0

def _row_float(row, col_idx, default=0.0):
    try:
        val = row[col_idx] if col_idx < len(row) else None
        if not val:
            return default
        cleaned = str(val)
        cleaned = cleaned.replace('\u00a0', '').replace('\u2212', '-')
        for ch in ('$', '€', '₽', '%', '+', ' '):
            cleaned = cleaned.replace(ch, '')
        cleaned = cleaned.replace(',', '.')
        return float(cleaned)
    except (ValueError, TypeError):
        return default

def safe_ts(ts, fallback_now=True):
    now_ms = int(time.time() * 1000)
    try:
        ts_int = int(ts)
        if ts_int <= 0:
            return now_ms if fallback_now else 0
        if fallback_now and (now_ms - ts_int) > 7 * 24 * 60 * 60 * 1000:
            log.warning(f"safe_ts: createdTime слишком старый ({fmt_dt(ts_int)}), используем текущее время")
            return now_ms
        return ts_int
    except (ValueError, TypeError):
        return now_ms if fallback_now else 0

def symbol_to_token(symbol):
    return symbol.replace("USDT","").replace("PERP","")

def bingx_symbol_to_token(symbol):
    return symbol.split("-")[0]


# ═══════════════════════════════════════════
#  Bybit REST
# ═══════════════════════════════════════════

def fetch_closed_pnl(symbol, open_ts_ms=0):
    for attempt in range(4):
        try:
            delay = 2 + attempt * 3
            time.sleep(delay)
            kwargs = dict(category="linear", symbol=symbol, limit=100)
            if open_ts_ms:
                kwargs["startTime"] = int(open_ts_ms)
            res = http_session.get_closed_pnl(**kwargs)
            items = res.get("result", {}).get("list", [])
            if not items:
                if attempt < 3:
                    log.info(f"  → fetch_closed_pnl {symbol}: попытка {attempt+1}/4 — нет данных, повтор через {2+(attempt+1)*3}с...")
                    continue
                log.warning(f"  → fetch_closed_pnl {symbol}: все 4 попытки пусты")
                return None
            total_pnl = sum(float(x.get("closedPnl", 0) or 0) for x in items)
            last = items[0]
            last["closedPnl"] = str(total_pnl)
            log.info(f"  → fetch_closed_pnl {symbol}: {len(items)} записей, closedPnl={total_pnl:.4f} (попытка {attempt+1})")
            return last
        except Exception as e:
            log.warning(f"get_closed_pnl error ({symbol}, попытка {attempt+1}): {e}")
    return None

def fetch_position_margin(symbol):
    try:
        time.sleep(0.5)
        res = http_session.get_positions(category="linear", symbol=symbol)
        items = res.get("result", {}).get("list", [])
        if items:
            p = items[0]
            pos_im  = float(p.get("positionIM", 0) or 0)
            pos_val = float(p.get("positionValue", 0) or 0)
            lev     = float(p.get("leverage", 0) or 0)
            margin  = pos_im if pos_im > 0 else (pos_val / lev if lev else 0)
            log.info(f"  → REST margin {symbol}: positionIM={pos_im}, positionValue={pos_val}, leverage={lev} → margin={margin:.2f}")
            return margin if margin > 0 else None
    except Exception as e:
        log.warning(f"get_positions error ({symbol}): {e}")
    return None

def fetch_funding(symbol, start_ms, end_ms):
    try:
        res = http_session.get_transaction_log(
            accountType="UNIFIED", category="linear", type="SETTLEMENT",
            symbol=symbol, startTime=int(start_ms), endTime=int(end_ms), limit=100,
        )
        items = res.get("result", {}).get("list", [])
        total = sum(float(x.get("funding", 0)) for x in items)
        log.info(f"fetch_funding {symbol}: {len(items)} записей, итого={total}")
        return total
    except Exception as e:
        log.warning(f"funding error ({symbol}): {e}")
        return 0.0


# ═══════════════════════════════════════════
#  BingX REST
# ═══════════════════════════════════════════

def _bingx_sign(params_str):
    return hmac.new(BINGX_API_SECRET.encode(), params_str.encode(), hashlib.sha256).hexdigest()

def _bingx_request(method, path, params=None):
    if params is None:
        params = {}
    params["timestamp"] = str(int(time.time() * 1000))
    qs = "&".join(f"{k}={v}" for k, v in sorted(params.items()))
    sig = _bingx_sign(qs)
    url = f"{BINGX_BASE}{path}?{qs}&signature={sig}"
    headers = {"X-BX-APIKEY": BINGX_API_KEY}
    resp = requests.request(method, url, headers=headers, timeout=10)
    resp.raise_for_status()
    return resp.json()

def fetch_position_margin_bingx(symbol):
    try:
        data = _bingx_request("GET", "/openApi/swap/v2/user/positions", {"symbol": symbol})
        positions = data.get("data", [])
        if not positions:
            return None
        for p in positions:
            amt = abs(float(p.get("positionAmt", 0) or 0))
            if amt > 0:
                margin = float(p.get("initialMargin", 0) or 0)
                log.info(f"  → BingX REST margin {symbol}: initialMargin={margin:.2f}")
                return margin if margin > 0 else None
    except Exception as e:
        log.warning(f"BingX get_positions error ({symbol}): {e}")
    return None

def fetch_closed_pnl_bingx(symbol, open_ts_ms=0):
    for attempt in range(4):
        try:
            delay = 2 + attempt * 3
            time.sleep(delay)
            params = {"symbol": symbol, "limit": "100"}
            if open_ts_ms:
                params["startTs"] = str(int(open_ts_ms))
            data = _bingx_request("GET", "/openApi/swap/v2/trade/allOrders", params)
            orders = data.get("data", {}).get("orders", [])
            if not orders:
                log.info(f"BingX closed_pnl {symbol}: нет ордеров, пробуем closedOrders")
                data = _bingx_request("GET", "/openApi/swap/v2/trade/closedOrders", params)
                orders = data.get("data", {}).get("orders", [])
            if not orders:
                if attempt < 3:
                    log.info(f"  → BingX closed_pnl {symbol}: попытка {attempt+1}/4 — нет данных, повтор через {2+(attempt+1)*3}с...")
                    continue
                log.warning(f"  → BingX closed_pnl {symbol}: все 4 попытки пусты")
                return None
            filled = [x for x in orders if x.get("status") == "FILLED"]
            if not filled:
                filled = orders
            total_pnl = sum(float(x.get("profit", 0) or x.get("realisedPnl", 0) or 0) for x in filled)
            last = filled[-1] if filled else orders[-1]
            avg_exit = float(last.get("avgPrice", 0) or last.get("price", 0) or 0)
            log.info(f"  → BingX closed_pnl {symbol}: {len(filled)} ордеров, pnl={total_pnl:.4f}, exit={avg_exit} (попытка {attempt+1})")
            return {"closedPnl": str(total_pnl), "avgExitPrice": str(avg_exit)}
        except Exception as e:
            log.warning(f"BingX closed_pnl error ({symbol}, попытка {attempt+1}): {e}")
    return None

def fetch_funding_bingx(symbol, start_ms, end_ms):
    try:
        params = {"symbol": symbol, "incomeType": "FUNDING_FEE",
                  "startTime": str(int(start_ms)), "endTime": str(int(end_ms)), "limit": "100"}
        data = _bingx_request("GET", "/openApi/swap/v2/user/income", params)
        items = data.get("data", []) or []
        total = sum(float(x.get("income", 0) or x.get("amount", 0) or 0) for x in items)
        log.info(f"BingX fetch_funding {symbol}: {len(items)} записей, итого={total}")
        return total
    except Exception as e:
        log.warning(f"BingX funding error ({symbol}): {e}")
    return 0.0


# ═══════════════════════════════════════════
#  BingX position polling
# ═══════════════════════════════════════════

def _bingx_get_all_positions():
    try:
        data = _bingx_request("GET", "/openApi/swap/v2/user/positions")
        return data.get("data", []) or []
    except Exception as e:
        log.warning(f"BingX get_all_positions error: {e}")
    return []

def _bingx_poll_loop():
    log.info("[BingX] Запуск polling-потока (интервал 30 с)")
    while True:
        try:
            positions = _bingx_get_all_positions()
            current_symbols = set()

            for p in positions:
                symbol = p.get("symbol", "")
                pos_amt = abs(float(p.get("positionAmt", 0) or 0))
                if pos_amt == 0 or not symbol:
                    continue
                current_symbols.add(symbol)

                if symbol not in open_positions:
                    entry = float(p.get("entryPrice", 0) or 0)
                    margin = float(p.get("initialMargin", 0) or 0)
                    pos_val = float(p.get("positionValue", 0) or 0)
                    lev = float(p.get("leverage", 1) or 1)
                    if margin <= 0:
                        margin = pos_val / lev if lev else 0
                    ps = (p.get("positionSide", "") or "").upper()
                    raw_amt = float(p.get("positionAmt", 0) or 0)
                    if ps in ("LONG", "SHORT"):
                        side = "Buy" if ps == "LONG" else "Sell"
                    else:
                        side = "Buy" if raw_amt > 0 else "Sell"
                    direction = "Long" if side == "Buy" else "Short"
                    token = bingx_symbol_to_token(symbol)
                    ts_ms = int(time.time() * 1000)
                    log.info(f"[BingX ОТКРЫТО] {symbol} {direction} entry={entry} margin={margin:.2f}")
                    _write_open(symbol, token, direction, margin, entry,
                                str(ts_ms), str(ts_ms), side, pos_amt, exchange="BingX")
                else:
                    state = open_positions[symbol]
                    if state.get("exchange") != "BingX":
                        continue
                    unrealised = float(p.get("unrealizedProfit", 0) or 0)
                    pos_val = float(p.get("positionValue", 0) or 0)
                    if pos_val > 0:
                        state["pos_val"] = pos_val
                    entry = float(p.get("entryPrice", 0) or 0)
                    if entry:
                        state["entry"] = entry
                    amt = abs(float(p.get("positionAmt", 0) or 0))
                    if amt > 0:
                        state["size"] = amt
                    margin_now = float(p.get("initialMargin", 0) or 0)
                    if margin_now > 0 and state["margin"] > 0 and abs(margin_now - state["margin"]) / state["margin"] > 0.05:
                        log.info(f"[BingX МАРЖА] {symbol} изменилась: {state['margin']:.2f} → {margin_now:.2f}")
                        state["margin"] = margin_now
                        try:
                            ws1.update_cell(state["row1"], S1_MARGIN, round(margin_now, 2))
                            if state["row2"]:
                                ws2.update_cell(state["row2"], S2_SUM, round(margin_now, 2))
                            if state.get("row3"):
                                ws3.update_cell(state["row3"], S2_SUM, round(margin_now, 2))
                        except Exception as e:
                            log.warning(f"BingX margin update error ({symbol}): {e}")
                    _update_drawdown(symbol, unrealised)

            for symbol in list(open_positions):
                state = open_positions[symbol]
                if state.get("exchange") == "BingX" and symbol not in current_symbols:
                    log.info(f"[BingX ЗАКРЫТО] {symbol}")
                    _write_close(symbol, str(int(time.time() * 1000)))

        except Exception as e:
            log.warning(f"[BingX] poll error: {e}")

        time.sleep(30)


# ═══════════════════════════════════════════
#  Google Sheets
# ═══════════════════════════════════════════

def setup_analytics_checkboxes(sh, sheet2):
    try:
        sh.batch_update({
            "requests": [{
                "setDataValidation": {
                    "range": {
                        "sheetId": sheet2.id,
                        "startRowIndex": DATA2,
                        "endRowIndex": 2000,
                        "startColumnIndex": 1,
                        "endColumnIndex": 2,
                    },
                    "rule": {
                        "condition": {"type": "BOOLEAN"},
                        "strict": True,
                        "showCustomUi": True,
                    },
                }
            }]
        })
        log.info("Флажки в листе настроены")
    except Exception as e:
        log.warning(f"setup_analytics_checkboxes error: {e}")

def init_sheets():
    scopes = ["https://www.googleapis.com/auth/spreadsheets",
              "https://www.googleapis.com/auth/drive"]
    creds = Credentials.from_service_account_file(CREDS_FILE, scopes=scopes)
    gc = gspread.authorize(creds)
    sh = gc.open_by_key(SHEET_ID)

    try:
        sheet1 = sh.worksheet(SHEET_NAME)
    except gspread.WorksheetNotFound:
        sheet1 = sh.add_worksheet(title=SHEET_NAME, rows=2000, cols=19)
    sheet1.update(values=[HEADERS1], range_name="A1:S1")

    try:
        sheet2 = sh.worksheet(SHEET2_NAME)
    except gspread.WorksheetNotFound:
        sheet2 = sh.add_worksheet(title=SHEET2_NAME, rows=2000, cols=17)
    sheet2.update(values=[HEADERS2], range_name="A1:Q1")

    setup_analytics_checkboxes(sh, sheet2)

    try:
        sheet3 = sh.worksheet(SHEET3_NAME)
    except gspread.WorksheetNotFound:
        sheet3 = sh.add_worksheet(title=SHEET3_NAME, rows=2000, cols=17)
    sheet3.update(values=[HEADERS2], range_name="A1:Q1")
    setup_analytics_checkboxes(sh, sheet3)

    return sheet1, sheet2, sheet3

def restore_open_positions(sheet):
    result = {}
    try:
        records = sheet.get_all_values(value_render_option='UNFORMATTED_VALUE')
        tokens2      = ws2.col_values(S2_TOKEN)
        close_dates2 = ws2.col_values(S2_CLOSE_DT)
        tokens3      = ws3.col_values(S2_TOKEN) if ws3 else []
        close_dates3 = ws3.col_values(S2_CLOSE_DT) if ws3 else []
        for i, row in enumerate(records[DATA1-1:], start=DATA1):
            if len(row) < S1_DIR:
                continue
            if row[S1_STATUS-1] == "Открыто" and row[S1_TOKEN-1]:
                token  = row[S1_TOKEN-1]
                exchange = row[S1_EXCHANGE-1] if S1_EXCHANGE-1 < len(row) else ""
                if not str(exchange).strip():
                    exchange = "Bybit"
                if exchange == "BingX":
                    symbol = token + "-USDT"
                else:
                    symbol = token + "USDT"
                entry  = _row_float(row, S1_ENTRY-1)
                margin = _row_float(row, S1_MARGIN-1)
                open_ts_ms = 0
                open_dt_str = row[S1_OPEN_DT-1] if S1_OPEN_DT-1 < len(row) else ""
                if open_dt_str:
                    try:
                        if isinstance(open_dt_str, (int, float)):
                            open_ts_ms = int((float(open_dt_str) - 25569) * 86400 * 1000)
                        else:
                            dt = datetime.strptime(str(open_dt_str), "%d.%m.%Y %H:%M")
                            open_ts_ms = int(dt.replace(tzinfo=MSK).timestamp() * 1000)
                    except Exception as e:
                        log.warning(f"restore: не удалось распарсить дату '{open_dt_str}': {e}")
                saved_drawdown  = _row_float(row, S1_DRAWDOWN-1)
                raw_price_adv   = _row_float(row, S1_PRICE_ADV-1)
                price_adv_pct   = raw_price_adv / 100 if raw_price_adv > 1 else raw_price_adv
                r2 = _find_open_row2_cached(token, tokens2, close_dates2)
                r3 = _find_open_row2_cached(token, tokens3, close_dates3)
                if saved_drawdown != 0.0 and margin != 0.0:
                    saved_drawdown_pct = round(saved_drawdown / margin, 6)
                    try:
                        sheet.update_cell(i, S1_DRAWDOWN_PCT, saved_drawdown_pct)
                    except Exception as e2:
                        log.warning(f"restore drawdown_pct write error: {e2}")
                else:
                    saved_drawdown_pct = 0.0
                dir_val = row[S1_DIR-1] if S1_DIR-1 < len(row) else ""
                restored_side = "Buy" if dir_val == "Long" else "Sell"
                result[symbol] = {
                    "row1": i, "row2": r2, "row3": r3, "open_ts_ms": open_ts_ms, "margin": margin, "entry": entry,
                    "max_drawdown": saved_drawdown, "drawdown_written_ts": 0,
                    "price_adv_pct": price_adv_pct, "drawdown_pct": saved_drawdown_pct, "pos_val": 0.0,
                    "side": restored_side, "size": 0, "exchange": exchange,
                }
                log.info(f"[ВОССТАНОВЛЕНО] {symbol} ({exchange}) row1={i} row2={r2} row3={r3} drawdown={saved_drawdown:.2f} price_adv={price_adv_pct:.4f}")
    except Exception as e:
        log.warning(f"restore error: {e}")
    return result


# ═══════════════════════════════════════════
#  Shared helpers
# ═══════════════════════════════════════════

def next_num(sheet, data_start):
    vals = sheet.col_values(1)
    count = len([v for v in vals[data_start-1:] if str(v).strip()])
    return count + 1

def _find_open_row(sheet, token, open_status, data_start):
    try:
        statuses = sheet.col_values(2)
        tokens   = sheet.col_values(3)
        for i in range(data_start-1, max(len(statuses), len(tokens))):
            st  = statuses[i] if i < len(statuses) else ""
            tok = tokens[i]   if i < len(tokens)   else ""
            if tok == token and st == open_status:
                return i + 1
    except Exception:
        pass
    return None

def _find_open_row2(token):
    try:
        tokens      = ws2.col_values(S2_TOKEN)
        close_dates = ws2.col_values(S2_CLOSE_DT)
        return _find_open_row2_cached(token, tokens, close_dates)
    except Exception:
        pass
    return None

def _find_open_row3(token):
    try:
        tokens      = ws3.col_values(S2_TOKEN)
        close_dates = ws3.col_values(S2_CLOSE_DT)
        return _find_open_row2_cached(token, tokens, close_dates)
    except Exception:
        pass
    return None

def _find_open_row2_cached(token, tokens, close_dates):
    for i in range(DATA2-1, max(len(tokens), len(close_dates))):
        tok = tokens[i]      if i < len(tokens)      else ""
        cd  = close_dates[i] if i < len(close_dates) else ""
        if tok == token and not cd.strip():
            return i + 1
    return None


# ═══════════════════════════════════════════
#  Bybit WebSocket / ticker
# ═══════════════════════════════════════════

def _subscribe_ticker(symbol):
    global ws_public, ticker_subscribed
    if ws_public and symbol not in ticker_subscribed:
        try:
            ws_public.ticker_stream(symbol=symbol, callback=handle_ticker)
            ticker_subscribed.add(symbol)
            log.info(f"[ТИКЕР] Подписка на {symbol}")
        except Exception as e:
            log.warning(f"ticker subscribe error ({symbol}): {e}")

def handle_ticker(msg):
    data = msg.get("data", {})
    if not data:
        return
    symbol = data.get("symbol", "")
    if symbol not in open_positions:
        return
    mark = float(data.get("markPrice", 0) or 0)
    if not mark:
        return
    state = open_positions[symbol]
    side = state.get("side")
    sz = state.get("size", 0)
    entry = state.get("entry", 0)
    if not side or not sz or not entry:
        return
    if side == "Buy":
        unrealised = sz * (mark - entry)
    else:
        unrealised = sz * (entry - mark)
    pos_val = sz * mark
    if pos_val > 0:
        state["pos_val"] = pos_val
    _update_drawdown(symbol, unrealised)


# ═══════════════════════════════════════════
#  Drawdown tracking (shared)
# ═══════════════════════════════════════════

def _update_drawdown(symbol, unrealised):
    if symbol not in open_positions:
        return
    state = open_positions[symbol]
    now = time.time()

    if unrealised < state["max_drawdown"]:
        state["max_drawdown"] = unrealised
        pv = state["pos_val"]
        if pv:
            state["price_adv_pct"] = round(-unrealised / pv, 6)
        if state["margin"]:
            state["drawdown_pct"] = round(unrealised / state["margin"], 6)

    if state["max_drawdown"] >= 0 or now - state["drawdown_written_ts"] < 15 * 60:
        return

    pct = state.get("drawdown_pct", 0)
    adv = state["price_adv_pct"]
    r1, r2, r3 = state["row1"], state["row2"], state.get("row3")
    dd = state["max_drawdown"]
    try:
        ws1.update([[round(dd, 2), pct, adv]], range_name=f"P{r1}:R{r1}", value_input_option="USER_ENTERED")
        if r2:
            ws2.update([[round(dd, 2), pct, adv]], range_name=f"N{r2}:P{r2}", value_input_option="USER_ENTERED")
        if r3:
            ws3.update([[round(dd, 2), pct, adv]], range_name=f"N{r3}:P{r3}", value_input_option="USER_ENTERED")
        state["drawdown_written_ts"] = now
        log.info(f"[ПРОСАДКА] {symbol} drawdown={dd:.2f} ({pct:.4f} позиция, {adv:.4f} цена) → таблица")
    except Exception as e:
        log.warning(f"drawdown write error ({symbol}): {e}")


# ═══════════════════════════════════════════
#  Write open / close (shared)
# ═══════════════════════════════════════════

def _write_open(symbol, token, direction, margin, entry, created, updated, side="", size=0, exchange="Bybit"):
    global open_positions, ws1, ws2, ws3
    ts_int = safe_ts(created or updated)

    # — Лист 1 (A–S, 19 столбцов) —
    num1 = next_num(ws1, DATA1)
    ws1.insert_rows([[''] * 19], row=DATA1)
    for sym in open_positions:
        open_positions[sym]["row1"] += 1
    ws1.update(values=[[
        num1, "Открыто", token, fmt_dt(ts_int), round(margin, 2),
        "","","","","","","", entry, "", direction, "","","", exchange,
    ]], range_name=f"A{DATA1}:S{DATA1}", value_input_option="USER_ENTERED")

    # — Лист 2 (A–Q, 17 столбцов) —
    num2 = next_num(ws2, DATA2)
    ws2.insert_rows([[''] * 17], row=DATA2)
    for sym in open_positions:
        if open_positions[sym]["row2"]:
            open_positions[sym]["row2"] += 1
    ws2.update(values=[[
        num2, False, token, fmt_date(ts_int), round(margin, 2),
        "","","","","","","", day_of_week(ts_int), "","","", exchange,
    ]], range_name=f"A{DATA2}:Q{DATA2}", value_input_option="USER_ENTERED")

    # — Лист 3 (Общая аналитика, A–Q) —
    num3 = next_num(ws3, DATA2)
    ws3.insert_rows([[''] * 17], row=DATA2)
    for sym in open_positions:
        if open_positions[sym].get("row3"):
            open_positions[sym]["row3"] += 1
    ws3.update(values=[[
        num3, False, token, fmt_date(ts_int), round(margin, 2),
        "","","","","","","", day_of_week(ts_int), "","","", exchange,
    ]], range_name=f"A{DATA2}:Q{DATA2}", value_input_option="USER_ENTERED")

    open_positions[symbol] = {
        "row1": DATA1, "row2": DATA2, "row3": DATA2,
        "open_ts_ms": ts_int, "margin": margin, "entry": entry,
        "max_drawdown": 0.0, "drawdown_written_ts": 0,
        "price_adv_pct": 0.0, "drawdown_pct": 0.0, "pos_val": 0.0,
        "side": side, "size": size, "exchange": exchange,
    }
    if exchange == "Bybit":
        _subscribe_ticker(symbol)
    log.info(f"  → Записано ({exchange}): №{num1} (Лист1 row{DATA1}) | №{num2}/{num3} (Лист2/3 row{DATA2})")

def _write_close(symbol, close_updated_ms):
    global open_positions, ws1, ws2
    state        = open_positions.pop(symbol)
    row1         = state["row1"]
    row2         = state["row2"]
    row3         = state.get("row3")
    open_ts_ms   = state["open_ts_ms"]
    margin       = state["margin"]
    max_drawdown = state.get("max_drawdown", 0.0)
    price_adv_pct = state.get("price_adv_pct", 0.0)
    exchange     = state.get("exchange", "Bybit")
    close_ts_ms  = safe_ts(close_updated_ms, fallback_now=False) or int(time.time()*1000)

    if exchange == "BingX":
        closed  = fetch_closed_pnl_bingx(symbol, open_ts_ms)
        funding = fetch_funding_bingx(symbol, open_ts_ms, close_ts_ms) if open_ts_ms else 0.0
    else:
        closed  = fetch_closed_pnl(symbol, open_ts_ms)
        funding = fetch_funding(symbol, open_ts_ms, close_ts_ms) if open_ts_ms else 0.0

    exit_price = float(closed.get("avgExitPrice", 0) or 0) if closed else 0
    realised   = float(closed.get("closedPnl", 0) or 0)    if closed else 0

    if closed and exchange == "Bybit":
        pos_margin = float(closed.get("positionMargin", 0) or 0)
        log.info(f"  → positionMargin из REST (не используется): {pos_margin:.2f}, margin в расчёте: {margin:.2f}")

    log.info(f"  → open_ts_ms={open_ts_ms} ({fmt_dt(open_ts_ms) if open_ts_ms else 'N/A'}), close={fmt_dt(close_ts_ms)}")
    net_pnl    = realised
    result     = margin + net_pnl
    pnl_pct    = (net_pnl / margin * 100) if margin else 0
    days       = int((close_ts_ms - open_ts_ms) / 1000 / 86400) if open_ts_ms else 0
    funding_display = -funding
    rate       = get_usd_rub()

    drawdown_pct = round(max_drawdown / margin, 6) if margin else 0

    # — Лист 1 (F–S) —
    ws1.update(values=[[
        fmt_dt(close_ts_ms), round(result, 2), round(net_pnl, 2),
        round(pnl_pct / 100, 6), days, round(net_pnl * rate, 2), round(funding_display, 2),
        state["entry"], exit_price,
        "Long" if state.get("side") == "Buy" else "Short",
        round(max_drawdown, 2), drawdown_pct, price_adv_pct, exchange,
    ]], range_name=f"F{row1}:S{row1}", value_input_option="USER_ENTERED")
    ws1.update_cell(row1, S1_STATUS, "Закрыто")

    # — Лист 2 (F–Q) —
    if row2:
        ws2.update(values=[[
            fmt_date(close_ts_ms),
            f"=E{row2}+H{row2}",
            round(net_pnl, 2),
            f"=G{row2}/E{row2}-1",
            f"=F{row2}-D{row2}",
            f'=H{row2}*GOOGLEFINANCE("CURRENCY:USDRUB")',
            round(funding_display, 2),
            day_of_week(open_ts_ms),
            round(max_drawdown, 2), drawdown_pct, price_adv_pct, exchange,
        ]], range_name=f"F{row2}:Q{row2}", value_input_option="USER_ENTERED")

    # — Лист 3 (Общая аналитика, F–Q) —
    if row3:
        ws3.update(values=[[
            fmt_date(close_ts_ms),
            f"=E{row3}+H{row3}",
            round(net_pnl, 2),
            f"=G{row3}/E{row3}-1",
            f"=F{row3}-D{row3}",
            f'=H{row3}*GOOGLEFINANCE("CURRENCY:USDRUB")',
            round(funding_display, 2),
            day_of_week(open_ts_ms),
            round(max_drawdown, 2), drawdown_pct, price_adv_pct, exchange,
        ]], range_name=f"F{row3}:Q{row3}", value_input_option="USER_ENTERED")

    log.info(f"  → Закрыто ({exchange}) row1={row1} row2={row2} row3={row3} pnl=${net_pnl:.2f} ({pnl_pct:.2f}%) drawdown={max_drawdown:.2f}")


# ═══════════════════════════════════════════
#  Bybit position handler
# ═══════════════════════════════════════════

def handle_position(msg):
    global open_positions, ws1, ws2, http_session
    msg_type = msg.get("type", "delta")

    for pos in msg.get("data", []):
        symbol    = pos.get("symbol", "")
        size      = float(pos.get("size", 0) or 0)
        side      = pos.get("side", "")
        entry     = float(pos.get("entryPrice", 0) or 0)
        lev       = float(pos.get("leverage", 1) or 1)
        pos_val   = float(pos.get("positionValue", 0) or 0)
        created   = pos.get("createdTime","") or pos.get("updatedTime","")
        updated   = pos.get("updatedTime","") or created
        token     = symbol_to_token(symbol)
        direction = "Long" if side == "Buy" else "Short"
        pos_im    = float(pos.get("positionIM", 0) or 0)
        margin    = pos_im if pos_im > 0 else (pos_val / lev if lev else 0)

        if msg_type == "snapshot":
            if size > 0 and symbol not in open_positions:
                rest_margin = fetch_position_margin(symbol)
                if rest_margin:
                    log.info(f"  → [SNAPSHOT] Маржа из REST: {rest_margin:.2f} (WS было: {margin:.2f})")
                    margin = rest_margin
                r1 = _find_open_row(ws1, token, "Открыто", DATA1)
                r2 = _find_open_row2(token)
                r3 = _find_open_row3(token)
                if r1:
                    try:
                        row_data = ws1.row_values(r1)
                        saved_dd = _row_float(row_data, S1_DRAWDOWN - 1)
                        raw_pa   = _row_float(row_data, S1_PRICE_ADV - 1)
                        saved_pa = raw_pa / 100 if raw_pa > 1 else raw_pa
                        raw_dp   = _row_float(row_data, S1_DRAWDOWN_PCT - 1)
                        saved_dp = raw_dp / 100 if abs(raw_dp) > 1 else raw_dp
                        if saved_dp == 0.0 and saved_dd != 0.0 and margin != 0.0:
                            saved_dp = round(saved_dd / margin, 6)
                            ws1.update_cell(r1, S1_DRAWDOWN_PCT, saved_dp)
                            log.info(f"[SNAPSHOT] Исправлен drawdown_pct {symbol}: {saved_dp:.4f}")
                    except Exception as e:
                        log.warning(f"[SNAPSHOT] не удалось прочитать MAE из таблицы: {e}")
                        saved_dd = saved_pa = saved_dp = 0.0
                    snap_open_ts = 0
                    try:
                        open_dt_val = row_data[S1_OPEN_DT - 1] if S1_OPEN_DT - 1 < len(row_data) else ""
                        if open_dt_val:
                            if isinstance(open_dt_val, (int, float)):
                                snap_open_ts = int((float(open_dt_val) - 25569) * 86400 * 1000)
                            else:
                                dt = datetime.strptime(str(open_dt_val), "%d.%m.%Y %H:%M")
                                snap_open_ts = int(dt.replace(tzinfo=MSK).timestamp() * 1000)
                    except Exception as e:
                        log.warning(f"[SNAPSHOT] не удалось распарсить дату: {e}")
                    if not snap_open_ts:
                        snap_open_ts = safe_ts(created or updated)
                    open_positions[symbol] = {
                        "row1": r1, "row2": r2, "row3": r3, "open_ts_ms": snap_open_ts, "margin": margin, "entry": entry,
                        "max_drawdown": saved_dd, "drawdown_written_ts": 0,
                        "price_adv_pct": saved_pa, "drawdown_pct": saved_dp, "pos_val": pos_val,
                        "side": side, "size": size, "exchange": "Bybit",
                    }
                    ws1.update_cell(r1, S1_MARGIN, round(margin, 2))
                    if r2:
                        ws2.update_cell(r2, S2_SUM, round(margin, 2))
                    if r3:
                        ws3.update_cell(r3, S2_SUM, round(margin, 2))
                    _subscribe_ticker(symbol)
                    log.info(f"[SNAPSHOT] {symbol} row1={r1} row2={r2} row3={r3} margin={margin:.2f} drawdown={saved_dd}")
                else:
                    _write_open(symbol, token, direction, margin, entry, created, updated, side, size, exchange="Bybit")
            elif size > 0 and symbol in open_positions:
                if side:
                    open_positions[symbol]["side"] = side
                if size > 0:
                    open_positions[symbol]["size"] = size
                _subscribe_ticker(symbol)
            continue

        if size > 0 and symbol not in open_positions:
            log.info(f"[ОТКРЫТО] {symbol} {direction} entry={entry}")
            rest_margin = fetch_position_margin(symbol)
            if rest_margin:
                log.info(f"  → Маржа из REST: {rest_margin:.2f} (WS было: {margin:.2f})")
                margin = rest_margin
            _write_open(symbol, token, direction, margin, entry, created, updated, side, size, exchange="Bybit")
        elif size == 0 and symbol in open_positions:
            log.info(f"[ЗАКРЫТО] {symbol}")
            _write_close(symbol, updated)
        elif size > 0 and symbol in open_positions:
            state = open_positions[symbol]
            if entry:
                state["entry"] = entry
            if side:
                state["side"] = side
            if size > 0:
                state["size"] = size
            unrealised = float(pos.get("unrealisedPnl", 0) or 0)

            if pos_val > 0 and pos_val != state["pos_val"]:
                state["pos_val"] = pos_val

            if pos_im > 0 and state["margin"] > 0 and abs(pos_im - state["margin"]) / state["margin"] > 0.05:
                log.info(f"[МАРЖА] {symbol} изменилась: {state['margin']:.2f} → {pos_im:.2f}")
                state["margin"] = pos_im
                try:
                    ws1.update_cell(state["row1"], S1_MARGIN, round(pos_im, 2))
                    if state["row2"]:
                        ws2.update_cell(state["row2"], S2_SUM, round(pos_im, 2))
                    if state.get("row3"):
                        ws3.update_cell(state["row3"], S2_SUM, round(pos_im, 2))
                except Exception as e:
                    log.warning(f"margin update error ({symbol}): {e}")
            elif not state["margin"]:
                fetched = fetch_position_margin(symbol)
                if fetched:
                    state["margin"] = fetched
                    log.info(f"[МАРЖА] {symbol} получена из REST: {fetched:.2f}")
                    try:
                        ws1.update_cell(state["row1"], S1_MARGIN, round(fetched, 2))
                        if state["row2"]:
                            ws2.update_cell(state["row2"], S2_SUM, round(fetched, 2))
                        if state.get("row3"):
                            ws3.update_cell(state["row3"], S2_SUM, round(fetched, 2))
                    except Exception as e:
                        log.warning(f"margin write error ({symbol}): {e}")

            _update_drawdown(symbol, unrealised)


# ═══════════════════════════════════════════
#  Main
# ═══════════════════════════════════════════

def main():
    global ws1, ws2, ws3, http_session, ws_public
    log.info("="*50)
    log.info("Exchange Reports → Google Sheets | старт")
    log.info("="*50)

    ws1, ws2, ws3 = init_sheets()
    open_positions.update(restore_open_positions(ws1))

    # ── Bybit ──
    http_session = HTTP(testnet=BYBIT_TESTNET, api_key=BYBIT_API_KEY, api_secret=BYBIT_API_SECRET)

    ws_public = WebSocket(testnet=BYBIT_TESTNET, channel_type="linear")
    for sym in list(open_positions):
        if open_positions[sym].get("exchange", "Bybit") == "Bybit":
            _subscribe_ticker(sym)

    ws = WebSocket(testnet=BYBIT_TESTNET, channel_type="private", api_key=BYBIT_API_KEY, api_secret=BYBIT_API_SECRET)
    ws.position_stream(callback=handle_position)
    log.info("[Bybit] WebSocket подключён")

    # ── BingX ──
    if BINGX_API_KEY and BINGX_API_SECRET:
        t = threading.Thread(target=_bingx_poll_loop, daemon=True)
        t.start()
        log.info("[BingX] Polling-поток запущен")
    else:
        log.info("[BingX] API ключи не заданы — пропуск")

    log.info("Слушаем сделки... (Ctrl+C для остановки)")
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        log.info("Остановлено.")

if __name__ == "__main__":
    main()
