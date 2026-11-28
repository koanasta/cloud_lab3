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
| 1 | Емулятор трьох датчиків | `emulator/`, [emulator/README.md](emulator/README.md) |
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

## Демонстрація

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
python -m pip install pytest boto3
python -m pytest tests
```

## Видалення

```bash
cd terraform
terraform destroy
```

Черги, функції й DynamoDB у межах безкоштовного рівня практично нічого не коштують, а база коштує ~$0.02 на годину, поки працює (на безкоштовному плані її покривають кредити). Після захисту ресурси видаляються.
