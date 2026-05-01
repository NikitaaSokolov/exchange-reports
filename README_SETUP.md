# Bybit Futures → Google Sheets — Инструкция по настройке

## Что делает скрипт

Подключается к Bybit через WebSocket и в реальном времени:
- При **открытии** фьючерсной позиции → добавляет строку со статусом «Открыто»
- При **закрытии** позиции → обновляет строку: P&L, цена выхода, фандинг, рубли (по курсу ЦБ РФ)

---

## Шаг 1 — Python и зависимости

```bash
pip install -r requirements.txt
```

---

## Шаг 2 — Bybit API ключи

1. Войдите в [bybit.com](https://bybit.com) → **Аккаунт** → **API Management** → **Create New Key**
2. Тип ключа: **System-generated API Keys**
3. Разрешения (минимальный набор):
   - ✅ **Read-Only** — Positions
   - ✅ **Read-Only** — Trade (для истории сделок и фандинга)
4. IP Whitelist — опционально (рекомендуется для безопасности)
5. Скопируйте **API Key** и **API Secret**

---

## Шаг 3 — Google Service Account

### 3.1 Создание проекта и сервисного аккаунта

1. Откройте [console.cloud.google.com](https://console.cloud.google.com)
2. Создайте новый проект (или выберите существующий)
3. Включите API:
   - В поиске найдите **Google Sheets API** → Включить
   - В поиске найдите **Google Drive API** → Включить
4. Перейдите в **IAM & Admin** → **Service Accounts** → **Create Service Account**
   - Имя: например `bybit-sheets-bot`
   - Роль: **Editor** (или **Owner**)
5. После создания → нажмите на аккаунт → **Keys** → **Add Key** → **JSON**
6. Скачайте JSON-файл и переименуйте его в `service_account.json`
7. Поместите `service_account.json` рядом с `main.py`

### 3.2 Доступ к таблице

1. Создайте новую Google Таблицу
2. Нажмите **Поделиться** (Share)
3. Вставьте **email сервисного аккаунта** (вида `name@project.iam.gserviceaccount.com` — берётся из JSON-файла, поле `client_email`)
4. Дайте роль **Редактор**
5. Скопируйте **ID таблицы** из URL:
   ```
   https://docs.google.com/spreadsheets/d/  ←ВОТ_ЭТОТ_ID→  /edit
   ```

---

## Шаг 4 — Настройка .env

Скопируйте `.env.example` → `.env` и заполните:

```bash
cp .env.example .env
```

```env
BYBIT_API_KEY=ваш_ключ
BYBIT_API_SECRET=ваш_секрет
BYBIT_TESTNET=false

GOOGLE_SHEET_ID=id_вашей_таблицы
GOOGLE_SHEET_NAME=Сделки
GOOGLE_CREDS_FILE=service_account.json
```

---

## Шаг 5 — Запуск

```bash
python main.py
```

Скрипт запустится и начнёт слушать сделки. Лог пишется в консоль и в файл `trades.log`.

---

## Структура таблицы

| № | Состояние | Токен | Дата начала | Маржа | Дата окончания | Итог | Профит $ | P&L % | Дни | Рубли | Фандинг | Цена входа | Цена выхода | Направление |
|---|-----------|-------|-------------|-------|----------------|------|----------|-------|-----|-------|---------|-----------|------------|-------------|
| 1 | Закрыто | BTC | 01.03.2026 10:00 | $100.00 | 01.03.2026 18:00 | $115.00 | $15.00 | 15.00% | 0 | 1 350,00 ₽ | $0.50 | 85000 | 87500 | Long |

---

## Автозапуск (macOS — launchd)

Чтобы скрипт запускался автоматически при старте системы:

1. Создайте файл `~/Library/LaunchAgents/bybit.sheets.plist`:

```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>bybit.sheets</string>
    <key>ProgramArguments</key>
    <array>
        <string>/usr/bin/python3</string>
        <string>/path/to/exchange-reports/main.py</string>
    </array>
    <key>WorkingDirectory</key>
    <string>/path/to/exchange-reports</string>
    <key>RunAtLoad</key>
    <true/>
    <key>KeepAlive</key>
    <true/>
    <key>StandardOutPath</key>
    <string>/path/to/exchange-reports/trades.log</string>
    <key>StandardErrorPath</key>
    <string>/path/to/exchange-reports/trades.log</string>
</dict>
</plist>
```

2. Загрузите агент:
```bash
launchctl load ~/Library/LaunchAgents/bybit.sheets.plist
```

---

## Безопасность

- `.env` и `service_account.json` **никогда не передаются** куда-либо — они читаются только локальным скриптом
- Добавьте в `.gitignore`: `.env`, `service_account.json`, `trades.log`
- Bybit API-ключи достаточно создать **только с правами на чтение** (Read-Only)
