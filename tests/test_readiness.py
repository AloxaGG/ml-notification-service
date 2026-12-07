"""Health, readiness и учебный отказ хранилища (NOTIFICATION_STORAGE_MODE=unavailable)."""

import json
import logging

import pytest
from fastapi.testclient import TestClient

from app.config import SERVICE_NAME, Settings
from app.main import create_app
from app.observability import LOGGER_NAME, JsonLinesFormatter

MESSAGE_ID = "d290f1ee-6c54-4b01-90e6-d701748f0851"
PAYLOAD = {"message_id": MESSAGE_ID, "text": "Предсказание готово"}


def metric_value(client, line_prefix):
    for line in client.get("/metrics").text.splitlines():
        if line.startswith(line_prefix):
            return float(line.rsplit(" ", 1)[1])
    return 0.0


def snapshot(settings):
    """Состояние каталога данных: имена файлов и содержимое реестра."""
    files = sorted(p.name for p in settings.message_dir.glob("*")) if settings.message_dir.exists() else []
    registry = (
        settings.processed_ids_path.read_text(encoding="utf-8")
        if settings.processed_ids_path.exists() else None
    )
    return files, registry


# --- health ------------------------------------------------------------------


def test_health_is_ok_in_normal_mode(client):
    assert client.get("/health").status_code == 200


def test_health_is_ok_when_storage_unavailable(unavailable_client):
    response = unavailable_client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


# --- readiness ---------------------------------------------------------------


def test_ready_in_normal_mode(client):
    response = client.get("/ready")

    assert response.status_code == 200
    assert response.json()["status"] == "ready"


def test_not_ready_when_storage_unavailable(unavailable_client):
    response = unavailable_client.get("/ready")

    assert response.status_code == 503
    assert response.json() == {"status": "not_ready", "reason": "storage_unavailable"}


def test_ready_response_does_not_leak_paths(tmp_path):
    """Каталог исчез после запуска: 503 с кодом причины, без пути в ответе."""
    settings = Settings(
        message_dir=tmp_path / "messages", processed_ids_path=tmp_path / "processed_ids.json"
    )
    with TestClient(create_app(settings)) as client:
        settings.message_dir.rmdir()
        response = client.get("/ready")

    assert response.status_code == 503
    assert response.json()["reason"] == "storage_unavailable"
    assert str(tmp_path) not in response.text
    assert "messages" not in response.text


def test_ready_reports_unreadable_registry(client, settings):
    settings.processed_ids_path.write_text("{не json", encoding="utf-8")

    response = client.get("/ready")

    assert response.status_code == 503
    assert response.json()["reason"] == "registry_unreadable"


def test_readiness_has_no_side_effects(client, settings):
    client.post("/notifications", json=PAYLOAD)
    before = snapshot(settings)

    for _ in range(3):
        client.get("/ready")
        client.get("/health")

    assert snapshot(settings) == before


# --- учебный отказ -------------------------------------------------------------


def test_post_in_unavailable_mode_returns_503_and_writes_nothing(
    unavailable_client, unavailable_settings
):
    response = unavailable_client.post("/notifications", json=PAYLOAD)

    assert response.status_code == 503
    assert response.json()["reason"] == "storage_unavailable"
    assert snapshot(unavailable_settings) == ([], None)


def test_failure_increases_error_but_not_created_files(unavailable_client):
    unavailable_client.post("/notifications", json=PAYLOAD)
    unavailable_client.post("/notifications", json=PAYLOAD)

    assert metric_value(unavailable_client, 'notification_requests_total{outcome="error"}') == 2
    assert metric_value(unavailable_client, 'notification_requests_total{outcome="created"}') == 0
    assert metric_value(unavailable_client, "notification_files_created_total") == 0
    assert metric_value(
        unavailable_client,
        'api_http_requests_total{method="POST",route="/notifications",'
        'service="notification-service",status_class="5xx"}',
    ) == 2


def test_failure_is_logged_as_system_error_with_request_id(unavailable_client, caplog):
    caplog.set_level(logging.INFO, logger=LOGGER_NAME)

    unavailable_client.post(
        "/notifications", json=PAYLOAD, headers={"X-Request-ID": "lab13-fail-1"}
    )

    formatter = JsonLinesFormatter(SERVICE_NAME)
    entries = [json.loads(formatter.format(r)) for r in caplog.records if r.name == LOGGER_NAME]
    errors = [e for e in entries if e["level"] == "ERROR"]
    assert {e["event"] for e in errors} == {"notification_failed", "http_request"}
    for entry in errors:
        assert entry["request_id"] == "lab13-fail-1"
        assert entry["error_type"] == "system"
        assert entry["reason"] == "storage_unavailable"


def test_existing_data_is_kept_and_served_after_recovery(settings, unavailable_settings):
    """Отказ не портит данные: после возврата в normal повтор — duplicate."""
    with TestClient(create_app(settings)) as normal:
        assert normal.post("/notifications", json=PAYLOAD).status_code == 201
    with TestClient(create_app(unavailable_settings)) as broken:
        assert broken.post("/notifications", json=PAYLOAD).status_code == 503
    with TestClient(create_app(settings)) as recovered:
        response = recovered.post("/notifications", json=PAYLOAD)

    assert response.json()["status"] == "duplicate"
    assert snapshot(settings)[0] == [f"{MESSAGE_ID}.txt"]


def test_unknown_storage_mode_is_rejected(tmp_path):
    with pytest.raises(ValueError):
        Settings(message_dir=tmp_path, processed_ids_path=tmp_path / "p.json", storage_mode="broken")
