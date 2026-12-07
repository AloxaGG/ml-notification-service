"""HTTP-сервис уведомлений.

Запуск:
    python -m uvicorn app.main:app --port 8021

Маршруты:
    POST /notifications — сохранить сообщение (идемпотентно по message_id);
    GET  /health        — процесс жив и отвечает;
    GET  /docs, /openapi.json — документация.
"""

from fastapi import FastAPI, Response, status
from fastapi.responses import JSONResponse

from app.config import SERVICE_NAME, Settings
from app.schemas import (
    ErrorResponse,
    HealthResponse,
    NotificationRequest,
    NotificationResponse,
)
from app.storage import CREATED, MessageConflict, MessageStorage

DESCRIPTION = """
Сервис принимает сообщения и сохраняет каждое в отдельный текстовый файл.
Внешняя доставка не выполняется.

Повторный запрос с тем же `message_id` и тем же содержимым не создаёт второй
файл (ответ `duplicate`), а с другим содержимым — отклоняется с кодом 409.
"""


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings.from_env()
    storage = MessageStorage(settings.message_dir, settings.processed_ids_path)

    app = FastAPI(title="Notification Service", description=DESCRIPTION, version="1.0.0")
    app.state.settings = settings
    app.state.storage = storage

    @app.get("/health", response_model=HealthResponse, tags=["service"])
    def health() -> HealthResponse:
        """Процесс жив и HTTP-приложение отвечает."""
        return HealthResponse(status="ok")

    @app.post(
        "/notifications",
        response_model=NotificationResponse,
        status_code=status.HTTP_201_CREATED,
        tags=["notifications"],
        summary="Сохранить сообщение",
        responses={
            200: {"model": NotificationResponse, "description": "Повтор: файл уже создан"},
            409: {"model": ErrorResponse, "description": "Тот же message_id, другое содержимое"},
        },
    )
    def create_notification(request: NotificationRequest, response: Response):
        try:
            result = storage.save(request.message_id, request.text, request.recipient)
        except MessageConflict as error:
            return JSONResponse(
                status_code=status.HTTP_409_CONFLICT,
                content={"status": "conflict", "detail": str(error)},
            )
        if result.status != CREATED:
            response.status_code = status.HTTP_200_OK
        return NotificationResponse(
            status=result.status, message_id=result.message_id, filename=result.filename
        )

    return app


app = create_app()
__all__ = ["app", "create_app", "SERVICE_NAME"]
