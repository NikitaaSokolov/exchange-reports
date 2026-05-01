#!/usr/bin/env python3
"""Одноразовый скрипт: обновляет маржу для всех открытых позиций в таблице."""
import os, time
from dotenv import load_dotenv
import gspread
from google.oauth2.service_account import Credentials
from pybit.unified_trading import HTTP

load_dotenv()

BYBIT_API_KEY    = os.getenv("BYBIT_API_KEY")
BYBIT_API_SECRET = os.getenv("BYBIT_API_SECRET")
BYBIT_TESTNET    = os.getenv("BYBIT_TESTNET", "false").lower() == "true"
SHEET_ID         = os.getenv("GOOGLE_SHEET_ID")
SHEET_NAME       = os.getenv("GOOGLE_SHEET_NAME", "Сделки")
SHEET2_NAME      = "Аналитика"
CREDS_FILE       = os.getenv("GOOGLE_CREDS_FILE", "service_account.json")

S1_STATUS=2; S1_TOKEN=3; S1_MARGIN=5
S2_STATUS=2; S2_TOKEN=3; S2_SUM=5
DATA1=2; DATA2=4

def get_margin_from_rest(http, symbol):
    try:
        time.sleep(0.3)
        res = http.get_positions(category="linear", symbol=symbol)
        items = res.get("result", {}).get("list", [])
        if items:
            p = items[0]
            pos_im  = float(p.get("positionIM", 0) or 0)
            pos_val = float(p.get("positionValue", 0) or 0)
            lev     = float(p.get("leverage", 0) or 0)
            margin  = pos_im if pos_im > 0 else (pos_val / lev if lev else 0)
            size    = float(p.get("size", 0) or 0)
            print(f"  {symbol}: size={size}, positionIM={pos_im}, positionValue={pos_val}, leverage={lev} → margin={margin:.2f}")
            return margin if size > 0 and margin > 0 else None
    except Exception as e:
        print(f"  ОШИБКА get_positions {symbol}: {e}")
    return None

def main():
    scopes = ["https://www.googleapis.com/auth/spreadsheets"]
    creds = Credentials.from_service_account_file(CREDS_FILE, scopes=scopes)
    gc = gspread.authorize(creds)
    sh = gc.open_by_key(SHEET_ID)
    sheet1 = sh.worksheet(SHEET_NAME)
    sheet2 = sh.worksheet(SHEET2_NAME)

    http = HTTP(testnet=BYBIT_TESTNET, api_key=BYBIT_API_KEY, api_secret=BYBIT_API_SECRET)

    # Читаем лист 1: ищем строки со статусом "Открыто"
    rows1 = sheet1.get_all_values()
    open_rows = []
    for i, row in enumerate(rows1[DATA1-1:], start=DATA1):
        if len(row) >= S1_TOKEN and row[S1_STATUS-1] == "Открыто" and row[S1_TOKEN-1]:
            open_rows.append((i, row[S1_TOKEN-1]))

    if not open_rows:
        print("Нет открытых позиций в листе.")
        return

    print(f"Найдено открытых позиций: {len(open_rows)}")

    # Читаем лист 2 для сопоставления по токену
    rows2 = sheet2.get_all_values()

    for row1_idx, token in open_rows:
        symbol = token + "USDT"
        print(f"\n{token} (строка {row1_idx} в Сделках):")
        old_margin = rows1[row1_idx-1][S1_MARGIN-1] if len(rows1[row1_idx-1]) >= S1_MARGIN else "?"
        print(f"  Текущая маржа в таблице: {old_margin}")

        new_margin = get_margin_from_rest(http, symbol)
        if new_margin is None:
            print(f"  Позиция не найдена на Bybit или маржа = 0, пропускаем.")
            continue

        # Обновляем лист 1
        sheet1.update_cell(row1_idx, S1_MARGIN, round(new_margin, 2))
        print(f"  ✓ Лист 'Сделки' строка {row1_idx}: {old_margin} → {new_margin:.2f}")

        # Ищем соответствующую строку в листе 2 (первая "Открыто"/TRUE с таким токеном)
        for j, row2 in enumerate(rows2[DATA2-1:], start=DATA2):
            if len(row2) >= S2_TOKEN and row2[S2_TOKEN-1] == token:
                st2 = row2[S2_STATUS-1] if len(row2) >= S2_STATUS else ""
                if st2 in ("TRUE", "FALSE", ""):  # строки без статуса "Закрыто"
                    old2 = row2[S2_SUM-1] if len(row2) >= S2_SUM else "?"
                    sheet2.update_cell(j, S2_SUM, round(new_margin, 2))
                    print(f"  ✓ Лист 'Аналитика' строка {j}: {old2} → {new_margin:.2f}")
                    break

    print("\nГотово.")

if __name__ == "__main__":
    main()
