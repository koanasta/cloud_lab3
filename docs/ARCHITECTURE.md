# Архітектура конвеєра

```mermaid
flowchart LR
    E[Емулятор датчиків<br/>temp / hum / light / cam] -->|POST /measurements<br/>x-api-key| G[API Gateway<br/>HTTP API]
    E -->|POST /uploads| G
    E -->|PUT по presigned URL| S3[(S3<br/>знімки камери)]
    G --> I[Lambda ingest]
    G --> U[Lambda upload]
    U -.->|presigned PUT URL| E
    I -->|SendMessage| Q[[SQS measurements]]
    Q -->|event source mapping<br/>пачки до 100| P[Lambda processor]
    Q -->|після 3 невдалих спроб| D[[SQS DLQ]]
    P -->|сирі дані| DDB[(DynamoDB<br/>raw-measurements)]
    P -->|TLS + IAM-токен<br/>оброблені дані| X[RDS Proxy<br/>пул з'єднань]
    X --> A[(RDS PostgreSQL 17<br/>db.t4g.micro)]
    P -.->|HEAD об'єкта| S3
    C[Клієнт] -->|GET /sensors/id/history| G
    G --> H[Lambda history]
    H -->|TLS + IAM-токен| X
    H -->|source=dynamodb| DDB
    H -.->|presigned GET URL| S3
```

Власних серверів і контейнерів у системі немає. Кожен компонент — або функція, яка запускається подією й оплачується за виклик, або керований сервіс AWS. База й проксі теж керовані: ними опікується AWS, а не мій код. Емулятор — єдиний звичайний процес, і він працює лише під час демонстрації.

`processor`, `history` і `migrate` працюють у приватних підмережах VPC, бо підключаються до бази через RDS Proxy. До DynamoDB і S3 вони ходять через безкоштовні gateway-ендпоінти, тому NAT-шлюз не потрібен. `ingest` і `upload` бази не торкаються й працюють поза VPC.

## Компоненти

| Компонент | Ресурс у Terraform | Призначення |
|---|---|---|
| Емулятор | `emulator/` (не в хмарі) | 3 датчики + камера, кожен надсилає вимірювання окремим `POST` |
| API Gateway (HTTP API) | `aws_apigatewayv2_api.main`, `api.tf` | Публічна адреса, маршрутизація трьох маршрутів, обмеження частоти (300 запитів/с), журнал доступу |
| `ingest` | `aws_lambda_function.function["ingest"]` | Перевіряє `x-api-key` і поля, кладе повідомлення в чергу без обробки, відповідає `202` або `400` |
| Черга `measurements` | `aws_sqs_queue.measurements` | Буфер між прийманням і обробкою, гарантія доставки «щонайменше один раз» |
| Черга недоставлених | `aws_sqs_queue.dlq` | Повідомлення, які не вдалося обробити після 3 спроб |
| `processor` | `aws_lambda_function.function["processor"]` + `aws_lambda_event_source_mapping.processor` | Обробляє пачки з черги: перерахунок одиниць, діапазони, відхилення від попереднього, аномалії; пише в PostgreSQL і DynamoDB |
| RDS PostgreSQL 17 | `aws_db_instance.main`, `database.tf` | Реляційна база оброблених вимірювань, `db.t4g.micro`, 20 ГБ, лише у приватних підмережах |
| RDS Proxy | `aws_db_proxy.main`, `database.tf` | Пул з'єднань між функціями й базою; приймає лише TLS і IAM-автентифікацію |
| Secrets Manager | `manage_master_user_password = true` | Пароль бази; його створює RDS і читає лише проксі. У коді, в репозиторії й у функціях пароля немає |
| `history` | `aws_lambda_function.function["history"]` | `GET /sensors/{sensor_id}/history` з PostgreSQL або DynamoDB |
| DynamoDB `raw-measurements` | `aws_dynamodb_table.raw` | Сирі повідомлення (бонус 6), ключі `sensor_id` + `measured_at` |
| S3 `images` | `aws_s3_bucket.images` | Знімки камери (бонус 7); публічний доступ заблоковано, об'єкти видаляються через 7 днів |
| `upload` | `aws_lambda_function.function["upload"]` | Видає одноразовий presigned URL для завантаження знімка |
| `migrate` | `aws_lambda_function.function["migrate"]` + `aws_lambda_invocation.migrate` | Створює таблицю під час `terraform apply`, повторно лише при зміні `schema.sql` |
| VPC з двома приватними підмережами | `network.tf` | Мережа для бази, проксі й трьох функцій; виходу в інтернет немає |
| Security groups | `network.tf` | Ланцюжок `lambda → proxy → db`: до проксі пускають лише функції, до бази — лише проксі, обидва по порту 5432 |
| Gateway-ендпоінти DynamoDB і S3 | `aws_vpc_endpoint.gateway` | Доступ функцій з VPC до DynamoDB і S3 без NAT |

