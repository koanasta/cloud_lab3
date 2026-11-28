# Збереження і читання історії

## База

RDS PostgreSQL 17 (`terraform/database.tf`): інстанс `iot-lab3-db` класу `db.t4g.micro` (2 vCPU, 1 ГБ пам'яті), 20 ГБ диска, база `telemetry`. Перед ним стоїть RDS Proxy `iot-lab3-proxy`, і функції підключаються лише до проксі.

Таблицю створює функція `migrate` під час `terraform apply` (`aws_lambda_invocation.migrate`) з файлу `functions/app/schema.sql`.

## Схема

```sql
CREATE TABLE measurements (
    id             bigserial PRIMARY KEY,
    message_id     text             NOT NULL,
    sensor_id      text             NOT NULL,
    sensor_type    text             NOT NULL CHECK (sensor_type IN ('temperature', 'humidity', 'light', 'camera')),
    value          double precision NOT NULL,
    unit           text             NOT NULL,
    raw_value      double precision NOT NULL,
    raw_unit       text             NOT NULL,
    lat            double precision NOT NULL,
    lon            double precision NOT NULL,
    measured_at    timestamptz      NOT NULL,
    received_at    timestamptz      NOT NULL DEFAULT now(),
    delta          double precision,
    is_anomaly     boolean          NOT NULL DEFAULT false,
    anomaly_reason text,
    object_key     text,
    CONSTRAINT measurements_sensor_time_key UNIQUE (sensor_id, measured_at)
);

CREATE INDEX measurements_anomaly_idx ON measurements (sensor_type, measured_at DESC) WHERE is_anomaly;
```

### Одна таблиця з полем типу, а не таблиця на кожен тип

- **Однакова структура.** Кожне вимірювання — це число з одиницею, місцем і часом. Відмінності між типами лише в правилах обробки, а не в полях. Окремі таблиці мали б однакові колонки.
- **Один запит історії.** `GET /sensors/{id}/history` не мусить знати тип датчика наперед і обирати таблицю.
- **Запити через усі типи.** «Усі аномалії за годину» — один `SELECT`, а не `UNION` трьох таблиць.
- **Пакетна вставка.** Пачка зі змішаними типами пишеться одним `INSERT`.
- **Новий тип датчика** — нове значення в `CHECK`, без нової таблиці.

Окремі таблиці потрібні, коли типи мають різні поля (наприклад, GPS-трекер з `speed`, `heading`, `altitude`) або коли один тип дає набагато більше даних і його потрібно окремо партиціонувати й чистити. Для камери досить колонки `object_key`, порожньої в інших типів.

### Індекси

- **`UNIQUE (sensor_id, measured_at)`** — головний індекс. Postgres створює під обмеження B-tree, і запит історії `WHERE sensor_id = ? AND measured_at BETWEEN ? AND ? ORDER BY measured_at DESC LIMIT ?` читає його у зворотному напрямку: знаходить потрібний датчик, бере діапазон часу і зупиняється після `limit` рядків, без сортування. Той самий індекс забезпечує ідемпотентність (`ON CONFLICT`).
- **`measurements_anomaly_idx`** — частковий індекс лише за аномаліями для запитів на кшталт «останні аномалії температури». Він маленький, бо аномалій ~1 %.

## Запит історії

`GET {api_url}/sensors/{sensor_id}/history?from=...&to=...&limit=...`

| Параметр | За замовчуванням | Правило |
|---|---|---|
| `from` | `to` мінус 1 година | ISO 8601 в UTC |
| `to` | зараз | ISO 8601 в UTC, не раніше `from` |
| `limit` | 100 | від 1 до 1000 |
| `source` | `postgres` | `postgres` або `dynamodb` (бонус 6) |

Також потрібен заголовок `x-api-key`.

```bash
curl -s "$API_URL/sensors/temp-01/history?from=2026-11-27T18:00:00Z&to=2026-11-27T18:10:00Z&limit=3" \
  -H "x-api-key: $API_KEY"
```

```json
__
```

Відповідь — масив від найновішого вимірювання до найстарішого. `value` і `unit` — після обробки (°C), `raw` — як надіслав датчик (°F).

## Як функція підключається до бази

Функції `processor`, `history` і `migrate` працюють у приватних підмережах VPC і підключаються не до самої бази, а до **RDS Proxy**. Драйвер — `pg8000`, чистий Python, він лежить у шарі Lambda (`functions/requirements.txt`, `aws_lambda_layer_version.dependencies`).

```python
token = client("rds").generate_db_auth_token(DBHostname=host, Port=5432, DBUsername=user)
connection = pg8000.native.Connection(
    user=user, host=host, port=5432, database=os.environ["DB_NAME"],
    password=token, ssl_context=ssl.create_default_context(),
)
connection.run("SELECT ... WHERE sensor_id = :sensor_id", sensor_id="temp-01")
```

- **Пароля у функцій немає.** Замість пароля функція підписує своїми IAM-обліковими даними тимчасовий токен на 15 хвилин (`generate_db_auth_token`). Проксі перевіряє токен і дозвіл `rds-db:connect` у ролі функції (`terraform/iam.tf`), а до бази підключається вже сам, паролем із Secrets Manager. Пароль створив RDS (`manage_master_user_password = true`), і читати секрет може лише роль проксі.
- **Лише TLS.** Проксі приймає тільки шифровані з'єднання (`require_tls = true`), а функція перевіряє сертифікат проксі (`ssl.create_default_context()`).
- **Мережа.** `DB_HOST` — адреса проксі. Security groups утворюють ланцюжок: до проксі на порт 5432 пускають лише функції, а до бази — лише проксі. З інтернету до бази й проксі не підключитися взагалі.
- **З'єднання використовується повторно.** Його відкривають при першому запиті й зберігають у змінній модуля (`common.py`). Наступні виклики того самого середовища Lambda беруть готове з'єднання. Якщо воно обірвалося, функція один раз перепідключається.
- **Параметри окремо від SQL** (`:sensor_id`), тому SQL-ін'єкція неможлива.
- **Вставка пачки** — одна транзакція `BEGIN … COMMIT`: або записуються всі рядки пачки, або жоден.

`DB_HOST`, `DB_USER`, `DB_NAME` задаються змінними середовища в Terraform (`local.function_env` у `terraform/lambda.tf`).

## Чому кількість з'єднань — обмеження для serverless

У звичайного сервера є пул з'єднань: 10–20 з'єднань, які довго живуть і обслуговують тисячі запитів. У Lambda кожне одночасне виконання — окреме середовище зі своєю пам'яттю, і пул між ними не спільний:

- 100 одночасних виконань тримають 100 з'єднань, а при сплеску 1 000 — тисячу. Postgres на кожне з'єднання запускає окремий процес (~5–10 МБ пам'яті), а `max_connections` на `db.t4g.micro` (1 ГБ пам'яті) — лише ~80. Під навантаженням нові з'єднання відхиляються (`too many connections`), а пам'ять бази йде на з'єднання замість кешу.
- Середовище Lambda може «заснути», не закривши з'єднання, і база ще якийсь час тримає «мертві» з'єднання.
- Встановлення з'єднання (TCP + TLS + автентифікація) займає десятки мілісекунд. Для функції, яка працює 30 мс, це подвоює час.

Рішення:

1. **RDS Proxy** (у цій роботі): пул з'єднань як окремий керований сервіс між функціями й базою. Функцій може бути скільки завгодно, а проксі тримає до бази не більше 80 % `max_connections` (`max_connections_percent = 80`) і роздає ці з'єднання функціям між транзакціями. «Мертві» з'єднання функцій проксі закриває сам (`idle_client_timeout`), не навантажуючи базу. Ціна — функції мусять бути у VPC.
2. **RDS Data API** (лише Aurora): з'єднань з функцій немає взагалі, кожен запит — HTTPS-виклик. Цей варіант не підійшов: на безкоштовному плані акаунта AWS дозволяє Aurora лише в режимі express, якого Terraform поки не підтримує.
3. **Обмеження паралельності** функції (`reserved concurrency` або `maximum_concurrency` тригера) так, щоб з'єднань не могло бути більше за ліміт бази. Тут обробник обмежений двома виконаннями.
4. **Пакетна обробка:** одна функція обробляє 100 повідомлень за одне виконання, тож запитів до бази в сотні разів менше, ніж повідомлень.
