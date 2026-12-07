"""Каждый тест получает приложение с собственным временным каталогом данных."""

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app


@pytest.fixture
def settings(tmp_path):
    return Settings(
        message_dir=tmp_path / "messages",
        processed_ids_path=tmp_path / "processed_ids.json",
    )


@pytest.fixture
def client(settings):
    with TestClient(create_app(settings)) as test_client:
        yield test_client


@pytest.fixture
def unavailable_settings(settings):
    """Те же каталоги, но включён учебный отказ хранилища."""
    return Settings(
        message_dir=settings.message_dir,
        processed_ids_path=settings.processed_ids_path,
        storage_mode="unavailable",
    )


@pytest.fixture
def unavailable_client(unavailable_settings):
    with TestClient(create_app(unavailable_settings)) as test_client:
        yield test_client


@pytest.fixture
def message_files(settings):
    """Список файлов сообщений на текущий момент."""
    def _files():
        if not settings.message_dir.is_dir():
            return []
        return sorted(p.name for p in settings.message_dir.glob("*.txt"))
    return _files