## Шлях одного вимірювання

1. Емулятор формує JSON і надсилає `POST /measurements` із заголовком `x-api-key`.
2. API Gateway викликає `ingest`. Функція перевіряє ключ і поля, робить `SendMessage` у SQS і повертає `202 {"message_id": ...}`. Це займає десятки мілісекунд.
3. Lambda-сервіс сам опитує чергу (event source mapping) і передає `processor` пачку до 100 повідомлень, зібрану щонайбільше за 1 с.
4. `processor` зберігає сирі повідомлення в DynamoDB, одним запитом бере з PostgreSQL попередні значення датчиків, обробляє кожне повідомлення і в одній транзакції вставляє рядки з `ON CONFLICT DO NOTHING`. З'єднання з проксі відкривається один раз на середовище Lambda й використовується повторно.
5. Повідомлення, які не вдалося обробити, функція повертає в `batchItemFailures`. Вони знову стають видимими в черзі через 60 с, а після третьої невдачі SQS переносить їх у DLQ.
6. `GET /sensors/temp-01/history?from=...&to=...&limit=...` викликає `history`, яка читає PostgreSQL (або DynamoDB з `source=dynamodb`) і повертає масив від найновішого до найстарішого.

## Обмеження акаунта

Ліміт одночасних виконань Lambda в акаунті — **10** на всі функції разом. Тому:

- `processor` обмежений `maximum_concurrency = 2` в event source mapping і бере пачки по 100 повідомлень. Два виконання встигають за емулятором, бо на пачку припадає лише 3 запити до баз;
- `ingest` працює ~20–40 мс на запит, тож 150 запитів/с займають 4–6 одночасних виконань;
- решта бюджету лишається для `history` і `upload`.

Якщо швидкість надсилання перевищить можливості обробника, повідомлення просто накопичуються в черзі й обробляються пізніше. Приймання від цього не сповільнюється.

## Вартість мільйона повідомлень

Орієнтовно для eu-central-1, без урахування безкоштовного рівня. Ціни варто звірити в AWS Pricing Calculator перед захистом.

| Складова | Розрахунок | ≈ $ |
|---|---|---|
| API Gateway HTTP API | 1 млн запитів × $1.20 / млн | 1.20 |
| Lambda `ingest` | 1 млн викликів × $0.20 / млн + 1 млн × 0.03 с × 0.25 ГБ = 7 500 ГБ·с × $0.0000167 | 0.33 |
| SQS | ~1.15 млн запитів (1 млн SendMessage + отримання й видалення пачками) × $0.40 / млн | 0.46 |
| Lambda `processor` | 10 000 викликів по ~1 с × 0.25 ГБ = 2 500 ГБ·с | 0.04 |
| RDS PostgreSQL `db.t4g.micro` | 1 млн при ~100 повідомлень/с ≈ 3 год × ~$0.019 / год | 0.06 |
| RDS Proxy | 3 год × 2 vCPU (мінімум) × ~$0.018 / vCPU·год | 0.11 |
| DynamoDB | 1 млн записів до 1 КБ × ~$0.76 / млн WRU | 0.76 |
| CloudWatch Logs | ~450 МБ журналів × ~$0.63 / ГБ | 0.28 |
| **Разом** | | **≈ 3.2** |

Це вартість саме обробки. На відміну від функцій, база й проксі працюють і без повідомлень: ~$0.055 / год, тобто ~$40 на місяць плюс ~$2.7 за 20 ГБ диска. Тому після захисту ресурси видаляються (`terraform destroy`). Serverless-база (Aurora Serverless v2 з паузою або DynamoDB) у простої коштувала б майже нуль.

Найдорожче коштують API Gateway (по запиту на кожне вимірювання) і DynamoDB (бонус 6). Обробка пачками робить сам `processor` майже безкоштовним. Якщо замість HTTP надсилати дані через MQTT в IoT Core і об'єднувати вимірювання в пакети, вартість приймання впаде в рази.
