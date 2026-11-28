from __future__ import annotations

import csv
import re
from datetime import datetime, timezone
from pathlib import Path

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, Response, UploadFile
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.deps import get_current_user, get_db, get_optional_user, require_reviewer
from app.integrations.ml_client import MlClient, MlError, get_ml_client
from app.integrations.telegram_storage import (
    TelegramChannelStorage,
    TelegramStorageError,
    format_channel_text,
    get_telegram_storage,
)
from app.models import (
    EthnicGroup,
    HeritagePost,
    HeritagePostComment,
    HeritagePostLike,
    Lesson,
    Phrase,
    User,
)
from app.schemas.heritage_feed import HeritageCommentIn, HeritagePostReviewIn, HeritageTranslateIn
from app.serializers.heritage_feed import serialize_comment, serialize_post
from app.services.languages import require_known_language

router = APIRouter(prefix="/heritage", tags=["heritage-feed"])

_IMAGE_EXTS = frozenset({".jpg", ".jpeg", ".png", ".webp", ".gif"})
_VIDEO_EXTS = frozenset({".mp4", ".mov", ".m4v", ".webm"})
_CORPUS_CACHE: dict[str, list[tuple[str, str]]] = {}
_STOP_WORDS = frozenset({"và", "của", "các", "trong", "cho", "với", "những", "này", "là", "đã", "được", "qua"})
_MIME_FALLBACK = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
    ".gif": "image/gif",
    ".mp4": "video/mp4",
    ".mov": "video/quicktime",
    ".m4v": "video/mp4",
    ".webm": "video/webm",
}


def _detect_media_kind(filename: str | None, content_type: str | None) -> tuple[str, str]:
    ctype = (content_type or "").split(";", 1)[0].strip().lower()
    ext = Path(filename or "").suffix.lower()
    if ctype.startswith("image/") or ext in _IMAGE_EXTS:
        return "image", ctype if ctype.startswith("image/") else _MIME_FALLBACK.get(ext, "image/jpeg")
    if ctype.startswith("video/") or ext in _VIDEO_EXTS:
        return "video", ctype if ctype.startswith("video/") else _MIME_FALLBACK.get(ext, "video/mp4")
    raise HTTPException(
        status_code=400,
        detail={
            "code": "unsupported_media",
            "message": "Chỉ hỗ trợ ảnh (JPG, PNG, WebP, GIF) hoặc video (MP4, MOV, WebM).",
        },
    )


async def _liked_ids_for(db: AsyncSession, user: User | None, post_ids: list[str]) -> set[str]:
    if user is None or not post_ids:
        return set()
    rows = (
        await db.scalars(
            select(HeritagePostLike.post_id).where(
                HeritagePostLike.user_id == user.id,
                HeritagePostLike.post_id.in_(post_ids),
            )
        )
    ).all()
    return set(rows)


async def _recent_comments_for(db: AsyncSession, post_ids: list[str], limit_per_post: int = 3) -> dict[str, list[dict]]:
    if not post_ids:
        return {}
    rows = (
        await db.scalars(
            select(HeritagePostComment)
            .where(HeritagePostComment.post_id.in_(post_ids))
            .order_by(HeritagePostComment.created_at.asc())
        )
    ).all()
    grouped: dict[str, list[dict]] = {}
    for row in rows:
        bucket = grouped.setdefault(row.post_id, [])
        bucket.append(serialize_comment(row))
    return {pid: items[-limit_per_post:] for pid, items in grouped.items()}


def _parse_range_header(header: str, total: int) -> tuple[int, int] | None:
    if not header.lower().startswith("bytes="):
        return None
    spec = header[6:].strip()
    if "," in spec or "-" not in spec:
        return None
    start_s, end_s = spec.split("-", 1)
    if not start_s:
        suffix = int(end_s) if end_s.isdigit() else 0
        if suffix <= 0:
            return None
        return max(0, total - suffix), total - 1
    if not start_s.isdigit():
        return None
    start = int(start_s)
    end = int(end_s) if end_s.isdigit() else total - 1
    if start >= total or end < start:
        return None
    return start, min(end, total - 1)


