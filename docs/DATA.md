# Збереження і читання історії

## База

Aurora PostgreSQL Serverless v2 (`terraform/aurora.tf`): кластер `iot-lab3-db`, база `telemetry`, від 0 до 2 ACU. Після 5 хвилин без запитів база засинає (0 ACU) і не тарифікується за обчислення. Перший запит після сну чекає ~15 с, поки вона прокинеться. Функції в цей час повторюють запит при `DatabaseResumingException` (`functions/app/common.py`).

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
| `source` | `aurora` | `aurora` або `dynamodb` (бонус 6) |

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

Функції **не відкривають з'єднань** з Postgres і **не працюють у VPC**. Вони звертаються до RDS Data API — HTTPS-ендпоінту AWS (`rds-data`), який уже є в `boto3`:

```python
client("rds-data").execute_statement(
    resourceArn=os.environ["DB_CLUSTER_ARN"],
    secretArn=os.environ["DB_SECRET_ARN"],
    database=os.environ["DB_NAME"],
    sql="SELECT ... WHERE sensor_id = :sensor_id",
    parameters=[{"name": "sensor_id", "value": {"stringValue": "temp-01"}}],
)
```

- `DB_CLUSTER_ARN`, `DB_SECRET_ARN`, `DB_NAME` задаються змінними середовища в Terraform (`local.function_env` у `terraform/lambda.tf`).
- Пароль зберігається в Secrets Manager. Його створює сам RDS (`manage_master_user_password = true`), тож пароля немає ні в коді, ні в Terraform, ні в state. Функція передає лише ARN секрету, а Data API сам читає секрет. Для цього в ролі функції є дозволи `rds-data:ExecuteStatement` на кластер і `secretsmanager:GetSecretValue` на цей секрет (`terraform/iam.tf`).
- Параметри передаються окремо від тексту SQL (`:sensor_id`), тому SQL-ін'єкція неможлива.
- Aurora лежить у приватних підмережах без вхідних правил у security group. З інтернету до неї не підключитися взагалі, а Data API працює всередині AWS.

## Чому кількість з'єднань — обмеження для serverless

У звичайного сервера є пул з'єднань: 10–20 з'єднань, які довго живуть і обслуговують тисячі запитів. У Lambda кожне одночасне виконання — окреме середовище зі своєю пам'яттю, і пул між ними не спільний:

- 100 одночасних виконань тримають 100 з'єднань, а при сплеску 1 000 — тисячу. Postgres на кожне з'єднання запускає окремий процес (~5–10 МБ пам'яті), і `max_connections` на маленькій базі — кілька сотень. Під навантаженням нові з'єднання відхиляються (`too many connections`), а пам'ять бази йде на з'єднання замість кешу.
- Середовище Lambda може «заснути», не закривши з'єднання, і база ще якийсь час тримає «мертві» з'єднання.
- Встановлення з'єднання (TCP + TLS + автентифікація) займає десятки мілісекунд. Для функції, яка працює 30 мс, це подвоює час.

Рішення:

1. **RDS Data API** (у цій роботі): з'єднань з функцій немає взагалі. Кожен запит — HTTPS-виклик, а з'єднаннями з базою керує сам сервіс.
2. **RDS Proxy:** пул з'єднань як окремий керований сервіс між функціями й базою. Тисяча функцій підключається до проксі, а проксі тримає кілька десятків з'єднань до бази. Потрібна VPC для функцій.
3. **Обмеження паралельності** функції (`reserved concurrency` або `maximum_concurrency` тригера) так, щоб з'єднань не могло бути більше за ліміт бази. Тут обробник обмежений двома виконаннями й без цього.
4. **Пакетна обробка:** одна функція обробляє 100 повідомлень за одне виконання, тож запитів до бази в сотні разів менше, ніж повідомлень.
