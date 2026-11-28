from collections import OrderedDict
from datetime import datetime, timezone
import re
import urllib.parse

import httpx
from fastapi import HTTPException, UploadFile
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.integrations.ml_client import MlClient, MlError
from app.models import Contribution, Language, Lesson, Phrase, TranslationLog, User
from app.routers.heritage_feed import _load_public_pairs, _tokens
from app.schemas.translate import TranslateIn
from app.services.languages import require_known_language

MAX_BYTES = 8 * 1024 * 1024
MAX_AUDIO_BYTES = 20 * 1024 * 1024
_TTS_CACHE_LIMIT = 256
_TTS_CACHE: OrderedDict[tuple[str, str], bytes] = OrderedDict()

_TTS_LANG_MAP = {
    "vi": "vi",
    "en": "en",
    "khm": "km",
    "zho": "zh-CN",
    "lao": "th",
    "tyz": "vi",
    "rad": "vi",
    "bdq": "vi",
    "jra": "vi",
    "mtq": "vi",
    "cjm": "vi",
    "hmn": "vi",
}
_TTS_CHAR_REPLACE = str.maketrans(
    {
        "ƀ": "b",
        "Ƀ": "B",
        "č": "ch",
        "Č": "Ch",
        "ñ": "nh",
        "Ñ": "Nh",
        "ŏ": "o",
        "Ŏ": "O",
        "ŭ": "u",
        "Ŭ": "U",
        "ĭ": "i",
        "Ĭ": "I",
        "ĕ": "e",
        "Ĕ": "E",
    }
)


def _clean_tts_text(text: str, lang: str) -> str:
    # Strip reference annotations added by corpus-lookup fallback before speaking.
    stripped = re.sub(r"\((?:Đối chiếu|Việt):[^)]*\)", " ", text)
    stripped = re.sub(r"[•\r\n]+", ". ", stripped)
    collapsed = " ".join(stripped.split()).strip(" .")
    if lang not in ("vi", "en", "khm", "zho", "lao"):
        collapsed = collapsed.translate(_TTS_CHAR_REPLACE)
    return collapsed[:550]


def _split_tts_chunks(text: str, max_len: int = 180) -> list[str]:
    if len(text) <= max_len:
        return [text]
    chunks: list[str] = []
    current = ""
    for word in text.split():
        candidate = f"{current} {word}".strip() if current else word
        if len(candidate) <= max_len:
            current = candidate
        else:
            if current:
                chunks.append(current)
            current = word[:max_len]
    if current:
        chunks.append(current)
    return chunks or [text[:max_len]]


async def _fetch_tts_chunk(client: httpx.AsyncClient, tl: str, chunk: str) -> bytes:
    url = (
        "https://translate.googleapis.com/translate_tts"
        f"?ie=UTF-8&client=tw-ob&tl={urllib.parse.quote(tl)}&q={urllib.parse.quote(chunk)}"
    )
    resp = await client.get(url, headers={"User-Agent": "Mozilla/5.0"})
    if resp.status_code != 200 or not resp.content:
        raise HTTPException(
            status_code=503,
            detail={"code": "tts_unavailable", "message": "Dịch vụ đọc phát âm tạm thời chưa sẵn sàng."},
        )
    return resp.content


async def synthesize_tts(text: str, lang: str) -> tuple[bytes, str]:
    norm_lang = (lang or "vi").strip().lower()
    if norm_lang == "auto":
        norm_lang = "vi"
    tl = _TTS_LANG_MAP.get(norm_lang, "vi")
    cleaned = _clean_tts_text(text, norm_lang)
    if not cleaned:
        raise HTTPException(
            status_code=400,
            detail={"code": "empty_text", "message": "Không có nội dung để phát âm."},
        )
    cache_key = (tl, cleaned)
    cached = _TTS_CACHE.get(cache_key)
    if cached is not None:
        _TTS_CACHE.move_to_end(cache_key)
        return cached, "audio/mpeg"

    chunks = _split_tts_chunks(cleaned)
    parts: list[bytes] = []
    try:
        async with httpx.AsyncClient(timeout=12.0) as client:
            for chunk in chunks:
                parts.append(await _fetch_tts_chunk(client, tl, chunk))
    except httpx.HTTPError as exc:
        raise HTTPException(
            status_code=503,
            detail={"code": "tts_network_error", "message": "Không kết nối được dịch vụ phát âm."},
        ) from exc

    audio = b"".join(parts)
    _TTS_CACHE[cache_key] = audio
    if len(_TTS_CACHE) > _TTS_CACHE_LIMIT:
        _TTS_CACHE.popitem(last=False)
    return audio, "audio/mpeg"

