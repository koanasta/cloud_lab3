# Приймання даних

## Адреса

`POST {api_url}/measurements`, де `api_url` — вихід `terraform output -raw api_url`.

Публічна адреса під час демонстрації: `https://r1ngcwzw63.execute-api.eu-central-1.amazonaws.com/measurements`

## Схема повідомлення

| Поле | Тип | Правило |
|---|---|---|
| `sensor_id` | рядок | 1–64 символи: літери, цифри, `-`, `_` |
| `sensor_type` | рядок | один з `temperature`, `humidity`, `light`, `camera` |
| `value` | число | скінченне число, не `true`/`false` |
| `unit` | рядок | 1–16 символів |
| `location` | об'єкт | `lat` від −90 до 90, `lon` від −180 до 180 |
| `measured_at` | рядок | ISO 8601 в UTC із суфіксом `Z` (або `+00:00`), не більше ніж на 5 хв у майбутньому |
| `object_key` | рядок | лише для `camera`: ключ знімка в S3, починається з `cameras/` |

```json
{
  "sensor_id": "temp-01",
  "sensor_type": "temperature",
  "value": 70.25,
  "unit": "F",
  "location": {"lat": 49.8397, "lon": 24.0297},
  "measured_at": "2026-11-27T18:00:00.123Z"
}
```

## Відповіді

| Код | Коли | Тіло |
|---|---|---|
| `202 Accepted` | повідомлення в черзі | `{"message_id": "6f1c..."}` — ідентифікатор повідомлення SQS |
| `400 Bad Request` | поля невалідні | `{"error": "validation failed", "details": [...]}` — усі помилки разом |
| `400 Bad Request` | тіло не JSON | `{"error": "body is not valid JSON"}` |
| `401 Unauthorized` | немає `x-api-key` або він неправильний | `{"error": "missing or invalid x-api-key"}` |

## Приклади `curl`

```bash
API_URL=$(terraform -chdir=terraform output -raw api_url)
API_KEY=$(terraform -chdir=terraform output -raw api_key)

curl -i -X POST "$API_URL/measurements" \
  -H "content-type: application/json" -H "x-api-key: $API_KEY" \
  -d '{"sensor_id":"temp-01","sensor_type":"temperature","value":70.25,"unit":"F",
       "location":{"lat":49.8397,"lon":24.0297},"measured_at":"2026-11-27T18:00:00.123Z"}'
```

```
HTTP/1.1 202 Accepted
{"message_id": "652a2675-aa92-4761-8f3e-cc84420c7233"}
```

Невалідне повідомлення:

```bash
curl -i -X POST "$API_URL/measurements" \
  -H "content-type: application/json" -H "x-api-key: $API_KEY" \
  -d '{"sensor_id":"temp-01","sensor_type":"pressure","value":"hot","measured_at":"2026-11-27 18:00"}'
```

```
HTTP/1.1 400 Bad Request
{"error": "validation failed", "details": ["unit: required", "location: required",
 "sensor_type: one of temperature, humidity, light, camera", "value: number",
 "measured_at: must be in UTC and end with Z"]}
```

## Як це влаштовано

API Gateway (HTTP API) приймає запит і викликає функцію `ingest` (`functions/app/ingest.py`). Функція:

1. порівнює `x-api-key` з ключем зі змінної середовища `API_KEY` через `hmac.compare_digest`, щоб час порівняння не залежав від того, скільки символів збіглося;
2. розбирає JSON і перевіряє поля (`functions/app/validation.py`), збираючи всі помилки, а не лише першу;
3. робить `SendMessage` у чергу `measurements` з тілом без змін і атрибутом `sensor_type`;
4. повертає `202` з `MessageId`.

Ключ генерує Terraform (`random_password.api_key`) і передає функціям як змінну середовища. У репозиторії ключа немає, а `terraform.tfstate` у git не потрапляє.

## Чому приймач не обробляє дані сам

- **Швидка відповідь датчику.** Приймач лише перевіряє формат і кладе повідомлення в чергу, тому в теплому стані працює близько 10 мс. Датчик не чекає на базу й не тримає з'єднання.
- **Буфер під піки.** Якщо датчиків стане більше або база сповільниться, повідомлення накопичуються в черзі, а приймач працює з тією ж швидкістю. Без черги кожен пік навантаження одразу потрапляв би в базу.
- **Нічого не губиться.** Якщо обробник або база впадуть, повідомлення лишаються в черзі (до 1 доби) і будуть оброблені пізніше. Повідомлення, яке не вдається обробити, після 3 спроб переходить у DLQ.
- **Незалежне масштабування.** Приймач масштабується за кількістю HTTP-запитів, обробник — за глибиною черги. Обробник можна обмежити (`maximum_concurrency = 2`), щоб не перевантажити базу, і це не вплине на приймання.
- **Пакетна обробка дешевша.** З черги обробник бере пачки до 100 повідомлень і пише їх у базу однією транзакцією через одне вже відкрите з'єднання, а не відкриває з'єднання й транзакцію на кожне вимірювання.

## Чому функція, а не пряма інтеграція в SQS

HTTP API вміє передати тіло запиту напряму в SQS (`integration_subtype = "SQS-SendMessage"`) без функції. Але HTTP API не перевіряє вміст JSON і не може повернути `400` з описом помилки. Тому повідомлення без обов'язкових полів потрапляли б у чергу. Мінімальна функція-приймач виконує вимогу «валідує обов'язкові поля і відповідає `400` з описом помилки», а сама не обробляє дані.
