"""Хранилище сообщений с защитой от повторной обработки message_id.

Состояние сервиса — это два объекта в каталоге данных:

- ``messages/<message_id>.txt`` — по одному текстовому файлу на сообщение;
- ``processed_ids.json`` — реестр обработанных идентификаторов: для каждого
  message_id хранится имя файла, время обработки и SHA-256 содержимого.

Правила идемпотентности:

- новый message_id → создаётся файл, идентификатор попадает в реестр (created);
- тот же message_id и то же содержимое → файл не создаётся, возвращается имя
  исходного файла (duplicate);
- тот же message_id, другое содержимое → ``MessageConflict``, файлы и реестр
  не меняются (conflict).

Решение принимается по реестру, а не по наличию файла: реестр хранит отпечаток
содержимого, поэтому отличает повтор от конфликта.

Имя файла строится только из канонической строки UUID, поэтому выйти за
пределы каталога сообщений через идентификатор нельзя.

Операции сериализуются блокировкой ``threading.Lock``: FastAPI выполняет
синхронные обработчики в пуле потоков, и два одновременных запроса с одним
message_id не должны оба решить, что он новый. Сервис рассчитан на один
процесс (одну реплику); согласование между процессами не входит в задачу.
"""

import hashlib
import json
import os
import threading
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

CREATED = "created"
DUPLICATE = "duplicate"


class StorageUnavailable(Exception):
    """Хранилище не может принять запись. ``reason`` — безопасный код причины."""

    def __init__(self, reason: str, detail: str):
        super().__init__(detail)
        self.reason = reason


class MessageConflict(Exception):
    """message_id уже обработан с другим содержимым."""

    def __init__(self, message_id: str, filename: str):
        super().__init__(
            f"message_id {message_id} уже обработан с другим содержимым"
        )
        self.message_id = message_id
        self.filename = filename


@dataclass(frozen=True)
class StoreResult:
    status: str  # created | duplicate
    message_id: str
    filename: str


def content_digest(text: str, recipient: str | None) -> str:
    """Отпечаток содержимого сообщения: по нему повтор отличается от конфликта."""
    payload = json.dumps(
        {"text": text, "recipient": recipient}, ensure_ascii=False, sort_keys=True
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def atomic_write_text(path: Path, content: str) -> None:
    """Записывает файл через временный файл и os.replace: без полузаписанных файлов."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(f".{path.name}.tmp")
    with tmp_path.open("w", encoding="utf-8", newline="\n") as file:
        file.write(content)
        file.flush()
        os.fsync(file.fileno())
    os.replace(tmp_path, path)


class MessageStorage:
    """Файлы сообщений и реестр обработанных идентификаторов."""

    def __init__(self, message_dir: Path, processed_ids_path: Path, mode: str = "normal"):
        self.message_dir = Path(message_dir)
        self.processed_ids_path = Path(processed_ids_path)
        self.mode = mode
        self._lock = threading.Lock()

    def prepare(self) -> None:
        """Создаёт каталоги при запуске сервиса (не в проверке готовности)."""
        if self.mode == "unavailable":
            return
        self.message_dir.mkdir(parents=True, exist_ok=True)
        self.processed_ids_path.parent.mkdir(parents=True, exist_ok=True)

    def check_ready(self) -> None:
        """Проверка готовности без побочных эффектов.

        Ничего не создаёт и не меняет: только проверяет, что каталог сообщений
        и каталог реестра существуют и доступны на запись, а реестр (если он
        уже есть) читается как JSON. При отказе — ``StorageUnavailable`` с
        коротким кодом причины; подробности (пути) остаются в сообщении для
        журнала и в ответ не попадают.
        """
        if self.mode == "unavailable":
            raise StorageUnavailable(
                "storage_unavailable", "включён учебный режим NOTIFICATION_STORAGE_MODE=unavailable"
            )
        for directory in (self.message_dir, self.processed_ids_path.parent):
            if not directory.is_dir() or not os.access(directory, os.W_OK):
                raise StorageUnavailable(
                    "storage_unavailable", f"каталог недоступен для записи: {directory}"
                )
        if self.processed_ids_path.exists():
            try:
                self.load_registry()
            except (OSError, ValueError) as error:
                raise StorageUnavailable(
                    "registry_unreadable", f"реестр не читается: {type(error).__name__}"
                ) from error

    # --- реестр ---------------------------------------------------------
    def load_registry(self) -> dict:
        if not self.processed_ids_path.is_file():
            return {}
        return json.loads(self.processed_ids_path.read_text(encoding="utf-8"))

    def _save_registry(self, registry: dict) -> None:
        atomic_write_text(
            self.processed_ids_path,
            json.dumps(registry, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        )

    # --- сообщения ------------------------------------------------------
    @staticmethod
    def filename_for(message_id: uuid.UUID | str) -> str:
        """Имя файла из канонической формы UUID: только [0-9a-f-]."""
        return f"{uuid.UUID(str(message_id))}.txt"

    def message_files(self) -> list[str]:
        if not self.message_dir.is_dir():
            return []
        return sorted(p.name for p in self.message_dir.glob("*.txt"))

    def save(
        self,
        message_id: uuid.UUID | str,
        text: str,
        recipient: str | None = None,
        now: datetime | None = None,
    ) -> StoreResult:
        message_id = str(uuid.UUID(str(message_id)))
        digest = content_digest(text, recipient)
        if self.mode == "unavailable":
            # Учебный отказ: запись не выполняется, файлы и реестр не меняются.
            raise StorageUnavailable(
                "storage_unavailable", "включён учебный режим NOTIFICATION_STORAGE_MODE=unavailable"
            )

        with self._lock:
            registry = self.load_registry()
            entry = registry.get(message_id)
            if entry is not None:
                if entry["content_sha256"] == digest:
                    return StoreResult(DUPLICATE, message_id, entry["filename"])
                raise MessageConflict(message_id, entry["filename"])

            created_at = (now or datetime.now(timezone.utc)).isoformat(timespec="seconds")
            filename = self.filename_for(message_id)
            lines = [f"message_id: {message_id}", f"created_at: {created_at}"]
            if recipient:
                lines.append(f"recipient: {recipient}")
            lines.extend(["", text])
            # Сначала файл, затем реестр. Если процесс упадёт между шагами,
            # повтор перезапишет тот же файл (имя зависит только от ID) и
            # допишет реестр — второго файла не появится.
            atomic_write_text(self.message_dir / filename, "\n".join(lines) + "\n")

            registry[message_id] = {
                "filename": filename,
                "content_sha256": digest,
                "processed_at": created_at,
            }
            self._save_registry(registry)
            return StoreResult(CREATED, message_id, filename)
