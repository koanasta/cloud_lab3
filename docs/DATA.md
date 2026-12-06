# Збереження і читання історії

## База

RDS PostgreSQL 17 (`terraform/database.tf`): інстанс `iot-lab3-db` класу `db.t4g.micro` (2 vCPU, 1 ГБ пам'яті), 20 ГБ диска, база `telemetry`. База доступна лише всередині VPC, і функції підключаються до неї напряму.

Таблицю створює функція `migrate` під час `terraform apply` (`aws_lambda_invocation.migrate`) з файлу `functions/app/schema.sql`.

## Схема

```sql
CREATE TABLE IF NOT EXISTS measurements (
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

CREATE INDEX IF NOT EXISTS measurements_anomaly_idx
    ON measurements (sensor_type, measured_at DESC)
    WHERE is_anomaly;
```

### Одна таблиця з полем типу, а не таблиця на кожен тип

- **Однакова структура.** Кожне вимірювання — це число з одиницею, місцем і часом. Відмінності між типами лише в правилах обробки, а не в полях. Окремі таблиці мали б однакові колонки.
- **Один запит історії.** `GET /sensors/{id}/history` не мусить знати тип датчика наперед і обирати таблицю.
- **Запити через усі типи.** «Усі аномалії за годину» — один `SELECT`, а не `UNION` трьох таблиць.
- **Пакетна вставка.** Пачка зі змішаними типами пишеться в одну таблицю однією транзакцією.
- **Новий тип датчика** — нове значення в `CHECK`, без нової таблиці.

Окремі таблиці потрібні, коли типи мають різні поля (наприклад, GPS-трекер з `speed`, `heading`, `altitude`) або коли один тип дає набагато більше даних і його потрібно окремо партиціонувати й чистити. Для камери досить колонки `object_key`, порожньої в інших типів.

### Індекси

- **`UNIQUE (sensor_id, measured_at)`** — головний індекс. Postgres створює під обмеження B-tree, і запит історії `WHERE sensor_id = ? AND measured_at BETWEEN ? AND ? ORDER BY measured_at DESC LIMIT ?` читає його у зворотному напрямку: знаходить потрібний датчик, бере діапазон часу і зупиняється після `limit` рядків, без сортування. Той самий індекс забезпечує ідемпотентність (`ON CONFLICT`).
- **`measurements_anomaly_idx`** — частковий індекс лише за аномаліями для запитів на кшталт «останні аномалії температури». Він маленький, бо аномалій ~2 % (у прогоні 28.11 — 272 на ~13 200 повідомлень).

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
curl -s "$API_URL/sensors/temp-01/history?from=2026-11-28T13:08:00Z&to=2026-11-28T13:10:00Z&limit=3" \
  -H "x-api-key: $API_KEY"
```

```json
[
  {
    "sensor_id": "temp-01",
    "sensor_type": "temperature",
    "value": 19.178,
    "unit": "C",
    "raw": {"value": 66.52, "unit": "F"},
    "location": {"lat": 49.8397, "lon": 24.0297},
    "measured_at": "2026-11-28T13:09:59.977Z",
    "delta": -0.055,
    "is_anomaly": false,
    "anomaly_reason": null,
    "object_key": null
  },
  {
    "sensor_id": "temp-01",
    "sensor_type": "temperature",
    "value": 19.189,
    "unit": "C",
    "raw": {"value": 66.54, "unit": "F"},
    "location": {"lat": 49.8397, "lon": 24.0297},
    "measured_at": "2026-11-28T13:09:59.925Z",
    "delta": -0.011,
    "is_anomaly": false,
    "anomaly_reason": null,
    "object_key": null
  },
  {
    "sensor_id": "temp-01",
    "sensor_type": "temperature",
    "value": 19.2,
    "unit": "C",
    "raw": {"value": 66.56, "unit": "F"},
    "location": {"lat": 49.8397, "lon": 24.0297},
    "measured_at": "2026-11-28T13:09:59.885Z",
    "delta": -0.017,
    "is_anomaly": false,
    "anomaly_reason": null,
    "object_key": null
  }
]
```

Відповідь — масив від найновішого вимірювання до найстарішого. `value` і `unit` — після обробки (°C), `raw` — як надіслав датчик (°F).

## Як функція підключається до бази

Функції `processor`, `history` і `migrate` працюють у приватних підмережах VPC і підключаються до бази напряму. Драйвер — `pg8000`, чистий Python, він лежить у шарі Lambda (`functions/requirements.txt`, `aws_lambda_layer_version.dependencies`).

```python
return pg8000.native.Connection(
    user=os.environ["DB_USER"],
    password=os.environ["DB_PASSWORD"],
    host=host,
    port=port,
    database=os.environ["DB_NAME"],
    ssl_context=ssl.create_default_context(cafile=RDS_CA),
    timeout=15,
)
```

Це функція `_connect` з `functions/app/common.py`: `host` і `port` беруться зі змінних `DB_HOST` і `DB_PORT`, `RDS_CA` — шлях до `rds-ca.pem` поруч із кодом. Запити виконуються з іменованими параметрами, наприклад `connection.run(SELECT, sensor_id="temp-01", ...)`.

- **Параметри підключення задає Terraform.** `DB_HOST`, `DB_PORT`, `DB_USER`, `DB_PASSWORD`, `DB_NAME` — змінні середовища функції (`local.function_env` у `terraform/lambda.tf`). Пароль генерує `random_password.db`, тому в коді й у репозиторії його немає. Змінні середовища Lambda зашифровані KMS.
- **Лише TLS.** RDS PostgreSQL 17 за замовчуванням вимагає шифрування (`rds.force_ssl = 1`). Функція перевіряє сертифікат бази за кореневими сертифікатами RDS для eu-central-1 (`functions/app/rds-ca.pem`), тож підмінити базу не вийде.
- **Мережа.** База лежить у приватних підмережах без виходу в інтернет (`publicly_accessible = false`). Security group бази пускає на порт 5432 лише security group функцій.
- **З'єднання використовується повторно.** Його відкривають при першому запиті й зберігають у змінній модуля (`common.py`). Наступні виклики того самого середовища Lambda беруть готове з'єднання. Якщо воно обірвалося, функція один раз перепідключається.
- **Параметри окремо від SQL** (`:sensor_id`), тому SQL-ін'єкція неможлива.
- **Вставка пачки** — одна транзакція `BEGIN … COMMIT`: або записуються всі рядки пачки, або жоден.

### Чому без RDS Proxy і Data API

Методичка для AWS радить RDS Proxy або Aurora Serverless v2 з Data API. Обидва варіанти я пробувала, і обидва AWS відхилив, бо акаунт на безкоштовному плані:

```
RDS Proxy:  FreeTierRestrictionError: This feature isn’t available with free plan accounts. To remove all limitations, upgrade your account plan.
Aurora:     FreeTierRestrictionError: To use Aurora clusters with free plan accounts you need to set WithExpressConfiguration.  To remove all limitations, upgrade your account plan.
```

Aurora в режимі express Terraform поки не вміє створювати. Тому використано третє рішення з розділу нижче: функції підключаються напряму, а кількість з'єднань обмежена паралельністю і повторним використанням з'єднань. Так само методичка радить робити для Azure («обмеження пулу з'єднань у коді»).

## Чому кількість з'єднань — обмеження для serverless

У звичайного сервера є пул з'єднань: 10–20 з'єднань, які довго живуть і обслуговують тисячі запитів. У Lambda кожне одночасне виконання — окреме середовище зі своєю пам'яттю, і пул між ними не спільний:

- 100 одночасних виконань тримають 100 з'єднань, а при сплеску 1 000 — тисячу. Postgres на кожне з'єднання запускає окремий процес (~5–10 МБ пам'яті), а `max_connections` на `db.t4g.micro` (1 ГБ пам'яті) — лише ~80. Під навантаженням нові з'єднання відхиляються (`too many connections`), а пам'ять бази йде на з'єднання замість кешу.
- Середовище Lambda може «заснути», не закривши з'єднання, і база ще якийсь час тримає «мертві» з'єднання.
- Встановлення з'єднання (TCP + TLS + автентифікація) займає десятки мілісекунд. Для коротких викликів, які самі тривають кілька десятків мілісекунд, це суттєво збільшує час.

Рішення:

1. **RDS Proxy:** пул з'єднань як окремий керований сервіс між функціями й базою. Функцій може бути скільки завгодно, а проксі тримає до бази обмежену кількість з'єднань і роздає їх функціям між транзакціями. «Мертві» з'єднання функцій проксі закриває сам. Найкраще рішення для великого навантаження, але на безкоштовному плані недоступне.
2. **RDS Data API** (лише Aurora): з'єднань з функцій немає взагалі, кожен запит — HTTPS-виклик, а з'єднаннями керує сервіс. На безкоштовному плані теж недоступне.
3. **Обмеження паралельності і повторне використання з'єднань** (у цій роботі). Одне середовище Lambda — одне з'єднання, яке живе між викликами. Обробник обмежений двома виконаннями (`maximum_concurrency = 2`), а весь акаунт — 10 одночасними виконаннями. Тому з'єднань до бази ніколи не буває більше ~10 при ліміті ~80. Якби навантаження зросло, обмеження паралельності тримало б кількість з'єднань у межах, а надлишок повідомлень чекав би в черзі.
4. **Пакетна обробка:** одна функція обробляє 100 повідомлень за одне виконання, тож запитів до бази в сотні разів менше, ніж повідомлень.

Слабке місце третього варіанта — `history`. Її викликають напряму з API, і при сплеску запитів кожне нове середовище відкриває нове з'єднання. Тут від сплеску захищає ліміт акаунта (10) і обмеження частоти API Gateway. У реальній системі для `history` варто задати `reserved_concurrent_executions` або все ж поставити RDS Proxy.