ALLOWED_IMAGE_TYPES = {
    "image/png",
    "image/jpeg",
    "image/jpg",
    "image/webp",
    "image/bmp",
    "application/octet-stream",
}
ALLOWED_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}
ALLOWED_AUDIO_TYPES = {
    "audio/wav",
    "audio/x-wav",
    "audio/mpeg",
    "audio/mp3",
    "audio/mp4",
    "audio/m4a",
    "audio/x-m4a",
    "audio/aac",
    "audio/ogg",
    "audio/webm",
    "audio/flac",
    "video/mp4",
    "application/octet-stream",
}
ALLOWED_AUDIO_EXTS = {".wav", ".mp3", ".m4a", ".mp4", ".aac", ".ogg", ".webm", ".flac"}


def validate_upload(
    content: bytes,
    filename: str | None,
    content_type: str | None,
    allowed_types: set[str],
    allowed_exts: set[str],
) -> None:
    if not content:
        raise HTTPException(
            status_code=400,
            detail={"code": "empty_file", "message": "Tệp tải lên đang rỗng."},
        )
    ctype = (content_type or "").split(";")[0].strip().lower()
    name = (filename or "").lower()
    ext_ok = any(name.endswith(ext) for ext in allowed_exts)
    type_ok = not ctype or ctype in allowed_types
    if not type_ok and not ext_ok:
        raise HTTPException(
            status_code=400,
            detail={"code": "invalid_file_type", "message": "Định dạng tệp không được hỗ trợ."},
        )


def ml_error(exc: MlError) -> HTTPException:
    status = 422 if exc.status == 422 else 400 if exc.status == 400 else 503
    return HTTPException(status_code=status, detail=exc.payload)


async def log_translation(
    db: AsyncSession,
    user: User | None,
    mode: str,
    source_text: str,
    result: dict,
) -> None:
    db.add(
        TranslationLog(
            user_id=None if user is None else user.id,
            mode=mode,
            source_lang=result.get("source_lang", ""),
            target_lang=result.get("target_lang", ""),
            source_text=source_text[:4000],
            output_text=(result.get("text") or "")[:4000],
            route=result.get("route", ""),
            engine=result.get("engine", ""),
            created_at=datetime.now(timezone.utc),
        )
    )
    await db.commit()


def recognized_only(
    recognized: dict,
    text: str,
    route: str,
    source_lang: str,
    target_lang: str,
    warnings: list[str],
) -> dict:
    return {
        "text": "",
        "recognized_text": text,
        "source_lang": source_lang,
        "target_lang": target_lang,
        "detected_lang": recognized.get("language"),
        "route": route,
        "engine": recognized.get("engine", "unloaded"),
        "warnings": warnings,
        "steps": [],
    }


async def translate_recognized(
    db: AsyncSession,
    ml: MlClient,
    user: User | None,
    mode: str,
    route: str,
    recognized: dict,
    source_lang: str,
    target_lang: str,
) -> dict:
    """Translate text read by OCR or ASR. The recognized text is returned even
    when no translator exists yet for its language."""
    text = (recognized.get("text") or "").strip()
    warnings = list(recognized.get("warnings", []))
    if not text:
        return recognized_only(recognized, "", route, source_lang, target_lang, warnings)
    text_lang = recognized.get("language")
    if text_lang:
        # A speech-translation checkpoint hears one language and writes another.
        spoken = recognized.get("spoken_language") or text_lang
        if source_lang not in ("auto", spoken):
            warnings.append(f"Mô hình giọng nói chỉ nghe được {spoken}, không phải {source_lang}.")
        source_lang = text_lang
    if source_lang == target_lang:
        result = recognized_only(recognized, text, route, source_lang, target_lang, warnings)
        result["text"] = text
        await log_translation(db, user, mode, text, result)
        return result
    try:
        result = await ml.translate({"text": text, "source_lang": source_lang, "target_lang": target_lang})
    except MlError as exc:
        if exc.status != 422:
            raise ml_error(exc) from exc
        message = exc.payload.get("message", "Chưa dịch được câu này.")
        return recognized_only(recognized, text, route, source_lang, target_lang, [*warnings, message])
    result["recognized_text"] = text
    result["warnings"] = [*warnings, *result.get("warnings", [])]
    await log_translation(db, user, mode, text, result)
    return result


