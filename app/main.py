"""HTTP-сервис уведомлений.

Запуск:
    python -m uvicorn app.main:app --port 8021 --no-access-log

Маршруты:
    POST /notifications — сохранить сообщение (идемпотентно по message_id);
    GET  /health        — процесс жив и отвечает (ничего не проверяет снаружи);
    GET  /ready         — хранилище доступно и сервис может принять запрос;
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
    ReadyResponse,
)
from app.storage import CREATED, MessageConflict, MessageStorage, StorageUnavailable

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
    storage = MessageStorage(
        settings.message_dir, settings.processed_ids_path, mode=settings.storage_mode
    )
    storage.prepare()
    # Фактические параметры видны только при LOG_LEVEL=DEBUG: так проверяется,
    # что файл настроек (env_file из Ansible) действительно дошёл до процесса.
    log_event(logging.DEBUG, "settings_loaded", log_level=settings.log_level.upper(),
              message_dir=str(settings.message_dir),
              processed_ids_path=str(settings.processed_ids_path),
              storage_mode=settings.storage_mode)
    metrics = Metrics(SERVICE_NAME)

    app = FastAPI(title="Notification Service", description=DESCRIPTION, version="1.3.0")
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

    if settings.storage_mode != "normal":
        log_event(logging.WARNING, "storage_mode", mode=settings.storage_mode)

    @app.get("/health", response_model=HealthResponse, tags=["service"])
    def health() -> HealthResponse:
        """Процесс жив и HTTP-приложение отвечает.

        Не обращается к хранилищу и другим сервисам и ничего не создаёт:
        отказ хранилища ухудшает готовность (/ready), но не «живость».
        """
        return HealthResponse(status="ok")

    @app.get(
        "/ready",
        response_model=ReadyResponse,
        tags=["service"],
        responses={503: {"model": ReadyResponse, "description": "Хранилище недоступно"}},
    )
    def ready(http_request: Request):
        """Готов ли сервис принять POST /notifications.

        Проверяет каталог сообщений и реестр обработанных ID без записи
        файлов. В ответе 503 — только короткий код причины; путь и
        подробности уходят в журнал.
        """
        try:
            storage.check_ready()
        except StorageUnavailable as error:
            http_request.state.error_type = "system"
            http_request.state.reason = error.reason
            log_event(logging.WARNING, "readiness_failed", reason=error.reason, detail=str(error))
            return JSONResponse(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                content={"status": "not_ready", "reason": error.reason},
            )
        return ReadyResponse(status="ready")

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
            503: {"model": ErrorResponse, "description": "Хранилище недоступно"},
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
        except StorageUnavailable as error:
            metrics.notification_requests.labels(outcome="error").inc()
            http_request.state.error_type = "system"
            http_request.state.reason = error.reason
            log_event(
                logging.ERROR,
                "notification_failed",
                message_id=message_id,
                error_type="system",
                reason=error.reason,
            )
            return JSONResponse(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                content={
                    "status": "error",
                    "reason": error.reason,
                    "detail": "хранилище сообщений недоступно, сообщение не сохранено",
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
