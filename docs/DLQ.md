# Черга недоставлених повідомлень (DLQ)

## Налаштування

`terraform/queue.tf`:

```hcl
resource "aws_sqs_queue" "measurements" {
  visibility_timeout_seconds = 60
  redrive_policy = jsonencode({
    deadLetterTargetArn = aws_sqs_queue.dlq.arn
    maxReceiveCount     = var.max_receive_count
  })
}
```

- `maxReceiveCount = 3`: повідомлення, яке тричі отримали й тричі не видалили, SQS переносить у `iot-lab3-measurements-dlq`.
- DLQ зберігає повідомлення 14 днів, основна черга — 1 добу. DLQ живе довше, щоб хтось встиг розібратися.
- `aws_sqs_queue_redrive_allow_policy` дозволяє використовувати DLQ лише для черги `measurements`.
- Обробник повертає `batchItemFailures`, тому в DLQ потрапляє лише погане повідомлення, а решта пачки обробляється.

## Демонстрація

Повідомлення з вологістю 150 % проходить приймач (формат правильний, а приймач значень не обробляє), але обробник відхиляє його як фізично неможливе:

```bash
API_URL=$(terraform -chdir=terraform output -raw api_url)
API_KEY=$(terraform -chdir=terraform output -raw api_key)
DLQ_URL=$(terraform -chdir=terraform output -raw dlq_url)
NOW=$(date -u +%Y-%m-%dT%H:%M:%S.000Z)

curl -s -X POST "$API_URL/measurements" -H "content-type: application/json" -H "x-api-key: $API_KEY" \
  -d "{\"sensor_id\":\"hum-bad\",\"sensor_type\":\"humidity\",\"value\":150,\"unit\":\"%\",
       \"location\":{\"lat\":49.84,\"lon\":24.03},\"measured_at\":\"$NOW\"}"
```

Під час демонстрації емулятор працює паралельно. У журналі обробника видно три спроби з інтервалом ~60 с, а між ними — звичайні пачки:

```bash
aws logs tail /aws/lambda/iot-lab3-processor --follow --format short --filter-pattern '"failed"'
```

```
__
```

Через ~3 хвилини повідомлення в DLQ:

```bash
aws sqs receive-message --queue-url "$DLQ_URL" --attribute-names All \
  --query 'Messages[].{body:Body,receives:Attributes.ApproximateReceiveCount}'
```

```
__
```

Обробка решти не зупинилась: у ті самі хвилини в журналі є пачки `"event": "batch"` з `stored` > 0, і історія `temp-01` продовжує наповнюватися.

## Хто і як розбирає DLQ

Повідомлення в DLQ означає, що система сама не впоралась. Варіанти:

1. **Сповіщення.** CloudWatch alarm на метрику `ApproximateNumberOfMessagesVisible` у DLQ > 0 надсилає лист черговому інженеру. DLQ не повинна наповнюватися мовчки.
2. **Аналіз причини.** Інженер дивиться тіло повідомлення й журнал обробника за `message_id`. Тут причини дві:
   - **погані дані** (несправний датчик надсилає 150 %): повідомлення не можна виправити. Його зберігають для звіту про несправність датчика й видаляють, а власнику датчика повідомляють про проблему;
   - **помилка в коді або тимчасовий збій** (база була недоступна, знімок ще не завантажився): виправляють причину й повертають повідомлення в основну чергу через `aws sqs start-message-move-task --source-arn <DLQ ARN>` (redrive). Обробка ідемпотентна, тому повторна обробка безпечна.
3. **Не повертати без виправлення.** Якщо повернути повідомлення, не виправивши причину, воно знову тричі впаде й повернеться в DLQ.