async def _corpus_fallback_response(
    db: AsyncSession,
    text: str,
    source_lang: str,
    target_lang: str,
) -> dict:
    clean = text.strip()
    eff_source = "vi" if source_lang == "auto" and target_lang != "vi" else source_lang
    ethnic = target_lang if eff_source == "vi" else eff_source
    from_vi = eff_source == "vi"

    candidates: list[tuple[str, str]] = []
    phrase_rows = (
        await db.execute(
            select(Phrase.vi_text, Phrase.native_text)
            .join(Lesson, Lesson.id == Phrase.lesson_id)
            .where(Lesson.language_code == ethnic, Phrase.verified.is_(True))
        )
    ).all()
    for vi_t, native_t in phrase_rows:
        if vi_t and native_t and not native_t.startswith("bản ghi "):
            candidates.append((vi_t, native_t))

    contrib_rows = (
        await db.scalars(
            select(Contribution).where(
                Contribution.language_code == ethnic,
                Contribution.status == "approved",
            )
        )
    ).all()
    for c in contrib_rows:
        if c.source_lang == ethnic and c.target_lang == "vi":
            candidates.append((c.target_text, c.source_text))
        elif c.source_lang == "vi" and c.target_lang == ethnic:
            candidates.append((c.source_text, c.target_text))

    candidates.extend(_load_public_pairs(ethnic))

    lang_row = await db.get(Language, ethnic)
    lang_label = lang_row.name_vi if lang_row else ethnic

    if not candidates:
        return {
            "text": f"Chưa có câu {lang_label} đối chiếu phù hợp cho đoạn này.",
            "source_lang": eff_source,
            "target_lang": target_lang,
            "detected_lang": eff_source if source_lang == "auto" else None,
            "route": "corpus-lookup",
            "engine": "community-pending",
            "warnings": [
                f"{lang_label} hiện chưa có bộ câu song ngữ văn bản công khai (hệ thống ưu tiên học liệu đã duyệt và âm thanh; bạn có thể đóng góp câu ở tab Đóng góp)."
            ],
            "steps": [],
        }

    norm = " ".join(clean.casefold().split())
    for vi_t, native_t in candidates:
        src_cmp = vi_t if from_vi else native_t
        out_val = native_t if from_vi else vi_t
        if " ".join(src_cmp.casefold().split()) == norm:
            return {
                "text": out_val,
                "source_lang": eff_source,
                "target_lang": target_lang,
                "detected_lang": eff_source if source_lang == "auto" else None,
                "route": "corpus-exact",
                "engine": "verified-corpus",
                "warnings": ["Khớp chính xác từ kho câu song ngữ đã xác minh."],
                "steps": [],
            }

    query_toks = _tokens(clean)
    scored: list[tuple[int, int, str, str]] = []
    for vi_t, native_t in candidates:
        src_cmp = vi_t if from_vi else native_t
        out_val = native_t if from_vi else vi_t
        overlap = len(query_toks & _tokens(src_cmp)) if query_toks else 0
        if overlap > 0:
            scored.append((overlap, -len(src_cmp), src_cmp, out_val))
    scored.sort(reverse=True)
    picks = scored[:2] if scored else [(0, 0, c[0] if from_vi else c[1], c[1] if from_vi else c[0]) for c in candidates[:2]]
    rendered = "\n".join(f"• {out_val}\n  (Đối chiếu: {src_cmp})" for _, _, src_cmp, out_val in picks)
    return {
        "text": rendered,
        "source_lang": eff_source,
        "target_lang": target_lang,
        "detected_lang": eff_source if source_lang == "auto" else None,
        "route": "corpus-lookup",
        "engine": "verified-corpus",
        "warnings": [
            f"Hiển thị câu đối chiếu gần nhất từ kho ngữ liệu {lang_label} đã xác minh (không tự bịa câu mới)."
        ],
        "steps": [],
    }