@router.get("/posts")
async def list_posts(
    status: str = "approved",
    mine: bool = False,
    people_slug: str | None = None,
    media_type: str | None = None,
    q: str | None = None,
    limit: int = 30,
    offset: int = 0,
    user: User | None = Depends(get_optional_user),
    db: AsyncSession = Depends(get_db),
) -> list[dict]:
    settings = get_settings()
    query = select(HeritagePost)

    if mine:
        if user is None:
            raise HTTPException(
                status_code=401,
                detail={"code": "unauthorized", "message": "Cần đăng nhập để xem bài của bạn."},
            )
        query = query.where(HeritagePost.author_id == user.id)
        if status != "all":
            query = query.where(HeritagePost.status == status)
    else:
        if status != "approved":
            if user is None or user.role not in ("reviewer", "admin"):
                raise HTTPException(
                    status_code=403,
                    detail={"code": "forbidden", "message": "Chỉ người rà soát mới xem được hàng chờ."},
                )
        query = query.where(HeritagePost.status == status)

    if people_slug and people_slug != "all":
        query = query.where(HeritagePost.people_slug == people_slug)
    if media_type and media_type in ("text", "image", "video"):
        query = query.where(HeritagePost.media_type == media_type)
    if q and q.strip():
        pattern = f"%{q.strip()}%"
        query = query.where(
            or_(
                HeritagePost.title.ilike(pattern),
                HeritagePost.body.ilike(pattern),
                HeritagePost.author_name.ilike(pattern),
            )
        )

    safe_limit = max(1, min(limit, 100))
    safe_offset = max(0, offset)
    rows = (
        await db.scalars(
            query.order_by(HeritagePost.created_at.desc()).offset(safe_offset).limit(safe_limit)
        )
    ).all()
    post_ids = [row.id for row in rows]
    liked_ids = await _liked_ids_for(db, user, post_ids)
    recent_map = await _recent_comments_for(db, post_ids)
    return [
        serialize_post(
            row,
            liked_by_me=row.id in liked_ids,
            channel_username=settings.telegram_channel_username,
            recent_comments=recent_map.get(row.id, []),
        )
        for row in rows
    ]


@router.post("/posts", status_code=201)
async def create_post(
    body: str = Form(""),
    title: str = Form(""),
    people_slug: str | None = Form(None),
    file: UploadFile | None = File(None),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    storage: TelegramChannelStorage = Depends(get_telegram_storage),
) -> dict:
    settings = get_settings()
    clean_title = " ".join(title.split())[:200]
    clean_body = body.strip()
    clean_slug = people_slug.strip() if people_slug and people_slug.strip() not in ("", "all") else None

    if not clean_body and not clean_title and file is None:
        raise HTTPException(
            status_code=400,
            detail={"code": "empty_post", "message": "Cần nhập nội dung hoặc đính kèm ảnh/video."},
        )

    if clean_slug is not None:
        exists = await db.scalar(select(EthnicGroup.id).where(EthnicGroup.slug == clean_slug))
        if exists is None:
            raise HTTPException(
                status_code=400,
                detail={"code": "unknown_people", "message": "Không tìm thấy dân tộc đã chọn."},
            )

    media_type = "text"
    media_mime: str | None = None
    media_filename: str | None = None
    media_bytes: bytes | None = None

    if file is not None:
        media_type, media_mime = _detect_media_kind(file.filename, file.content_type)
        media_filename = Path(file.filename or f"upload.{media_type}").name
        media_bytes = await file.read()
        if not media_bytes:
            raise HTTPException(
                status_code=400,
                detail={"code": "empty_file", "message": "Tệp tải lên đang rỗng."},
            )
        max_mb = settings.max_image_mb if media_type == "image" else settings.max_video_mb
        if len(media_bytes) > max_mb * 1024 * 1024:
            raise HTTPException(
                status_code=413,
                detail={
                    "code": "file_too_large",
                    "message": f"Tệp {media_type} vượt quá giới hạn {max_mb} MB.",
                },
            )

    post = HeritagePost(
        author_id=user.id,
        author_name=user.display_name,
        people_slug=clean_slug,
        title=clean_title,
        body=clean_body,
        media_type=media_type,
        media_mime=media_mime,
        media_filename=media_filename,
        status="pending",
        like_count=0,
        comment_count=0,
        created_at=datetime.now(timezone.utc),
        updated_at=datetime.now(timezone.utc),
    )
    db.add(post)
    await db.flush()

    try:
        tg = await storage.publish_post(
            post_id=post.id,
            author_name=user.display_name,
            people_slug=clean_slug,
            title=clean_title,
            body=clean_body,
            media_type=media_type,
            media_bytes=media_bytes,
            filename=media_filename,
            content_type=media_mime,
            status="pending",
        )
    except TelegramStorageError as exc:
        await db.rollback()
        raise HTTPException(status_code=exc.status, detail=exc.payload) from exc

    post.telegram_chat_id = tg.get("chat_id")
    post.telegram_message_id = tg.get("message_id")
    post.telegram_file_id = tg.get("file_id")
    post.telegram_thumb_file_id = tg.get("thumb_file_id")

    await db.commit()
    await db.refresh(post)
    return serialize_post(
        post,
        liked_by_me=False,
        channel_username=settings.telegram_channel_username,
    )


