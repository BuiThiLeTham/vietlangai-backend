from __future__ import annotations

import logging
import mimetypes
import time

import httpx

from app.core.config import get_settings

logger = logging.getLogger("vietlangai.telegram")

_FILE_PATH_CACHE: dict[str, tuple[str, float]] = {}
_CACHE_TTL_SECONDS = 25 * 60


class TelegramStorageError(Exception):
    def __init__(self, status: int, payload: dict) -> None:
        self.status = status
        self.payload = payload
        super().__init__(payload.get("message") or str(payload))


def format_channel_text(
    *,
    post_id: str,
    author_name: str,
    people_slug: str | None,
    title: str,
    body: str,
    status: str,
    has_media: bool,
) -> str:
    """Format a Heritage post caption/message respecting Telegram character caps."""
    badge = "[ĐÃ DUYỆT]" if status == "approved" else "[CHỜ DUYỆT]"
    tags = ["#NgonSacViet", "#KenDiSan"]
    if people_slug:
        tags.append(f"#{people_slug}")
    tags.append(f"#post_{post_id[:8]}")

    header_parts = [f"{badge} {' '.join(tags)}"]
    if title.strip():
        header_parts.append(title.strip())
    footer = f"— {author_name.strip() or 'Thành viên'}"

    limit = 1000 if has_media else 3900
    prefix = "\n\n".join(header_parts)
    available = limit - len(prefix) - len(footer) - 6
    clean_body = body.strip()
    if available <= 0:
        combined = f"{prefix[: limit - len(footer) - 2]}\n{footer}"
        return combined[:limit]
    if len(clean_body) > available:
        clean_body = clean_body[: max(0, available - 1)].rstrip() + "…"
    parts = [prefix]
    if clean_body:
        parts.append(clean_body)
    parts.append(footer)
    return "\n\n".join(parts)


