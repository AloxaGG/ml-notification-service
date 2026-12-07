"""HTTP-сервис уведомлений.

Запуск:
    python -m uvicorn app.main:app --port 8021 --no-access-log

Маршруты:
    POST /notifications — сохранить сообщение (идемпотентно по message_id);
    GET  /health        — процесс жив и отвечает;
    GET  /metrics       — метрики в формате Prometheus;
    GET  /docs, /openapi.json — документация.

Журнал пишется в stdout в формате JSON Lines (см. app/observability.py),
поэтому стандартный access-лог uvicorn отключается флагом --no-access-log.
"""

import logging

from fastapi import FastAPI, Request, Response, status
from fastapi.exceptions import RequestValidationError
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.responses import JSONResponse

from app.config import SERVICE_NAME, Settings
from app.observability import Metrics, install_observability, log_event, setup_logging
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

NOTIFICATIONS_PATH = "/notifications"


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings.from_env()
    setup_logging(SERVICE_NAME, settings.log_level)
    storage = MessageStorage(settings.message_dir, settings.processed_ids_path)
    metrics = Metrics(SERVICE_NAME)

    app = FastAPI(title="Notification Service", description=DESCRIPTION, version="1.1.0")
    app.state.settings = settings
    app.state.storage = storage
    app.state.metrics = metrics
    install_observability(app, metrics)

    @app.exception_handler(RequestValidationError)
    async def on_validation_error(request: Request, exc: RequestValidationError):
        """Некорректный запрос на /notifications — outcome=error, без текста в журнале."""
        if request.url.path == NOTIFICATIONS_PATH:
            metrics.notification_requests.labels(outcome="error").inc()
            request.state.reason = "invalid_request"
        return await request_validation_exception_handler(request, exc)

    @app.get("/health", response_model=HealthResponse, tags=["service"])
    def health() -> HealthResponse:
        """Процесс жив и HTTP-приложение отвечает."""
        return HealthResponse(status="ok")

    @app.post(
        NOTIFICATIONS_PATH,
        response_model=NotificationResponse,
        status_code=status.HTTP_201_CREATED,
        tags=["notifications"],
        summary="Сохранить сообщение",
        responses={
            200: {"model": NotificationResponse, "description": "Повтор: файл уже создан"},
            409: {"model": ErrorResponse, "description": "Тот же message_id, другое содержимое"},
            500: {"model": ErrorResponse, "description": "Хранилище не приняло запись"},
        },
    )
    def create_notification(
        request: NotificationRequest, http_request: Request, response: Response
    ):
        message_id = str(request.message_id)
        try:
            result = storage.save(request.message_id, request.text, request.recipient)
        except MessageConflict:
            metrics.notification_requests.labels(outcome="conflict").inc()
            http_request.state.reason = "message_id_conflict"
            log_event(
                logging.ERROR,
                "notification_conflict",
                message_id=message_id,
                error_type="user",
                reason="message_id_conflict",
            )
            return JSONResponse(
                status_code=status.HTTP_409_CONFLICT,
                content={
                    "status": "conflict",
                    "detail": f"message_id {message_id} уже обработан с другим содержимым",
                },
            )
        except OSError as error:
            metrics.notification_requests.labels(outcome="error").inc()
            http_request.state.error_type = "system"
            http_request.state.reason = "storage_write_failed"
            log_event(
                logging.ERROR,
                "notification_failed",
                message_id=message_id,
                error_type="system",
                reason="storage_write_failed",
                os_error=type(error).__name__,
            )
            return JSONResponse(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                content={"status": "error", "detail": "не удалось сохранить сообщение"},
            )

        if result.status == CREATED:
            metrics.notification_requests.labels(outcome="created").inc()
            metrics.files_created.inc()
            log_event(logging.INFO, "notification_created", message_id=message_id,
                      filename=result.filename)
        else:
            metrics.notification_requests.labels(outcome="duplicate").inc()
            log_event(logging.WARNING, "notification_duplicate", message_id=message_id,
                      filename=result.filename)
            response.status_code = status.HTTP_200_OK
        return NotificationResponse(
            status=result.status, message_id=result.message_id, filename=result.filename
        )

    return app


app = create_app()
__all__ = ["app", "create_app", "SERVICE_NAME"]