@router.post("/posts/{post_id}/review")
async def review_post(
    post_id: str,
    body: HeritagePostReviewIn,
    user: User = Depends(require_reviewer),
    db: AsyncSession = Depends(get_db),
    storage: TelegramChannelStorage = Depends(get_telegram_storage),
) -> dict:
    settings = get_settings()
    post = await db.get(HeritagePost, post_id)
    if post is None:
        raise HTTPException(status_code=404, detail={"code": "not_found", "message": "Không thấy bài đăng."})

    post.status = body.status
    post.reviewer_id = user.id
    post.review_note = body.review_note.strip() if body.review_note else None
    post.updated_at = datetime.now(timezone.utc)

    if body.status == "approved":
        await storage.mark_approved(
            chat_id=post.telegram_chat_id,
            message_id=post.telegram_message_id,
            has_media=post.media_type in ("image", "video"),
            caption_or_text=format_channel_text(
                post_id=post.id,
                author_name=post.author_name,
                people_slug=post.people_slug,
                title=post.title,
                body=post.body,
                status="approved",
                has_media=post.media_type in ("image", "video"),
            ),
        )
    elif body.status == "rejected":
        await storage.delete_message(chat_id=post.telegram_chat_id, message_id=post.telegram_message_id)
        post.telegram_message_id = None

    await db.commit()
    await db.refresh(post)
    liked = post.id in await _liked_ids_for(db, user, [post.id])
    recent_map = await _recent_comments_for(db, [post.id])
    return serialize_post(
        post,
        liked_by_me=liked,
        channel_username=settings.telegram_channel_username,
        recent_comments=recent_map.get(post.id, []),
    )


