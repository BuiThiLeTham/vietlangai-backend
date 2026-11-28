import os

os.environ["DATABASE_URL"] = "sqlite+aiosqlite:///:memory:"
os.environ["JWT_SECRET"] = "test-secret"
os.environ["AUTO_SEED"] = "true"
os.environ["ML_BASE_URL"] = "http://ml.invalid"

import pytest
from fastapi.testclient import TestClient

from app.integrations.ml_client import get_ml_client
from app.integrations.telegram_storage import TelegramStorageError, get_telegram_storage
from app.main import app


class FakeTelegramStorage:
    def __init__(self) -> None:
        self._seq = 100
        self.files: dict[str, tuple[bytes, str]] = {}
        self.messages: dict[int, dict] = {}
        self.approved: list[int] = []
        self.deleted: list[int] = []

    async def publish_post(
        self,
        *,
        post_id: str,
        author_name: str,
        people_slug: str | None,
        title: str,
        body: str,
        media_type: str,
        media_bytes: bytes | None = None,
        filename: str | None = None,
        content_type: str | None = None,
        status: str = "pending",
    ) -> dict:
        self._seq += 1
        msg_id = self._seq
        file_id: str | None = None
        if media_bytes is not None:
            file_id = f"tg_file_{msg_id}"
            self.files[file_id] = (media_bytes, content_type or "application/octet-stream")
        self.messages[msg_id] = {
            "post_id": post_id,
            "author_name": author_name,
            "people_slug": people_slug,
            "title": title,
            "body": body,
            "media_type": media_type,
            "status": status,
        }
        return {
            "chat_id": "-1006026193675",
            "message_id": msg_id,
            "file_id": file_id,
            "thumb_file_id": None,
        }

    async def mark_approved(self, *, chat_id: str | None, message_id: int | None, has_media: bool, caption_or_text: str) -> None:
        if message_id is not None:
            self.approved.append(message_id)

    async def delete_message(self, *, chat_id: str | None, message_id: int | None) -> None:
        if message_id is not None:
            self.deleted.append(message_id)
            self.messages.pop(message_id, None)

    async def download_file(self, file_id: str) -> tuple[bytes, str]:
        if file_id not in self.files:
            raise TelegramStorageError(404, {"code": "media_not_found", "message": "Not found"})
        return self.files[file_id]


class FakeMl:
    async def translate(self, body: dict) -> dict:
        return {
            "text": "Hello" if body["target_lang"] == "en" else body["text"],
            "source_lang": body["source_lang"],
            "target_lang": body["target_lang"],
            "detected_lang": None,
            "route": "direct",
            "engine": "fake",
            "warnings": [],
            "steps": [],
        }

    async def ocr(self, filename: str, content: bytes, content_type: str) -> dict:
        return {"text": "xin chào", "engine": "fake", "warnings": []}

    async def asr(self, filename: str, content: bytes, content_type: str) -> dict:
        return {"text": "", "engine": "unloaded", "warnings": ["ASR chưa được nạp."]}


@pytest.fixture
def fake_telegram():
    return FakeTelegramStorage()


@pytest.fixture
def client(fake_telegram):
    app.dependency_overrides[get_ml_client] = lambda: FakeMl()
    app.dependency_overrides[get_telegram_storage] = lambda: fake_telegram
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()
