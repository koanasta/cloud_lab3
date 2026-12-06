# Лабораторна робота 3. Обробка даних IoT-сенсорів serverless-технологіями

Емулятор датчиків надсилає вимірювання через REST. Приймач кладе їх у чергу SQS, функції Lambda обробляють чергу й зберігають результати в PostgreSQL і DynamoDB, а окремий REST-запит повертає історію. Постійно запущених контейнерів у хмарі немає.

```
емулятор ──POST /measurements──▶ API Gateway ──▶ λ ingest ──▶ SQS ──▶ λ processor ──▶ PostgreSQL (RDS)
   │                                  │                        │              └──────▶ DynamoDB (сирі дані)
   │                                  │                        └─(3 невдачі)─▶ DLQ
   └──POST /uploads, PUT ──▶ S3       └──GET /sensors/{id}/history──▶ λ history ──▶ PostgreSQL / DynamoDB / S3
```

Докладна схема і призначення кожного компонента — у [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

**Публічна адреса приймача:** `https://r1ngcwzw63.execute-api.eu-central-1.amazonaws.com/measurements` (діяла під час демонстрації 28.11.2026, після `terraform destroy` її немає)

## Виконані завдання

| № | Завдання | Де |
|---|---|---|
| 1 | Емулятор трьох датчиків | `emulator/`, [розділ «Емулятор»](#емулятор) |
| 2 | Приймання в чергу | `functions/app/ingest.py`, `terraform/api.tf`, `terraform/queue.tf`, [docs/INGEST.md](docs/INGEST.md) |
| 3 | Обробка функціями | `functions/app/processor.py`, `functions/app/rules.py`, [docs/PROCESSING.md](docs/PROCESSING.md) |
| 4 | Збереження і читання історії | `functions/app/schema.sql`, `functions/app/history.py`, `terraform/database.tf`, [docs/DATA.md](docs/DATA.md) |
| 5 | Черга недоставлених повідомлень (бонус) | `terraform/queue.tf`, [docs/DLQ.md](docs/DLQ.md) |
| 6 | Нереляційна база для сирих даних (бонус) | `terraform/storage.tf`, `?source=dynamodb`, [docs/NOSQL.md](docs/NOSQL.md) |
| 7 | Знімки камери в S3 через presigned URL (бонус) | `functions/app/upload.py`, `terraform/storage.tf`, [docs/BLOB.md](docs/BLOB.md) |

## Структура

```
emulator/            емулятор: emulator.py, Dockerfile, .env.example, local_receiver.py (перевірка без хмари)
functions/app/       код Lambda: ingest, processor, history, upload, migrate + спільні common, validation, rules, schema.sql
terraform/           уся інфраструктура: мережа, PostgreSQL, SQS + DLQ, DynamoDB, S3, Lambda, IAM, API Gateway
tests/               тести логіки функцій (pytest)
docs/                ARCHITECTURE, INGEST, PROCESSING, DATA, DLQ, NOSQL, BLOB
```

## Розгортання

Потрібні Terraform ≥ 1.6, AWS CLI з налаштованим профілем і Python 3.12+ з `pip`. Емулятор можна запускати й у Docker.

```bash
cd terraform
terraform init
terraform apply
```

Створення бази займає 5–10 хвилин. Terraform також ставить драйвер `pg8000` у шар Lambda, тому потрібен Python з `pip`. Наприкінці Terraform викликає функцію `migrate`, яка створює таблицю. Її результат видно у виході `migration_result`.

Ключ доступу генерує Terraform, і в репозиторії його немає:

```bash
terraform output -raw api_url
terraform output -raw api_key
```

## Емулятор

Емулює три датчики різного типу. Кожен надсилає свої вимірювання окремими запитами `POST /measurements` зі своєю частотою:

| Датчик | Тип | Одиниця | Частота за замовчуванням |
|---|---|---|---|
| `temp-01` | `temperature` | `F` (перераховується у °C під час обробки) | кожні 50 мс |
| `hum-01` | `humidity` | `%` | кожні 70 мс |
| `light-01` | `light` | `lx` | кожні 100 мс |
| `cam-01` | `camera` (бонус 7, вмикається окремо) | `bytes` | раз на 10–30 с |

Кожне повідомлення містить `sensor_id`, `sensor_type`, `value`, `unit`, `location` (`lat`, `lon`) і `measured_at` (ISO 8601, UTC). Значення змінюються плавно (випадкове блукання), а з імовірністю `ANOMALY_RATE` додається стрибок, щоб обробник мав що позначати як аномалію.

Кожні `LOG_EVERY_SECONDS` емулятор пише в журнал кількість надісланих повідомлень, кількість помилок і фактичну швидкість по кожному датчику. Після завершення він друкує підсумок.

### Конфігурація

Усе задається змінними середовища (див. `.env.example`):

| Змінна | Значення |
|---|---|
| `API_URL` | адреса приймача (`terraform output -raw api_url`) |
| `API_KEY` | ключ доступу, надсилається в заголовку `x-api-key` (`terraform output -raw api_key`) |
| `TEMPERATURE_INTERVAL_MS`, `HUMIDITY_INTERVAL_MS`, `LIGHT_INTERVAL_MS` | інтервал між надсиланнями, **20–100 мс**; інше значення зупиняє запуск з помилкою |
| `DURATION_SECONDS` | скільки секунд працювати (для демо 300–600) |
| `TEMPERATURE_UNIT` | `F` або `C` |
| `ANOMALY_RATE` | частка повідомлень зі стрибком значення |
| `CAMERA_ENABLED` | `true`, щоб увімкнути камеру |
| `MAX_IN_FLIGHT` | максимум одночасних HTTP-запитів |

Файл `.env` у git не потрапляє.

### Запуск без Docker

З папки `emulator`:

```bash
python -m pip install -r requirements.txt
set -a; source .env; set +a
python emulator.py
```

### Перевірка без хмари

`local_receiver.py` — локальний приймач, який перевіряє ключ і поля тими самими правилами, що й хмарна функція, і рахує прийняті повідомлення.

```bash
API_KEY=local-key python emulator/local_receiver.py
API_URL=http://localhost:8080 API_KEY=local-key DURATION_SECONDS=15 python emulator/emulator.py
```

Команди запускаються з кореня репозиторію в двох терміналах. Для Docker на Windows і macOS адреса приймача — `http://host.docker.internal:8080`.

## Демонстрація

Під час демонстрації 28.11.2026 емулятор запускався напряму через Python (див. «Запуск без Docker»), на 300 с з увімкненою камерою:

```bash
cd emulator
export API_URL=$(terraform -chdir=../terraform output -raw api_url) API_KEY=$(terraform -chdir=../terraform output -raw api_key)
DURATION_SECONDS=300 CAMERA_ENABLED=true python emulator.py
```

Той самий емулятор можна запустити в Docker:

```bash
cd emulator
cp .env.example .env
docker build -t iot-emulator .
docker run --rm --env-file .env iot-emulator
```

Перед запуском контейнера впишіть у `.env` значення `API_URL` і `API_KEY` з виходів Terraform.

Журнал обробника в реальному часі, в іншому терміналі:

```bash
aws logs tail /aws/lambda/iot-lab3-processor --follow --format short
```

Історія:

```bash
curl -s "$API_URL/sensors/temp-01/history?limit=5" -H "x-api-key: $API_KEY"
curl -s "$API_URL/sensors/temp-01/history?limit=5&source=dynamodb" -H "x-api-key: $API_KEY"
```

## Тести

```bash
python -m pip install pytest boto3 -r functions/requirements.txt
python -m pytest tests
```

## Видалення

```bash
cd terraform
terraform destroy
```

Черги, функції й DynamoDB у межах безкоштовного рівня практично нічого не коштують, а база коштує ~$0.02 на годину, поки працює. Після захисту ресурси видаляються.
