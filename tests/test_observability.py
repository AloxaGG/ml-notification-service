"""JSON-журнал, X-Request-ID и метрики сервиса уведомлений."""

import json
import logging
import uuid

from prometheus_client.parser import text_string_to_metric_families

from fastapi.testclient import TestClient

from app.config import SERVICE_NAME, Settings
from app.main import create_app
from app.observability import LOGGER_NAME, JsonLinesFormatter

MESSAGE_ID = "d290f1ee-6c54-4b01-90e6-d701748f0851"
PAYLOAD = {"message_id": MESSAGE_ID, "text": "Предсказание готово"}


def json_logs(caplog):
    formatter = JsonLinesFormatter(SERVICE_NAME)
    return [
        json.loads(formatter.format(record))
        for record in caplog.records
        if record.name == LOGGER_NAME
    ]


def metric(client, name, **labels):
    """Значение одного ряда метрики из ответа GET /metrics."""
    text = client.get("/metrics").text
    for family in text_string_to_metric_families(text):
        for sample in family.samples:
            if sample.name == name and all(sample.labels.get(k) == v for k, v in labels.items()):
                return sample.value
    return 0.0


# --- X-Request-ID ------------------------------------------------------------


def test_request_id_is_accepted_and_returned(client):
    response = client.post("/notifications", json=PAYLOAD, headers={"X-Request-ID": "req-123"})

    assert response.headers["X-Request-ID"] == "req-123"


def test_request_id_is_generated_when_missing(client):
    response = client.get("/health")

    assert uuid.UUID(response.headers["X-Request-ID"]).version == 4


def test_unsafe_request_id_is_replaced(client):
    response = client.get("/health", headers={"X-Request-ID": "bad id\nwith newline"})

    assert response.headers["X-Request-ID"] != "bad id\nwith newline"
    uuid.UUID(response.headers["X-Request-ID"])


# --- журнал ------------------------------------------------------------------


def test_log_lines_are_json_with_required_fields(client, caplog):
    caplog.set_level(logging.INFO, logger=LOGGER_NAME)

    client.post("/notifications", json=PAYLOAD, headers={"X-Request-ID": "req-log-1"})

    logs = json_logs(caplog)
    access = [entry for entry in logs if entry["event"] == "http_request"][0]
    assert {"timestamp", "level", "service", "event", "request_id"} <= set(access)
    assert access["service"] == "notification-service"
    assert access["request_id"] == "req-log-1"
    assert access["method"] == "POST"
    assert access["path"] == "/notifications"
    assert access["status"] == 201
    assert access["duration_ms"] >= 0
    created = [entry for entry in logs if entry["event"] == "notification_created"][0]
    assert created["level"] == "INFO"
    assert created["request_id"] == "req-log-1"


def test_duplicate_is_logged_as_warning(client, caplog):
    client.post("/notifications", json=PAYLOAD)
    caplog.clear()
    caplog.set_level(logging.INFO, logger=LOGGER_NAME)

    client.post("/notifications", json=PAYLOAD, headers={"X-Request-ID": "req-dup"})

    duplicate = [e for e in json_logs(caplog) if e["event"] == "notification_duplicate"][0]
    assert duplicate["level"] == "WARNING"
    assert duplicate["request_id"] == "req-dup"


def test_conflict_is_logged_as_user_error_without_text(client, caplog):
    client.post("/notifications", json=PAYLOAD)
    caplog.set_level(logging.INFO, logger=LOGGER_NAME)

    client.post("/notifications", json={**PAYLOAD, "text": "секретный другой текст"})

    errors = [e for e in json_logs(caplog) if e["level"] == "ERROR"]
    assert errors and all(e["error_type"] == "user" for e in errors)
    assert {e["reason"] for e in errors} == {"message_id_conflict"}
    assert "секретный" not in caplog.text


# --- метрики -----------------------------------------------------------------


def test_metrics_endpoint_uses_prometheus_format(client):
    response = client.get("/metrics")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/plain")
    assert "# TYPE api_http_requests_total counter" in response.text
    assert "# TYPE api_http_request_duration_seconds histogram" in response.text
    assert 'notification_requests_total{outcome="duplicate"} 0.0' in response.text


def test_counters_follow_created_duplicate_and_conflict(client, message_files):
    client.post("/notifications", json=PAYLOAD)
    client.post("/notifications", json=PAYLOAD)
    client.post("/notifications", json={**PAYLOAD, "text": "другой"})

    assert metric(client, "notification_requests_total", outcome="created") == 1
    assert metric(client, "notification_requests_total", outcome="duplicate") == 1
    assert metric(client, "notification_requests_total", outcome="conflict") == 1
    assert metric(client, "notification_files_created_total") == 1
    assert message_files() == [f"{MESSAGE_ID}.txt"]
    assert metric(
        client, "api_http_requests_total",
        service="notification-service", route="/notifications", method="POST", status_class="4xx",
    ) == 1
    assert metric(
        client, "api_http_requests_total",
        service="notification-service", route="/notifications", method="POST", status_class="2xx",
    ) == 2


def test_invalid_request_counts_as_error_outcome(client):
    client.post("/notifications", json={"message_id": "../../etc/passwd", "text": "x"})

    assert metric(client, "notification_requests_total", outcome="error") == 1


def test_labels_contain_no_unique_values(client):
    client.post("/notifications", json=PAYLOAD, headers={"X-Request-ID": "req-unique-777"})
    client.get(f"/no/such/path/{MESSAGE_ID}")

    text = client.get("/metrics").text
    label_lines = [line for line in text.splitlines() if "{" in line and not line.startswith("#")]
    assert label_lines
    for line in label_lines:
        assert MESSAGE_ID not in line
        assert "req-unique-777" not in line
        assert "Предсказание" not in line
    assert 'route="unmatched"' in text


# --- уровень журнала ---------------------------------------------------------


def test_debug_level_logs_effective_settings(settings, caplog):
    debug = Settings(message_dir=settings.message_dir,
                     processed_ids_path=settings.processed_ids_path, log_level="debug")
    with TestClient(create_app(debug)):
        pass

    (entry,) = [e for e in json_logs(caplog) if e["event"] == "settings_loaded"]
    assert entry["level"] == "DEBUG"
    assert entry["log_level"] == "DEBUG"
    assert entry["message_dir"] == str(settings.message_dir)
    assert entry["processed_ids_path"] == str(settings.processed_ids_path)


def test_info_level_hides_debug_settings(settings, caplog):
    with TestClient(create_app(settings)):
        pass

    assert not [e for e in json_logs(caplog) if e["event"] == "settings_loaded"]
