"""Сценарии HTTP-контракта: первый запрос, повтор, конфликт, проверка message_id."""

import json

import pytest

MESSAGE_ID = "d290f1ee-6c54-4b01-90e6-d701748f0851"
PAYLOAD = {"message_id": MESSAGE_ID, "text": "Предсказание готово"}


def test_first_request_creates_one_file(client, message_files, settings):
    response = client.post("/notifications", json=PAYLOAD)

    assert response.status_code == 201
    body = response.json()
    assert body == {
        "status": "created",
        "message_id": MESSAGE_ID,
        "filename": f"{MESSAGE_ID}.txt",
    }
    assert message_files() == [f"{MESSAGE_ID}.txt"]
    content = (settings.message_dir / body["filename"]).read_text(encoding="utf-8")
    assert content.startswith(f"message_id: {MESSAGE_ID}\ncreated_at: ")
    assert content.endswith("\nПредсказание готово\n")


def test_first_request_records_id_in_registry(client, settings):
    client.post("/notifications", json=PAYLOAD)

    registry = json.loads(settings.processed_ids_path.read_text(encoding="utf-8"))
    assert list(registry) == [MESSAGE_ID]
    assert registry[MESSAGE_ID]["filename"] == f"{MESSAGE_ID}.txt"
    assert len(registry[MESSAGE_ID]["content_sha256"]) == 64


def test_repeated_identical_request_is_duplicate_without_new_file(client, message_files):
    first = client.post("/notifications", json=PAYLOAD)
    files_after_first = message_files()

    second = client.post("/notifications", json=PAYLOAD)

    assert first.status_code == 201
    assert second.status_code == 200
    assert second.json() == {
        "status": "duplicate",
        "message_id": MESSAGE_ID,
        "filename": first.json()["filename"],
    }
    assert message_files() == files_after_first == [f"{MESSAGE_ID}.txt"]


def test_same_id_with_other_text_is_conflict(client, message_files, settings):
    client.post("/notifications", json=PAYLOAD)
    original = (settings.message_dir / f"{MESSAGE_ID}.txt").read_text(encoding="utf-8")
    registry_before = settings.processed_ids_path.read_text(encoding="utf-8")

    response = client.post("/notifications", json={**PAYLOAD, "text": "Другой текст"})

    assert response.status_code == 409
    assert response.json()["status"] == "conflict"
    assert MESSAGE_ID in response.json()["detail"]
    assert message_files() == [f"{MESSAGE_ID}.txt"]
    assert (settings.message_dir / f"{MESSAGE_ID}.txt").read_text(encoding="utf-8") == original
    assert settings.processed_ids_path.read_text(encoding="utf-8") == registry_before


def test_same_id_with_other_recipient_is_conflict(client):
    client.post("/notifications", json=PAYLOAD)

    response = client.post("/notifications", json={**PAYLOAD, "recipient": "admin"})

    assert response.status_code == 409


def test_id_in_other_notation_is_same_message(client, message_files):
    """UUID приводится к канонической форме: верхний регистр — тот же идентификатор."""
    client.post("/notifications", json=PAYLOAD)

    response = client.post(
        "/notifications", json={**PAYLOAD, "message_id": MESSAGE_ID.upper()}
    )

    assert response.json()["status"] == "duplicate"
    assert message_files() == [f"{MESSAGE_ID}.txt"]


def test_different_ids_create_different_files(client, message_files):
    other_id = "0b1c2d3e-4f50-4617-8899-aabbccddeeff"

    client.post("/notifications", json=PAYLOAD)
    client.post("/notifications", json={"message_id": other_id, "text": "Ещё одно"})

    assert message_files() == sorted([f"{MESSAGE_ID}.txt", f"{other_id}.txt"])


@pytest.mark.parametrize(
    "bad_id",
    ["../../etc/passwd", "..", "message-1", "d290f1ee/6c54", "", 123],
)
def test_unsafe_message_id_is_rejected(client, message_files, settings, bad_id):
    response = client.post("/notifications", json={**PAYLOAD, "message_id": bad_id})

    assert response.status_code == 422
    assert message_files() == []
    assert not settings.processed_ids_path.exists()


@pytest.mark.parametrize(
    "payload",
    [
        {"message_id": MESSAGE_ID},
        {"message_id": MESSAGE_ID, "text": ""},
        {"text": "без идентификатора"},
        {**PAYLOAD, "unexpected": "field"},
    ],
)
def test_invalid_payload_is_rejected(client, message_files, payload):
    assert client.post("/notifications", json=payload).status_code == 422
    assert message_files() == []


def test_state_survives_application_restart(settings, message_files):
    """Реестр хранится на диске: новый экземпляр приложения видит прежние ID."""
    from fastapi.testclient import TestClient

    from app.main import create_app

    with TestClient(create_app(settings)) as first_app:
        assert first_app.post("/notifications", json=PAYLOAD).status_code == 201
    with TestClient(create_app(settings)) as restarted_app:
        response = restarted_app.post("/notifications", json=PAYLOAD)

    assert response.json()["status"] == "duplicate"
    assert message_files() == [f"{MESSAGE_ID}.txt"]


def test_health(client):
    assert client.get("/health").json() == {"status": "ok"}
