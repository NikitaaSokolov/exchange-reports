# Bybit → Google Sheets через Pipedream
## Пошаговая инструкция для новичков

---

## Что нам нужно сделать (общая картина)

```
Pipedream (каждые 5 минут)
        │
        ▼
  Bybit API → запрашиваем список закрытых сделок
        │
        ▼
  ЦБ РФ API → получаем курс USD/RUB
        │
        ▼
  Google Sheets → добавляем новые строки
```

---

## ЧАСТЬ 1 — Подготовка Bybit API ключей

### 1.1 Создаём ключ на Bybit

1. Войдите на [bybit.com](https://bybit.com)
2. Нажмите на иконку аккаунта (правый верхний угол) → **API**
3. Нажмите **Создать новый ключ**
4. Выберите **Системный API ключ** (System-generated)
5. Назовите его, например: `google-sheets`
6. В разрешениях оставьте только:
   - ✅ **Только чтение** в разделе "Позиции и ордера"
7. Нажмите **Отправить** → введите код из приложения 2FA
8. **СОХРАНИТЕ** `API Key` и `API Secret` — secret показывается только один раз!

---

## ЧАСТЬ 2 — Подготовка Google Таблицы

### 2.1 Создаём таблицу

1. Откройте [sheets.google.com](https://sheets.google.com)
2. Нажмите **+** (создать новую таблицу)
3. Назовите её, например: `Bybit Trades`
4. Переименуйте Лист1 в `Сделки` (двойной клик по вкладке внизу)
5. В первой строке введите заголовки (по одному в каждую ячейку):

```
A1: №
B1: Состояние
C1: Токен
D1: Дата/время начала
E1: Сумма (маржа)
F1: Дата/время окончания
G1: Итог сделки
H1: Профит $
I1: P&L %
J1: Дни
K1: Сумма в рублях
L1: Фандинг
M1: Цена входа
N1: Цена выхода
O1: Направление
```

### 2.2 Копируем ID таблицы

Из адресной строки браузера скопируйте ID (между `/d/` и `/edit`):
```
https://docs.google.com/spreadsheets/d/  →ЭТОТ_ID←  /edit#gid=0
```

---

## ЧАСТЬ 3 — Настройка Pipedream

### 3.1 Регистрация

1. Перейдите на [pipedream.com](https://pipedream.com)
2. Нажмите **Sign Up** → войдите через Google (тот же аккаунт, что и Sheets)
3. Бесплатный план дает 10,000 запусков в месяц — нам хватит с запасом

### 3.2 Создаём новый воркфлоу

1. На главной странице нажмите **+ New Workflow**
2. Назовите: `Bybit Futures Tracker`
3. Нажмите **Create**

---

## ЧАСТЬ 4 — Настройка триггера (расписание)

1. Нажмите на блок **Trigger**
2. Выберите **Schedule**
3. Нажмите **Every N minutes** → поставьте **5**
4. Нажмите **Save and continue**

> Воркфлоу будет проверять новые сделки каждые 5 минут.

---

## ЧАСТЬ 5 — Переменные окружения (ваши ключи)

Сначала сохраним ключи безопасно — они не будут видны в коде.

1. В левом меню Pipedream нажмите **Environment Variables** (или иконка замка)
2. Добавьте три переменные, нажимая **+ Add Variable** для каждой:

| Имя переменной | Значение |
|---|---|
| `BYBIT_API_KEY` | ваш API Key с Bybit |
| `BYBIT_API_SECRET` | ваш API Secret с Bybit |
| `GOOGLE_SHEET_ID` | ID вашей Google Таблицы |

---

## ЧАСТЬ 6 — Шаг 1: Получаем сделки с Bybit

1. В воркфлоу нажмите **+ Add Step** → **Run Node.js code**
2. Назовите шаг: `fetch_bybit_trades`
3. Удалите весь код в поле и вставьте следующий:

```javascript
import crypto from 'crypto';

export default defineComponent({
  async run({ steps, $ }) {
    const apiKey    = process.env.BYBIT_API_KEY;
    const apiSecret = process.env.BYBIT_API_SECRET;

    // Получаем время последней обработанной сделки из хранилища
    const lastProcessed = await $.store.get("last_processed_time") || 0;

    const timestamp   = Date.now().toString();
    const recvWindow  = "5000";
    const queryString = "category=linear&limit=50";

    // Подпись для Bybit API
    const sign = crypto
      .createHmac("sha256", apiSecret)
      .update(timestamp + apiKey + recvWindow + queryString)
      .digest("hex");

    // Запрос закрытых позиций
    const response = await fetch(
      `https://api.bybit.com/v5/position/closed-pnl?${queryString}`,
      {
        headers: {
          "X-BAPI-API-KEY":      apiKey,
          "X-BAPI-SIGN":         sign,
          "X-BAPI-SIGN-TYPE":    "2",
          "X-BAPI-TIMESTAMP":    timestamp,
          "X-BAPI-RECV-WINDOW":  recvWindow,
        },
      }
    );

    const data = await response.json();

    if (data.retCode !== 0) {
      throw new Error(`Bybit API ошибка: ${data.retMsg}`);
    }

    // Фильтруем только новые сделки (позже lastProcessed)
    const allTrades = data.result?.list || [];
    const newTrades = allTrades.filter(
      (t) => parseInt(t.updatedTime) > lastProcessed
    );

    // Если есть новые — обновляем время последней обработки
    if (newTrades.length > 0) {
      const maxTime = Math.max(...newTrades.map((t) => parseInt(t.updatedTime)));
      await $.store.set("last_processed_time", maxTime);
    }

    console.log(`Всего сделок: ${allTrades.length}, новых: ${newTrades.length}`);
    return newTrades;
  },
});
```

4. Нажмите **Test** — должен выполниться без ошибок (вернёт массив сделок)

---

## ЧАСТЬ 7 — Шаг 2: Курс ЦБ РФ и формирование строк

1. Нажмите **+ Add Step** → **Run Node.js code**
2. Назовите: `prepare_rows`
3. Вставьте код:

```javascript
export default defineComponent({
  async run({ steps, $ }) {
    const trades = steps.fetch_bybit_trades.$return_value;

    if (!trades || trades.length === 0) {
      console.log("Новых сделок нет");
      return [];
    }

    // Получаем курс USD/RUB с ЦБ РФ
    let usdRub = 90;
    try {
      const rateResp = await fetch("https://www.cbr-xml-daily.ru/daily_json.js");
      const rateData = await rateResp.json();
      usdRub = rateData.Valute.USD.Value;
      console.log(`Курс USD/RUB: ${usdRub}`);
    } catch (e) {
      console.warn("ЦБ РФ недоступен, используем 90");
    }

    // Формируем строки для Google Sheets
    const rows = trades.map((t) => {
      const symbol    = t.symbol || "";
      const token     = symbol.replace("USDT", "").replace("PERP", "");
      const side      = t.side || "";
      const direction = side === "Buy" ? "Long" : "Short";

      const openTs  = parseInt(t.createdTime  || t.updatedTime);
      const closeTs = parseInt(t.updatedTime);

      const formatDate = (ts) => {
        const d = new Date(ts);
        return d.toLocaleString("ru-RU", {
          day:    "2-digit", month: "2-digit", year: "numeric",
          hour:   "2-digit", minute: "2-digit",
          timeZone: "Europe/Moscow",
        });
      };

      const openDt  = formatDate(openTs);
      const closeDt = formatDate(closeTs);

      const qty       = parseFloat(t.qty       || 0);
      const avgEntry  = parseFloat(t.avgEntryPrice || 0);
      const avgExit   = parseFloat(t.avgExitPrice  || 0);
      const leverage  = parseFloat(t.leverage || 1);
      const closedPnl = parseFloat(t.closedPnl || 0);
      const cumFee    = parseFloat(t.cumEntryValue || 0);  // реальный фандинг берём ниже

      // Маржа = стоимость позиции / плечо
      const positionValue = qty * avgEntry;
      const margin        = positionValue / leverage;

      // Итог = маржа + P&L
      const result  = margin + closedPnl;
      const pnlPct  = margin > 0 ? (closedPnl / margin) * 100 : 0;

      // Дни
      const daysDiff = Math.floor((closeTs - openTs) / 86400000);

      // Рубли (прибыль в рублях)
      const rubAmount = closedPnl * usdRub;

      return [
        "",                           // № — автонумерация в шаге записи
        "Закрыто",                    // Состояние
        token,                        // Токен
        openDt,                       // Дата начала
        `$${margin.toFixed(2)}`,      // Маржа
        closeDt,                      // Дата окончания
        `$${result.toFixed(2)}`,      // Итог
        `$${closedPnl.toFixed(2)}`,   // Профит $
        `${pnlPct.toFixed(2)}%`,      // P&L %
        daysDiff,                     // Дни
        `${rubAmount.toFixed(2)} ₽`,  // Рубли
        `$0.00`,                      // Фандинг (упрощённо — Bybit REST не даёт в этом эндпоинте)
        avgEntry,                     // Цена входа
        avgExit,                      // Цена выхода
        direction,                    // Направление
      ];
    });

    console.log(`Подготовлено строк: ${rows.length}`);
    return rows;
  },
});
```

4. Нажмите **Test**

---

## ЧАСТЬ 8 — Шаг 3: Пишем в Google Sheets

### 8.1 Подключаем Google аккаунт

1. Нажмите **+ Add Step** → в поиске введите `Google Sheets`
2. Выберите действие **Add Multiple Rows**
3. Нажмите **Connect** рядом с Google Sheets account
4. Откроется окно авторизации Google → выберите ваш аккаунт → разрешите доступ
5. Аккаунт появится в списке

### 8.2 Настраиваем запись

В настройках шага:

- **Spreadsheet** → нажмите и выберите вашу таблицу `Bybit Trades`
  (или вставьте ID вручную из переменной: `{{process.env.GOOGLE_SHEET_ID}}`)
- **Sheet Name** → `Сделки`
- **Rows** → нажмите на поле, выберите **Expression** и вставьте:
  ```
  {{steps.prepare_rows.$return_value}}
  ```

4. Нажмите **Test**

---

## ЧАСТЬ 9 — Нумерация строк (опционально)

Если хотите автоматическую нумерацию в столбце А, добавьте формулу прямо в Google Sheets:

В ячейку `A2` вставьте:
```
=IF(B2="","",ROW()-1)
```
И протяните вниз на 1000 строк.

---

## ЧАСТЬ 10 — Активация воркфлоу

1. В правом верхнем углу нажмите **Deploy**
2. Статус изменится на **Active**
3. Воркфлоу запустится автоматически через 5 минут

### Проверка запуска

- Нажмите **Runs** в верхнем меню — видите историю запусков
- Каждый зелёный запуск = успех
- Красный = ошибка (нажмите → смотрите лог)

---

## Итог: что вы настроили

```
Каждые 5 минут:
  1. Pipedream → Bybit API (ваши ключи хранятся в Pipedream, не в таблице)
  2. Берём только НОВЫЕ закрытые сделки (не дублируем уже записанные)
  3. Получаем курс USD/RUB с ЦБ РФ
  4. Записываем строки в Google Sheets
```

---

## Частые вопросы

**Почему нет открытых позиций?**
Bybit API `/v5/position/closed-pnl` возвращает только **закрытые** позиции.
Для открытых нужен отдельный шаг — добавим при необходимости.

**Воркфлоу не видит старые сделки?**
По умолчанию скрипт запоминает время первого запуска и берёт сделки только после него.
Чтобы загрузить историю — измените строку `const lastProcessed = ... || 0;`
на `const lastProcessed = 0;`, запустите один раз, потом верните обратно.

**Можно ли сделать чаще чем 5 минут?**
Бесплатный план — минимум 5 минут. Платный план — до 1 минуты.