@router.post("/posts/{post_id}/like")
async def toggle_like(
    post_id: str,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    post = await db.get(HeritagePost, post_id)
    if post is None:
        raise HTTPException(status_code=404, detail={"code": "not_found", "message": "Không thấy bài đăng."})
    if post.status != "approved":
        raise HTTPException(status_code=400, detail={"code": "not_approved", "message": "Bài viết chưa được duyệt."})

    existing = await db.scalar(
        select(HeritagePostLike).where(
            HeritagePostLike.post_id == post_id,
            HeritagePostLike.user_id == user.id,
        )
    )
    if existing is not None:
        await db.delete(existing)
        post.like_count = max(0, post.like_count - 1)
        liked = False
    else:
        db.add(
            HeritagePostLike(
                post_id=post_id,
                user_id=user.id,
                created_at=datetime.now(timezone.utc),
            )
        )
        post.like_count = post.like_count + 1
        liked = True

    await db.commit()
    return {"liked": liked, "like_count": post.like_count}


@router.get("/posts/{post_id}/comments")
async def list_comments(
    post_id: str,
    user: User | None = Depends(get_optional_user),
    db: AsyncSession = Depends(get_db),
) -> list[dict]:
    post = await db.get(HeritagePost, post_id)
    if post is None:
        raise HTTPException(status_code=404, detail={"code": "not_found", "message": "Không thấy bài đăng."})
    is_owner_or_staff = user is not None and (user.id == post.author_id or user.role in ("reviewer", "admin"))
    if post.status != "approved" and not is_owner_or_staff:
        raise HTTPException(status_code=403, detail={"code": "forbidden", "message": "Bài viết chưa được duyệt."})

    rows = (
        await db.scalars(
            select(HeritagePostComment)
            .where(HeritagePostComment.post_id == post_id)
            .order_by(HeritagePostComment.created_at.asc())
        )
    ).all()
    return [serialize_comment(row) for row in rows]


@router.post("/posts/{post_id}/comments", status_code=201)
async def add_comment(
    post_id: str,
    body: HeritageCommentIn,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    post = await db.get(HeritagePost, post_id)
    if post is None:
        raise HTTPException(status_code=404, detail={"code": "not_found", "message": "Không thấy bài đăng."})
    if post.status != "approved":
        raise HTTPException(status_code=400, detail={"code": "not_approved", "message": "Bài viết chưa được duyệt."})

    comment = HeritagePostComment(
        post_id=post_id,
        user_id=user.id,
        author_name=user.display_name,
        body=body.body.strip(),
        created_at=datetime.now(timezone.utc),
    )
    db.add(comment)
    post.comment_count = post.comment_count + 1
    await db.commit()
    await db.refresh(comment)
    return serialize_comment(comment)


@router.delete("/posts/{post_id}", status_code=204)
async def delete_post(
    post_id: str,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    storage: TelegramChannelStorage = Depends(get_telegram_storage),
) -> None:
    post = await db.get(HeritagePost, post_id)
    if post is None:
        raise HTTPException(status_code=404, detail={"code": "not_found", "message": "Không thấy bài đăng."})
    if post.author_id != user.id and user.role not in ("reviewer", "admin"):
        raise HTTPException(status_code=403, detail={"code": "forbidden", "message": "Không có quyền xoá bài này."})

    chat_id, msg_id = post.telegram_chat_id, post.telegram_message_id
    await db.delete(post)
    await db.commit()
    await storage.delete_message(chat_id=chat_id, message_id=msg_id)


@router.get("/media/{file_id}")
async def proxy_media(
    file_id: str,
    request: Request,
    storage: TelegramChannelStorage = Depends(get_telegram_storage),
) -> Response:
    try:
        content, media_type = await storage.download_file(file_id)
    except TelegramStorageError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.payload) from exc

    total = len(content)
    common_headers = {
        "Accept-Ranges": "bytes",
        "Cache-Control": "public, max-age=3600",
    }
    range_header = request.headers.get("range")
    if range_header:
        parsed = _parse_range_header(range_header, total)
        if parsed is None:
            return Response(status_code=416, headers={"Content-Range": f"bytes */{total}"})
        start, end = parsed
        chunk = content[start : end + 1]
        return Response(
            content=chunk,
            status_code=206,
            media_type=media_type,
            headers={
                **common_headers,
                "Content-Range": f"bytes {start}-{end}/{total}",
                "Content-Length": str(len(chunk)),
            },
        )
    return Response(
        content=content,
        status_code=200,
        media_type=media_type,
        headers={
            **common_headers,
            "Content-Length": str(total),
        },
    )


def _load_public_pairs(target_lang: str, limit: int = 50000) -> list[tuple[str, str]]:
    if target_lang in _CORPUS_CACHE:
        return _CORPUS_CACHE[target_lang]
    csv_path = Path(__file__).resolve().parents[3] / "ai-model" / "data" / "public" / "pairs.csv"
    pairs: list[tuple[str, str]] = []
    if csv_path.is_file():
        with csv_path.open(encoding="utf-8", newline="") as handle:
            for row in csv.DictReader(handle):
                if (row.get("verified") or "").strip().lower() not in ("1", "true", "yes"):
                    continue
                src_l = (row.get("source_lang") or "").strip()
                tgt_l = (row.get("target_lang") or "").strip()
                src_t = (row.get("source") or "").strip()
                tgt_t = (row.get("target") or "").strip()
                if src_l == target_lang and tgt_l == "vi" and src_t and tgt_t:
                    pairs.append((tgt_t, src_t))
                elif src_l == "vi" and tgt_l == target_lang and src_t and tgt_t:
                    pairs.append((src_t, tgt_t))
                if len(pairs) >= limit:
                    break
    _CORPUS_CACHE[target_lang] = pairs
    return pairs


def strip_corpus_annotations(text: str) -> str:
    """Extract the primary sentence when a user swaps or pastes a corpus-lookup card."""
    stripped = re.sub(r"\((?:Đối chiếu|Việt):[^)]*\)", " ", text)
    if "•" in stripped:
        lines = [line.strip().lstrip("•").strip() for line in stripped.splitlines() if line.strip()]
        if lines:
            stripped = lines[0]
    return " ".join(stripped.split())


def _tokens(text: str) -> set[str]:
    return {
        tok
        for tok in re.findall(r"[^\W\d_]+", text.casefold())
        if len(tok) > 1 and tok not in _STOP_WORDS
    }


async def _corpus_fallback_translate(db: AsyncSession, text: str, target_lang: str) -> dict:
    clean = text.strip()
    if not clean:
        return {"text": "", "source_lang": "vi", "engine": "verified-corpus", "route": "corpus-lookup", "warnings": []}

    candidates: list[tuple[str, str]] = []
    phrase_rows = (
        await db.execute(
            select(Phrase.vi_text, Phrase.native_text)
            .join(Lesson, Lesson.id == Phrase.lesson_id)
            .where(Lesson.language_code == target_lang)
        )
    ).all()
    for vi_t, native_t in phrase_rows:
        if vi_t and native_t and not native_t.startswith("bản ghi "):
            candidates.append((vi_t, native_t))
    candidates.extend(_load_public_pairs(target_lang))

    if not candidates:
        return {
            "text": "",
            "source_lang": "vi",
            "engine": "untrained",
            "route": "corpus-lookup",
            "warnings": ["Ngôn ngữ này chưa có bộ dịch tự động hoặc câu đối chiếu phù hợp."],
        }

    norm = " ".join(clean.casefold().split())
    for vi_t, native_t in candidates:
        if " ".join(vi_t.casefold().split()) == norm:
            return {
                "text": native_t,
                "source_lang": "vi",
                "engine": "verified-corpus",
                "route": "corpus-exact",
                "warnings": ["Khớp chính xác từ kho câu song ngữ đã xác minh."],
            }

    query_toks = _tokens(clean)
    scored: list[tuple[int, int, str, str]] = []
    for vi_t, native_t in candidates:
        overlap = len(query_toks & _tokens(vi_t)) if query_toks else 0
        if overlap > 0:
            scored.append((overlap, -len(vi_t), vi_t, native_t))
    scored.sort(reverse=True)
    picks = scored[:2] if scored else [(0, 0, c[0], c[1]) for c in candidates[:2]]
    rendered = "\n".join(f"• {native_t}\n  (Việt: {vi_t})" for _, _, vi_t, native_t in picks)
    return {
        "text": rendered,
        "source_lang": "vi",
        "engine": "verified-corpus",
        "route": "corpus-lookup",
        "warnings": ["Mô hình NLLB 5 ngôn ngữ đang huấn luyện; hiển thị câu đối chiếu gần nhất từ kho xác minh."],
    }


async def _translate_piece(
    db: AsyncSession,
    ml: MlClient,
    text: str,
    source_lang: str,
    target_lang: str,
) -> dict:
    clean = text.strip()
    if not clean:
        return {"text": "", "source_lang": source_lang, "engine": "", "route": "", "warnings": []}
    try:
        return await ml.translate({"text": clean, "source_lang": source_lang, "target_lang": target_lang})
    except MlError as exc:
        if source_lang == "auto" and target_lang != "vi" and exc.status in (400, 422):
            try:
                return await ml.translate({"text": clean, "source_lang": "vi", "target_lang": target_lang})
            except MlError as retry_exc:
                if retry_exc.status in (400, 422):
                    return await _corpus_fallback_translate(db, clean, target_lang)
                raise HTTPException(status_code=503, detail=retry_exc.payload) from retry_exc
        if exc.status in (400, 422):
            return await _corpus_fallback_translate(db, clean, target_lang)
        raise HTTPException(status_code=503, detail=exc.payload) from exc


@router.post("/posts/{post_id}/translate")
async def translate_post(
    post_id: str,
    body: HeritageTranslateIn,
    db: AsyncSession = Depends(get_db),
    ml: MlClient = Depends(get_ml_client),
) -> dict:
    post = await db.get(HeritagePost, post_id)
    if post is None:
        raise HTTPException(status_code=404, detail={"code": "not_found", "message": "Không thấy bài đăng."})
    await require_known_language(db, body.target_lang)

    title_res = await _translate_piece(db, ml, post.title, body.source_lang, body.target_lang)
    body_res = await _translate_piece(db, ml, post.body, body.source_lang, body.target_lang)

    warnings: list[str] = []
    for src in (title_res.get("warnings") or [], body_res.get("warnings") or []):
        for msg in src:
            if msg and msg not in warnings:
                warnings.append(msg)

    engine = body_res.get("engine") or title_res.get("engine") or "nllb"
    route = body_res.get("route") or title_res.get("route") or "direct"
    source_lang = body_res.get("source_lang") or title_res.get("source_lang") or "vi"
    return {
        "post_id": post.id,
        "source_lang": source_lang,
        "target_lang": body.target_lang,
        "translated_title": (title_res.get("text") or "").strip(),
        "translated_body": (body_res.get("text") or "").strip(),
        "engine": engine,
        "route": route,
        "warnings": warnings,
    }
