# Емулятор датчиків

Емулює три датчики різного типу. Кожен надсилає свої вимірювання окремими запитами `POST /measurements` зі своєю частотою:

| Датчик | Тип | Одиниця | Частота за замовчуванням |
|---|---|---|---|
| `temp-01` | `temperature` | `F` (перераховується у °C під час обробки) | кожні 50 мс |
| `hum-01` | `humidity` | `%` | кожні 70 мс |
| `light-01` | `light` | `lx` | кожні 100 мс |
| `cam-01` | `camera` (бонус 7, вмикається окремо) | `bytes` | раз на 10–30 с |

Кожне повідомлення містить `sensor_id`, `sensor_type`, `value`, `unit`, `location` (`lat`, `lon`) і `measured_at` (ISO 8601, UTC). Значення змінюються плавно (випадкове блукання), а з імовірністю `ANOMALY_RATE` додається стрибок, щоб обробник мав що позначати як аномалію.

Кожні `LOG_EVERY_SECONDS` емулятор пише в журнал кількість надісланих повідомлень, кількість помилок і фактичну швидкість по кожному датчику. Після завершення він друкує підсумок.

## Конфігурація

Усе задається змінними середовища (див. `.env.example`):

| Змінна | Значення |
|---|---|
| `API_URL` | адреса приймача (`terraform output -raw api_url`) |
| `API_KEY` | ключ доступу, надсилається в заголовку `x-api-key` (`terraform output -raw api_key`) |
| `TEMPERATURE_INTERVAL_MS`, `HUMIDITY_INTERVAL_MS`, `LIGHT_INTERVAL_MS` | інтервал між надсиланнями, **20–100 мс**; інше значення зупиняє запуск з помилкою |
| `DURATION_SECONDS` | скільки секунд працювати (для демо 300–600) |
| `TEMPERATURE_UNIT` | `F`, `C` або `K` |
| `ANOMALY_RATE` | частка повідомлень зі стрибком значення |
| `CAMERA_ENABLED` | `true`, щоб увімкнути камеру |
| `MAX_IN_FLIGHT` | максимум одночасних HTTP-запитів |

## Запуск у Docker

```bash
cp .env.example .env
docker build -t iot-emulator .
docker run --rm --env-file .env iot-emulator
```

Перед цим заповніть `API_URL` і `API_KEY` у `.env`. Файл `.env` у git не потрапляє.

## Запуск без Docker

```bash
python -m pip install -r requirements.txt
set -a; source .env; set +a
python emulator.py
```

## Перевірка без хмари

`local_receiver.py` — локальний приймач, який перевіряє ключ і поля тими самими правилами, що й хмарна функція, і рахує прийняті повідомлення.

```bash
API_KEY=local-key python emulator/local_receiver.py
API_URL=http://localhost:8080 API_KEY=local-key DURATION_SECONDS=15 python emulator/emulator.py
```

Команди запускаються з кореня репозиторію в двох терміналах. Для Docker на Windows і macOS адреса приймача — `http://host.docker.internal:8080`.
