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

`GET /health` — процесс жив и отвечает. Документация: `/docs`, `/openapi.json`.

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

## Конфигурация

| Переменная | По умолчанию | Назначение |
| --- | --- | --- |
| `DATA_DIR` | `<корень>/var` (в образе `/app/var`) | общий каталог состояния |
| `MESSAGE_DIR` | `$DATA_DIR/messages` | файлы сообщений |
| `PROCESSED_IDS_PATH` | `$DATA_DIR/processed_ids.json` | реестр обработанных ID |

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
состояния после перезапуска приложения. Каждый тест работает во временном
каталоге.
