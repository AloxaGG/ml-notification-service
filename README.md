# ML Notification Service

[![CI](https://github.com/AloxaGG/ml-notification-service/actions/workflows/ci.yaml/badge.svg)](https://github.com/AloxaGG/ml-notification-service/actions/workflows/ci.yaml)

Отдельный HTTP-сервис уведомлений для учебного проекта
[ml-integration-lab](https://github.com/AloxaGG/ml-integration-lab)
(дисциплина «Разработка и интеграция», практические работы 11–17).

Сервис принимает сообщение и сохраняет его в отдельный текстовый файл.
Внешняя доставка (почта, push, SMS) не выполняется. Повторная обработка
одного `message_id` исключена: повтор не создаёт второй файл, а попытка
переиспользовать идентификатор с другим содержимым отклоняется.

## Быстрый старт

```bash
python -m venv .venv && .venv/Scripts/Activate.ps1   # Linux/macOS: source .venv/bin/activate
pip install -r requirements.txt
pytest
python -m uvicorn app.main:app --port 8021
```

## HTTP-контракт

```http
POST /notifications
Content-Type: application/json

{
  "message_id": "d290f1ee-6c54-4b01-90e6-d701748f0851",
  "text": "Предсказание готово",
  "recipient": "необязательно"
}
```

| Ситуация | Ответ | Файлы |
| --- | --- | --- |
| Первый запрос | `201 Created`, `{"status":"created","message_id":…,"filename":…}` | создаётся один файл |
| Повтор того же запроса | `200 OK`, `status=duplicate`, имя **исходного** файла | новый файл не создаётся |
| Тот же `message_id`, другой текст или получатель | `409 Conflict`, `{"status":"conflict","detail":…}` | новый файл не создаётся, реестр не меняется |
| `message_id` не UUID, пустой текст, лишние поля | `422` | файлов нет |

`GET /health` — процесс жив и отвечает, `GET /ready` — готовность хранилища, `GET /metrics` — метрики Prometheus. Документация: `/docs`, `/openapi.json`.

## Хранилище и идемпотентность

```text
var/
├── messages/
│   └── d290f1ee-6c54-4b01-90e6-d701748f0851.txt   # одно сообщение — один файл
└── processed_ids.json                              # реестр обработанных message_id
```

Файл сообщения:

```text
message_id: d290f1ee-6c54-4b01-90e6-d701748f0851
created_at: 2026-12-07T17:40:00+00:00

Предсказание готово
```

Реестр хранит для каждого идентификатора имя файла, время обработки и
SHA-256 содержимого (`text` + `recipient`). Решение принимается по реестру:

- идентификатора нет → файл создаётся, ID записывается в реестр (`created`);
- идентификатор есть и отпечаток совпадает → `duplicate`, возвращается имя исходного файла;
- идентификатор есть, отпечаток другой → `409 Conflict`.

**Безопасность пути.** `message_id` объявлен в схеме как `uuid.UUID`: Pydantic
отклоняет всё, что не является UUID (`../../etc/passwd`, `message-1`, пустую
строку). Имя файла строится из канонической формы UUID — только `[0-9a-f-]`,
поэтому выйти за пределы каталога сообщений невозможно. `D290F1EE-…` и
`d290f1ee-…` — один и тот же идентификатор.

**Конкурентность.** Проверка реестра и запись выполняются под
`threading.Lock`; файлы пишутся через временный файл и `os.replace`. Сервис
рассчитан на один процесс (одну реплику).

## Журнал и метрики

Сервис пишет журнал в stdout в формате JSON Lines и отдаёт метрики Prometheus
на `GET /metrics` (модуль [`app/observability.py`](app/observability.py)).

Заголовок `X-Request-ID` принимается от сервиса предсказаний (или создаётся
UUID4), возвращается в ответе и попадает в каждую запись журнала — так записи
двух сервисов связываются по одному `request_id`.

```json
{"timestamp":"2026-12-07T18:30:01.120+00:00","level":"WARNING","service":"notification-service","event":"notification_duplicate","request_id":"req-p12-1","message_id":"d290f1ee-6c54-4b01-90e6-d701748f0851","filename":"d290f1ee-6c54-4b01-90e6-d701748f0851.txt"}
```

| Событие | Уровень |
| --- | --- |
| `settings_loaded` — фактические пути и режим хранилища при запуске | DEBUG |
| `notification_created`, `http_request` (успех) | INFO |
| `notification_duplicate` — повтор без нового файла | WARNING |
| `notification_conflict` (`error_type=user`), `notification_failed` (`error_type=system`), `http_request` со статусом ≥ 400 | ERROR |

Текст сообщения в журнал не пишется — только `message_id`, имя файла и коды причин.

| Метрика | Метки |
| --- | --- |
| `api_http_requests_total` | `service`, `route`, `method`, `status_class` |
| `api_http_request_duration_seconds` (гистограмма) | `service`, `route`, `method` |
| `notification_requests_total` | `outcome`: created, duplicate, conflict, error |
| `notification_files_created_total` | — |

`request_id`, `message_id` и текст в метки не попадают. Уровень журнала —
`LOG_LEVEL` (по умолчанию INFO). Access-лог uvicorn отключается флагом
`--no-access-log`:

```bash
python -m uvicorn app.main:app --host 127.0.0.1 --port 8021 --no-access-log
```

## Health, readiness и учебный отказ

| Endpoint | Ответ |
| --- | --- |
| `GET /health` | всегда 200 `{"status":"ok"}`, пока процесс жив; хранилище не проверяет |
| `GET /ready` | 200 `{"status":"ready"}`, если каталог сообщений и каталог реестра доступны на запись, а реестр читается; иначе 503 `{"status":"not_ready","reason":…}` |

Проверка готовности ничего не создаёт и не меняет: файлы сообщений и
`processed_ids.json` не трогаются, каталоги создаются один раз при запуске
сервиса. В ответе 503 — только код причины (`storage_unavailable`,
`registry_unreadable`), путь к каталогу остаётся в журнале (событие
`readiness_failed`).

`NOTIFICATION_STORAGE_MODE=unavailable` — учебный отказ без изменения прав
Windows и системной конфигурации:

- `/health` — 200, `/ready` — 503 `storage_unavailable`;
- `POST /notifications` — 503 `storage_unavailable`, файл и реестр не меняются;
- журнал: `notification_failed` уровня ERROR с `error_type=system`;
- метрики: растут `notification_requests_total{outcome="error"}` и
  `status_class="5xx"`, `notification_files_created_total` не меняется.

```bash
NOTIFICATION_STORAGE_MODE=unavailable python -m uvicorn app.main:app --host 127.0.0.1 --port 8021 --no-access-log
```

## Конфигурация

| Переменная | По умолчанию | Назначение |
| --- | --- | --- |
| `DATA_DIR` | `<корень>/var` (в образе `/app/var`) | общий каталог состояния |
| `MESSAGE_DIR` | `$DATA_DIR/messages` | файлы сообщений |
| `PROCESSED_IDS_PATH` | `$DATA_DIR/processed_ids.json` | реестр обработанных ID |
| `LOG_LEVEL` | `INFO` | уровень JSON-журнала |
| `NOTIFICATION_STORAGE_MODE` | `normal` | `unavailable` — учебный отказ хранилища |

Оба пути по умолчанию лежат в `DATA_DIR`: в контейнере достаточно подключить к
`/app/var` один том, чтобы сохранить и сообщения, и реестр.

## Docker

```bash
docker build -t ml-notify:local .
docker run -d --name notify -p 8021:8001 -v notify-data:/app/var ml-notify:local
```

## Проверка идемпотентности вручную

```bash
python -m uvicorn app.main:app --port 8021
ID=d290f1ee-6c54-4b01-90e6-d701748f0851
curl -i -X POST http://127.0.0.1:8021/notifications -H "Content-Type: application/json" \
  -d "{\"message_id\":\"$ID\",\"text\":\"Предсказание готово\"}"     # 201 created
curl -i -X POST http://127.0.0.1:8021/notifications -H "Content-Type: application/json" \
  -d "{\"message_id\":\"$ID\",\"text\":\"Предсказание готово\"}"     # 200 duplicate
curl -i -X POST http://127.0.0.1:8021/notifications -H "Content-Type: application/json" \
  -d "{\"message_id\":\"$ID\",\"text\":\"Другой текст\"}"            # 409 conflict
ls var/messages                                                     # один файл
```

## Тесты

`tests/test_notifications.py`: первый запрос (файл и запись в реестре),
повтор (`duplicate`, список файлов не меняется), конфликт (409, файл и реестр
не меняются), небезопасные `message_id`, неверное тело запроса, сохранение
состояния после перезапуска приложения. `tests/test_observability.py`:
`X-Request-ID`, поля JSON-журнала и уровни событий, формат `/metrics`, рост
счётчиков outcome и отсутствие уникальных значений в метках.
`tests/test_readiness.py`: `/health` и `/ready` в обычном и отказном режимах,
отсутствие побочных эффектов readiness, 503 без файлов, рост `outcome=error`,
ERROR с `error_type=system` и `request_id`, сохранность данных после отказа. Каждый тест
работает во временном каталоге и с собственным реестром метрик.