async def translate_text(
    db: AsyncSession,
    ml: MlClient,
    user: User | None,
    body: TranslateIn,
) -> dict:
    await require_known_language(db, body.source_lang, allow_auto=True)
    await require_known_language(db, body.target_lang, allow_auto=True)
    try:
        result = await ml.translate(body.model_dump())
    except MlError as exc:
        if body.source_lang == "auto" and body.target_lang != "vi" and exc.status in (400, 422):
            try:
                result = await ml.translate(
                    {"text": body.text, "source_lang": "vi", "target_lang": body.target_lang}
                )
            except MlError as retry_exc:
                if retry_exc.status in (400, 422):
                    result = await _corpus_fallback_response(db, body.text, body.source_lang, body.target_lang)
                else:
                    raise ml_error(retry_exc) from retry_exc
        elif exc.status in (400, 422):
            result = await _corpus_fallback_response(db, body.text, body.source_lang, body.target_lang)
        else:
            raise ml_error(exc) from exc
    await log_translation(db, user, "text", body.text, result)
    return result


async def translate_image(
    db: AsyncSession,
    ml: MlClient,
    user: User | None,
    file: UploadFile,
    *,
    source_lang: str,
    target_lang: str,
) -> dict:
    await require_known_language(db, source_lang, allow_auto=True)
    await require_known_language(db, target_lang, allow_auto=True)
    content = await file.read(MAX_BYTES + 1)
    if len(content) > MAX_BYTES:
        raise HTTPException(status_code=413, detail={"code": "file_too_large", "message": "Ảnh vượt 8 MB."})
    validate_upload(content, file.filename, file.content_type, ALLOWED_IMAGE_TYPES, ALLOWED_IMAGE_EXTS)
    try:
        recognized = await ml.ocr(file.filename or "image", content, file.content_type or "")
    except MlError as exc:
        raise ml_error(exc) from exc
    return await translate_recognized(db, ml, user, "image", "ocr", recognized, source_lang, target_lang)


async def translate_speech(
    db: AsyncSession,
    ml: MlClient,
    user: User | None,
    file: UploadFile,
    *,
    source_lang: str,
    target_lang: str,
) -> dict:
    await require_known_language(db, source_lang, allow_auto=True)
    await require_known_language(db, target_lang, allow_auto=True)
    content = await file.read(MAX_AUDIO_BYTES + 1)
    if len(content) > MAX_AUDIO_BYTES:
        raise HTTPException(status_code=413, detail={"code": "file_too_large", "message": "Audio vượt 20 MB."})
    validate_upload(content, file.filename, file.content_type, ALLOWED_AUDIO_TYPES, ALLOWED_AUDIO_EXTS)
    try:
        heard = await ml.asr(file.filename or "audio", content, file.content_type or "")
    except MlError as exc:
        raise ml_error(exc) from exc
    return await translate_recognized(db, ml, user, "speech", "asr", heard, source_lang, target_lang)


async def list_history(
    db: AsyncSession,
    user: User,
    *,
    mode: str | None,
    limit: int,
    offset: int,
) -> list[dict]:
    query = (
        select(TranslationLog)
        .where(TranslationLog.user_id == user.id)
        .order_by(TranslationLog.created_at.desc())
    )
    if mode:
        query = query.where(TranslationLog.mode == mode)
    query = query.offset(offset).limit(limit)
    rows = (await db.scalars(query)).all()
    return [
        {
            "id": row.id,
            "mode": row.mode,
            "source_lang": row.source_lang,
            "target_lang": row.target_lang,
            "source_text": row.source_text,
            "output_text": row.output_text,
            "route": row.route,
            "engine": row.engine,
            "created_at": row.created_at.isoformat(),
        }
        for row in rows
    ]
