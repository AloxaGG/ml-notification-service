"""HTTP-контракт сервиса уведомлений."""

import uuid

from pydantic import BaseModel, ConfigDict, Field


class NotificationRequest(BaseModel):
    """Сообщение для сохранения. message_id — UUID, строго проверяется Pydantic."""

    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "examples": [
                {
                    "message_id": "d290f1ee-6c54-4b01-90e6-d701748f0851",
                    "text": "Предсказание готово",
                }
            ]
        },
    )

    message_id: uuid.UUID = Field(description="идентификатор сообщения (UUID)")
    text: str = Field(min_length=1, max_length=4000, description="текст сообщения")
    recipient: str | None = Field(
        default=None, max_length=200, description="получатель (необязательно)"
    )


class NotificationResponse(BaseModel):
    """Результат обработки: created — новый файл, duplicate — повтор без нового файла."""

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "status": "created",
                    "message_id": "d290f1ee-6c54-4b01-90e6-d701748f0851",
                    "filename": "d290f1ee-6c54-4b01-90e6-d701748f0851.txt",
                }
            ]
        }
    )

    status: str = Field(description="created или duplicate")
    message_id: str
    filename: str = Field(description="имя файла сообщения (исходного при повторе)")


class ErrorResponse(BaseModel):
    status: str = Field(description="машиночитаемый код ошибки")
    detail: str = Field(description="сообщение для человека")
    reason: str | None = Field(default=None, description="код причины (для 503)")


class HealthResponse(BaseModel):
    status: str


class ReadyResponse(BaseModel):
    """Готовность обслуживать запросы. reason — короткий код при отказе."""

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {"status": "ready"},
                {"status": "not_ready", "reason": "storage_unavailable"},
            ]
        }
    )

    status: str = Field(description="ready или not_ready")
    reason: str | None = Field(default=None, description="код причины, если not_ready")
