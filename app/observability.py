"""Наблюдаемость сервиса: контекст запроса, JSON-логи и метрики Prometheus.

Контекст запроса
    Middleware принимает заголовок ``X-Request-ID`` (или создаёт UUID4, если
    его нет либо он некорректен), кладёт значение в contextvar и возвращает
    его в заголовке ответа. Все записи журнала внутри запроса получают этот
    request_id автоматически.

JSON Lines
    Каждая запись — одна строка JSON с полями timestamp, level, service,
    event, request_id и дополнительными полями события. Для HTTP-операции:
    method, path, status, duration_ms. Для ошибки: error_type и безопасная
    причина reason — короткий код без пользовательского ввода.

Метрики
    ``api_http_requests_total`` и ``api_http_request_duration_seconds``
    размечены только ограниченным набором меток: service, шаблон маршрута,
    method и класс статуса. Уникальные значения (request_id, message_id,
    текст) в метки не попадают — иначе число временных рядов росло бы без
    ограничений.
"""

import json
import logging
import re
import sys
import time
import uuid
from contextvars import ContextVar
from datetime import datetime, timezone

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response
from prometheus_client import (
    CONTENT_TYPE_LATEST,
    CollectorRegistry,
    Counter,
    Histogram,
    disable_created_metrics,
    generate_latest,
)

# Служебные ряды *_created (время создания счётчика) не нужны учебному
# мониторингу и только удлиняют вывод /metrics.
disable_created_metrics()

REQUEST_ID_HEADER = "X-Request-ID"
REQUEST_ID_PATTERN = re.compile(r"^[A-Za-z0-9._-]{1,128}$")
LOGGER_NAME = "notification"

request_id_var: ContextVar[str | None] = ContextVar("request_id", default=None)


# --- журнал ------------------------------------------------------------------


class JsonLinesFormatter(logging.Formatter):
    """Форматирует запись журнала в одну строку JSON."""

    def __init__(self, service: str):
        super().__init__()
        self.service = service

    def format(self, record: logging.LogRecord) -> str:
        entry = {
            "timestamp": datetime.fromtimestamp(record.created, timezone.utc).isoformat(
                timespec="milliseconds"
            ),
            "level": record.levelname,
            "service": self.service,
            "event": record.getMessage(),
            "request_id": getattr(record, "request_id", None) or request_id_var.get(),
        }
        entry.update(getattr(record, "fields", {}))
        return json.dumps(entry, ensure_ascii=False)


def setup_logging(service: str, level: str = "INFO") -> logging.Logger:
    """Настраивает логгер сервиса: JSON Lines в stdout, уровень из LOG_LEVEL."""
    logger = logging.getLogger(LOGGER_NAME)
    logger.setLevel(level.upper())
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonLinesFormatter(service))
    logger.addHandler(handler)
    return logger


def log_event(level: int, event: str, **fields) -> None:
    """Запись события с дополнительными полями."""
    logging.getLogger(LOGGER_NAME).log(
        level, event, extra={"fields": fields, "request_id": request_id_var.get()}
    )


# --- метрики -----------------------------------------------------------------


class Metrics:
    """Метрики одного экземпляра приложения в собственном реестре."""

    def __init__(self, service: str):
        self.service = service
        self.registry = CollectorRegistry()
        self.http_requests = Counter(
            "api_http_requests_total",
            "HTTP-запросы по маршруту, методу и классу статуса",
            ["service", "route", "method", "status_class"],
            registry=self.registry,
        )
        self.http_duration = Histogram(
            "api_http_request_duration_seconds",
            "Длительность обработки HTTP-запроса",
            ["service", "route", "method"],
            registry=self.registry,
        )
        self.notification_requests = Counter(
            "notification_requests_total",
            "Результаты обработки POST /notifications",
            ["outcome"],
            registry=self.registry,
        )
        self.files_created = Counter(
            "notification_files_created_total",
            "Реально созданные файлы сообщений",
            registry=self.registry,
        )
        # Ряды outcome видны в /metrics сразу, со значением 0.
        for outcome in ("created", "duplicate", "conflict", "error"):
            self.notification_requests.labels(outcome=outcome)

    def render(self) -> Response:
        return Response(generate_latest(self.registry), media_type=CONTENT_TYPE_LATEST)


# --- middleware --------------------------------------------------------------


def resolve_request_id(value: str | None) -> str:
    """Принятый X-Request-ID или новый UUID4, если заголовка нет или он небезопасен."""
    if value and REQUEST_ID_PATTERN.fullmatch(value):
        return value
    return str(uuid.uuid4())


def error_type_for(status: int) -> str | None:
    if status < 400:
        return None
    if status < 500:
        return "user"
    if status in (502, 504):
        return "integration"
    if status == 503:
        return "system"
    return "program"


def route_template(request: Request) -> str:
    """Шаблон маршрута вместо фактического пути: число рядов ограничено."""
    route = request.scope.get("route")
    return getattr(route, "path", None) or "unmatched"


def install_observability(app: FastAPI, metrics: Metrics) -> None:
    """Подключает middleware контекста, журнала и метрик и маршрут /metrics."""

    @app.get("/metrics", include_in_schema=False)
    def metrics_endpoint() -> Response:
        return metrics.render()

    @app.middleware("http")
    async def observe(request: Request, call_next):
        request_id = resolve_request_id(request.headers.get(REQUEST_ID_HEADER))
        token = request_id_var.set(request_id)
        request.state.request_id = request_id
        started = time.perf_counter()
        try:
            try:
                response = await call_next(request)
            except Exception as error:  # программная ошибка: тело без подробностей
                log_event(
                    logging.ERROR,
                    "unhandled_exception",
                    error_type="program",
                    reason=type(error).__name__,
                )
                response = JSONResponse(
                    status_code=500,
                    content={"status": "error", "detail": "внутренняя ошибка сервиса"},
                )
            duration = time.perf_counter() - started
            route = route_template(request)
            if route != "/metrics":
                metrics.http_requests.labels(
                    metrics.service, route, request.method, f"{response.status_code // 100}xx"
                ).inc()
                metrics.http_duration.labels(metrics.service, route, request.method).observe(
                    duration
                )

            error_type = getattr(request.state, "error_type", None) or error_type_for(
                response.status_code
            )
            fields = {
                "method": request.method,
                "path": request.url.path,
                "status": response.status_code,
                "duration_ms": round(duration * 1000, 2),
            }
            if error_type:
                fields["error_type"] = error_type
                fields["reason"] = getattr(request.state, "reason", None) or f"http_{response.status_code}"
                log_event(logging.ERROR, "http_request", **fields)
            elif route != "/metrics":
                log_event(logging.INFO, "http_request", **fields)
            response.headers[REQUEST_ID_HEADER] = request_id
            return response
        finally:
            request_id_var.reset(token)
