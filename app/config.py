"""Настройки сервиса уведомлений.

Все параметры читаются из переменных окружения при создании приложения,
поэтому один и тот же код запускается локально, в контейнере и в тестах.

| Переменная            | По умолчанию                      | Назначение                        |
| --------------------- | --------------------------------- | --------------------------------- |
| DATA_DIR              | <корень проекта>/var              | общий каталог состояния сервиса   |
| MESSAGE_DIR           | $DATA_DIR/messages                | файлы сообщений                   |
| PROCESSED_IDS_PATH    | $DATA_DIR/processed_ids.json      | реестр обработанных message_id    |
| LOG_LEVEL             | INFO                              | уровень JSON-журнала              |
| NOTIFICATION_STORAGE_MODE | normal                        | unavailable — учебный отказ       |
|                       |                                   | хранилища (практика 13)           |

Оба пути по умолчанию лежат внутри DATA_DIR: в контейнере достаточно
подключить к нему один том, чтобы сохранить и сообщения, и реестр.
"""

import os
from dataclasses import dataclass
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SERVICE_NAME = "notification-service"
STORAGE_MODES = ("normal", "unavailable")


@dataclass(frozen=True)
class Settings:
    message_dir: Path
    processed_ids_path: Path
    log_level: str = "INFO"
    storage_mode: str = "normal"

    def __post_init__(self):
        if self.storage_mode not in STORAGE_MODES:
            raise ValueError(
                f"NOTIFICATION_STORAGE_MODE должен быть одним из {STORAGE_MODES}"
            )

    @classmethod
    def from_env(cls) -> "Settings":
        data_dir = Path(os.getenv("DATA_DIR") or PROJECT_ROOT / "var")
        return cls(
            message_dir=Path(os.getenv("MESSAGE_DIR") or data_dir / "messages"),
            processed_ids_path=Path(
                os.getenv("PROCESSED_IDS_PATH") or data_dir / "processed_ids.json"
            ),
            log_level=os.getenv("LOG_LEVEL") or "INFO",
            storage_mode=(os.getenv("NOTIFICATION_STORAGE_MODE") or "normal").lower(),
        )