class TelegramChannelStorage:
    def __init__(
        self,
        *,
        bot_token: str | None = None,
        channel_id: str | None = None,
        channel_username: str | None = None,
    ) -> None:
        settings = get_settings()
        self.bot_token = (bot_token if bot_token is not None else settings.telegram_bot_token).strip()
        self.channel_id = (channel_id if channel_id is not None else settings.telegram_channel_id).strip()
        self.channel_username = (
            channel_username if channel_username is not None else settings.telegram_channel_username
        ).strip().lstrip("@")

    @property
    def is_configured(self) -> bool:
        return bool(self.bot_token and self.channel_id)

    def _api_url(self, method: str) -> str:
        return f"https://api.telegram.org/bot{self.bot_token}/{method}"

    def _file_url(self, file_path: str) -> str:
        return f"https://api.telegram.org/file/bot{self.bot_token}/{file_path.lstrip('/')}"

    def _require_configured(self) -> None:
        if not self.is_configured:
            raise TelegramStorageError(
                503,
                {
                    "code": "telegram_not_configured",
                    "message": "Kênh lưu trữ Telegram chưa được cấu hình.",
                },
            )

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
        self._require_configured()
        has_media = media_type in ("image", "video")
        text = format_channel_text(
            post_id=post_id,
            author_name=author_name,
            people_slug=people_slug,
            title=title,
            body=body,
            status=status,
            has_media=has_media,
        )
        try:
            async with httpx.AsyncClient(timeout=180.0) as client:
                if media_type == "image":
                    if not media_bytes:
                        raise ValueError("Missing image bytes")
                    resp = await client.post(
                        self._api_url("sendPhoto"),
                        data={"chat_id": self.channel_id, "caption": text},
                        files={"photo": (filename or "image.jpg", media_bytes, content_type or "image/jpeg")},
                    )
                elif media_type == "video":
                    if not media_bytes:
                        raise ValueError("Missing video bytes")
                    resp = await client.post(
                        self._api_url("sendVideo"),
                        data={
                            "chat_id": self.channel_id,
                            "caption": text,
                            "supports_streaming": "true",
                        },
                        files={"video": (filename or "video.mp4", media_bytes, content_type or "video/mp4")},
                    )
                else:
                    resp = await client.post(
                        self._api_url("sendMessage"),
                        json={"chat_id": self.channel_id, "text": text},
                    )
        except httpx.HTTPError as exc:
            logger.warning("Telegram upload network error (%s): %s", type(exc).__name__, exc)
            raise TelegramStorageError(
                502,
                {
                    "code": "telegram_network_error",
                    "message": "Không kết nối được tới máy chủ lưu trữ Telegram.",
                },
            ) from exc

        payload = resp.json() if resp.content else {}
        if resp.status_code >= 400 or not payload.get("ok"):
            desc = payload.get("description") or f"HTTP {resp.status_code}"
            logger.warning("Telegram upload rejected (%s): %s", resp.status_code, desc)
            raise TelegramStorageError(
                502,
                {
                    "code": "telegram_api_error",
                    "message": f"Lưu trữ Telegram từ chối bài đăng: {desc}",
                },
            )

        result = payload["result"]
        file_id: str | None = None
        thumb_file_id: str | None = None
        if media_type == "image":
            photos = result.get("photo") or []
            if photos:
                file_id = photos[-1].get("file_id")
        elif media_type == "video":
            video = result.get("video") or {}
            file_id = video.get("file_id")
            thumb = video.get("thumbnail") or video.get("thumb") or {}
            thumb_file_id = thumb.get("file_id")
        return {
            "chat_id": str(result.get("chat", {}).get("id") or self.channel_id),
            "message_id": int(result["message_id"]),
            "file_id": file_id,
            "thumb_file_id": thumb_file_id,
        }

    async def mark_approved(
        self,
        *,
        chat_id: str | None,
        message_id: int | None,
        has_media: bool,
        caption_or_text: str,
    ) -> None:
        if not self.is_configured or not chat_id or not message_id:
            return
        method = "editMessageCaption" if has_media else "editMessageText"
        body = (
            {"chat_id": chat_id, "message_id": message_id, "caption": caption_or_text}
            if has_media
            else {"chat_id": chat_id, "message_id": message_id, "text": caption_or_text}
        )
        try:
            async with httpx.AsyncClient(timeout=20.0) as client:
                resp = await client.post(self._api_url(method), json=body)
            if resp.status_code >= 400:
                logger.warning("Telegram %s returned %s", method, resp.status_code)
        except httpx.HTTPError as exc:
            logger.warning("Telegram %s failed: %s", method, type(exc).__name__)

    async def delete_message(self, *, chat_id: str | None, message_id: int | None) -> None:
        if not self.is_configured or not chat_id or not message_id:
            return
        try:
            async with httpx.AsyncClient(timeout=20.0) as client:
                resp = await client.post(
                    self._api_url("deleteMessage"),
                    json={"chat_id": chat_id, "message_id": message_id},
                )
            if resp.status_code >= 400:
                logger.warning("Telegram deleteMessage returned %s", resp.status_code)
        except httpx.HTTPError as exc:
            logger.warning("Telegram deleteMessage failed: %s", type(exc).__name__)

    async def download_file(self, file_id: str) -> tuple[bytes, str]:
        self._require_configured()
        now = time.monotonic()
        cached = _FILE_PATH_CACHE.get(file_id)
        file_path: str | None = cached[0] if cached and cached[1] > now else None

        try:
            async with httpx.AsyncClient(timeout=120.0) as client:
                if file_path is None:
                    meta_resp = await client.get(self._api_url("getFile"), params={"file_id": file_id})
                    meta_json = meta_resp.json() if meta_resp.content else {}
                    if meta_resp.status_code >= 400 or not meta_json.get("ok"):
                        raise TelegramStorageError(
                            404,
                            {
                                "code": "media_not_found",
                                "message": "Không tìm thấy tệp phương tiện trên Telegram.",
                            },
                        )
                    file_path = meta_json["result"]["file_path"]
                    _FILE_PATH_CACHE[file_id] = (file_path, now + _CACHE_TTL_SECONDS)

                dl_resp = await client.get(self._file_url(file_path))
                if dl_resp.status_code >= 400:
                    _FILE_PATH_CACHE.pop(file_id, None)
                    raise TelegramStorageError(
                        404,
                        {
                            "code": "media_not_found",
                            "message": "Không tải được tệp phương tiện từ Telegram.",
                        },
                    )
                guessed, _ = mimetypes.guess_type(file_path)
                return dl_resp.content, guessed or "application/octet-stream"
        except httpx.HTTPError as exc:
            logger.warning("Telegram download error (%s): %s", type(exc).__name__, exc)
            raise TelegramStorageError(
                502,
                {
                    "code": "telegram_network_error",
                    "message": "Lỗi kết nối khi tải phương tiện từ Telegram.",
                },
            ) from exc


def get_telegram_storage() -> TelegramChannelStorage:
    return TelegramChannelStorage()
