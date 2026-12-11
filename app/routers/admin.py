"""Staff console: review queue helpers, lesson editor, user roles."""

from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.deps import get_current_user, get_db
from app.core.security import hash_password
from app.models import (
    Contribution,
    EthnicGroup,
    HeritageItem,
    HeritagePost,
    Language,
    Lesson,
    Phrase,
    QuizAttempt,
    QuizQuestion,
    TranslationLog,
    User,
    ViolationReport,
)
from app.seed import sid

router = APIRouter(prefix="/admin", tags=["admin"])

ALLOWED_ROLES = frozenset({"member", "reviewer", "admin"})
ALLOWED_LEVELS = frozenset({"basic", "intermediate", "advanced"})
ALLOWED_REPORT_STATUSES = frozenset({"open", "reviewing", "resolved", "dismissed"})
ALLOWED_TARGET_TYPES = frozenset({"user", "contribution", "heritage_post", "other"})


class RoleIn(BaseModel):
    role: str = Field(pattern="^(member|reviewer|admin)$")


class UserCreateIn(BaseModel):
    email: EmailStr
    password: str = Field(min_length=8, max_length=128)
    display_name: str = Field(min_length=1, max_length=120)
    role: str = Field(default="member", pattern="^(member|reviewer|admin)$")


class UserUpdateIn(BaseModel):
    email: EmailStr | None = None
    display_name: str | None = Field(default=None, min_length=1, max_length=120)
    role: str | None = Field(default=None, pattern="^(member|reviewer|admin)$")
    password: str | None = Field(default=None, min_length=8, max_length=128)


class ReportCreateIn(BaseModel):
    reason: str = Field(min_length=1, max_length=120)
    details: str = Field(default="", max_length=4000)
    target_type: str = Field(default="user", pattern="^(user|contribution|heritage_post|other)$")
    target_id: str | None = Field(default=None, max_length=64)
    target_user_id: str | None = Field(default=None, max_length=36)


class ReportUpdateIn(BaseModel):
    status: str | None = Field(default=None, pattern="^(open|reviewing|resolved|dismissed)$")
    resolution_note: str | None = Field(default=None, max_length=4000)


class LessonUpdateIn(BaseModel):
    title_vi: str | None = Field(default=None, min_length=1, max_length=200)
    title_en: str | None = Field(default=None, min_length=1, max_length=200)
    summary_vi: str | None = Field(default=None, min_length=1, max_length=4000)
    summary_en: str | None = Field(default=None, min_length=1, max_length=4000)
    level: str | None = Field(default=None, pattern="^(basic|intermediate|advanced)$")


class PhraseIn(BaseModel):
    native_text: str = Field(min_length=1, max_length=1000)
    vi_text: str = Field(min_length=1, max_length=1000)
    en_text: str = Field(default="", max_length=1000)
    verified: bool = False
    source: str | None = Field(default="admin:console", max_length=255)


class PhraseUpdateIn(BaseModel):
    native_text: str | None = Field(default=None, min_length=1, max_length=1000)
    vi_text: str | None = Field(default=None, min_length=1, max_length=1000)
    en_text: str | None = Field(default=None, max_length=1000)
    verified: bool | None = None
    source: str | None = Field(default=None, max_length=255)


def _staff(user: User) -> User:
    if user.role not in ("reviewer", "admin"):
        raise HTTPException(
            status_code=403,
            detail={"code": "forbidden", "message": "Chỉ quản trị hoặc người rà soát mới vào được."},
        )
    return user


def _admin(user: User) -> User:
    if user.role != "admin":
        raise HTTPException(
            status_code=403,
            detail={"code": "forbidden", "message": "Chỉ tài khoản admin mới được quản lý người dùng."},
        )
    return user


def _user_out(row: User) -> dict:
    return {
        "id": row.id,
        "email": row.email,
        "display_name": row.display_name,
        "role": row.role,
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }


def _report_out(row: ViolationReport, *, reporter_name: str | None = None, target_user_name: str | None = None) -> dict:
    return {
        "id": row.id,
        "reporter_id": row.reporter_id,
        "reporter_name": reporter_name,
        "target_type": row.target_type,
        "target_id": row.target_id,
        "target_user_id": row.target_user_id,
        "target_user_name": target_user_name,
        "reason": row.reason,
        "details": row.details,
        "status": row.status,
        "resolver_id": row.resolver_id,
        "resolution_note": row.resolution_note,
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "resolved_at": row.resolved_at.isoformat() if row.resolved_at else None,
    }


def _phrase_out(row: Phrase) -> dict:
    return {
        "id": row.id,
        "lesson_id": row.lesson_id,
        "native_text": row.native_text,
        "vi_text": row.vi_text,
        "en_text": row.en_text,
        "verified": row.verified,
        "source": row.source,
    }


def _lesson_summary(row: Lesson, *, phrase_total: int, phrase_verified: int, question_total: int) -> dict:
    return {
        "id": row.id,
        "language_code": row.language_code,
        "title_vi": row.title_vi,
        "title_en": row.title_en,
        "summary_vi": row.summary_vi,
        "summary_en": row.summary_en,
        "level": row.level,
        "phrase_total": phrase_total,
        "phrase_verified": phrase_verified,
        "question_total": question_total,
    }


@router.get("/stats")
async def stats(
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    _staff(user)
    contrib_rows = (
        await db.execute(select(Contribution.status, func.count()).group_by(Contribution.status))
    ).all()
    by_status = {status: count for status, count in contrib_rows}
    heritage_rows = (
        await db.execute(select(HeritagePost.status, func.count()).group_by(HeritagePost.status))
    ).all()
    heritage_by_status = {status: count for status, count in heritage_rows}
    role_rows = (await db.execute(select(User.role, func.count()).group_by(User.role))).all()
    by_role = {role: count for role, count in role_rows}
    translations = await db.scalar(select(func.count()).select_from(TranslationLog)) or 0
    quiz_attempts = await db.scalar(select(func.count()).select_from(QuizAttempt)) or 0
    users = await db.scalar(select(func.count()).select_from(User)) or 0
    lessons = await db.scalar(select(func.count()).select_from(Lesson)) or 0
    phrases = await db.scalar(select(func.count()).select_from(Phrase)) or 0
    phrases_verified = await db.scalar(select(func.count()).select_from(Phrase).where(Phrase.verified.is_(True))) or 0
    heritage = await db.scalar(select(func.count()).select_from(HeritageItem)) or 0
    peoples = await db.scalar(select(func.count()).select_from(EthnicGroup)) or 0
    languages = await db.scalar(select(func.count()).select_from(Language)) or 0
    questions = await db.scalar(select(func.count()).select_from(QuizQuestion)) or 0
    open_reports = (
        await db.scalar(
            select(func.count()).select_from(ViolationReport).where(ViolationReport.status.in_(("open", "reviewing")))
        )
        or 0
    )

    now = datetime.now(timezone.utc)
    start_day = (now - timedelta(days=13)).replace(hour=0, minute=0, second=0, microsecond=0)
    # Aggregate in Python — SQLite + cast(Date) can break SQLAlchemy date processors.
    created_ats = (
        await db.scalars(select(Contribution.created_at).where(Contribution.created_at >= start_day))
    ).all()
    timeline_map: dict[str, int] = {}
    for created_at in created_ats:
        if created_at is None:
            continue
        day_key = created_at.astimezone(timezone.utc).date().isoformat() if created_at.tzinfo else created_at.date().isoformat()
        timeline_map[day_key] = timeline_map.get(day_key, 0) + 1
    contributions_timeline = []
    for offset in range(13, -1, -1):
        day = (now - timedelta(days=offset)).date().isoformat()
        contributions_timeline.append({"date": day, "count": timeline_map.get(day, 0)})

    lang_rows = (
        await db.execute(
            select(Contribution.language_code, Language.name_vi, func.count())
            .outerjoin(Language, Language.code == Contribution.language_code)
            .group_by(Contribution.language_code, Language.name_vi)
            .order_by(func.count().desc())
        )
    ).all()
    contributions_by_language = [
        {
            "language_code": code,
            "language_name": name or code,
            "count": int(count),
        }
        for code, name, count in lang_rows
    ]

    return {
        "users": users,
        "users_by_role": {
            "member": by_role.get("member", 0),
            "reviewer": by_role.get("reviewer", 0),
            "admin": by_role.get("admin", 0),
        },
        "contributions_by_status": {
            "pending": by_status.get("pending", 0),
            "approved": by_status.get("approved", 0),
            "rejected": by_status.get("rejected", 0),
        },
        "heritage_posts_by_status": {
            "pending": heritage_by_status.get("pending", 0),
            "approved": heritage_by_status.get("approved", 0),
            "rejected": heritage_by_status.get("rejected", 0),
        },
        "contributions_timeline": contributions_timeline,
        "contributions_by_language": contributions_by_language,
        "open_reports": open_reports,
        "translation_logs": translations,
        "quiz_attempts": quiz_attempts,
        "languages": languages,
        "peoples": peoples,
        "heritage_items": heritage,
        "lessons": lessons,
        "phrases": phrases,
        "phrases_verified": phrases_verified,
        "quiz_questions": questions,
        "generated_at": datetime.now(timezone.utc).isoformat(),
    }


@router.get("/users")
async def list_users(
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[dict]:
    _admin(user)
    rows = (await db.scalars(select(User).order_by(User.created_at.desc()))).all()
    return [_user_out(row) for row in rows]


@router.patch("/users/{user_id}/role")
async def set_role(
    user_id: str,
    body: RoleIn,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    _admin(user)
    if body.role not in ALLOWED_ROLES:
        raise HTTPException(
            status_code=400,
            detail={"code": "invalid_role", "message": "Vai trò không hợp lệ."},
        )
    target = await db.get(User, user_id)
    if target is None:
        raise HTTPException(
            status_code=404,
            detail={"code": "not_found", "message": "Không thấy người dùng."},
        )
    if target.id == user.id and body.role != "admin":
        raise HTTPException(
            status_code=400,
            detail={
                "code": "cannot_demote_self",
                "message": "Không thể hạ quyền admin của chính mình.",
            },
        )
    target.role = body.role
    await db.commit()
    await db.refresh(target)
    return _user_out(target)


@router.post("/users", status_code=201)
async def create_user(
    body: UserCreateIn,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    _admin(user)
    email = str(body.email).strip().lower()
    existing = await db.scalar(select(User).where(User.email == email))
    if existing is not None:
        raise HTTPException(
            status_code=409,
            detail={"code": "email_taken", "message": "Email đã được sử dụng."},
        )
    row = User(
        email=email,
        password_hash=hash_password(body.password),
        display_name=body.display_name.strip(),
        role=body.role,
        created_at=datetime.now(timezone.utc),
    )
    db.add(row)
    await db.commit()
    await db.refresh(row)
    return _user_out(row)


@router.patch("/users/{user_id}")
async def update_user(
    user_id: str,
    body: UserUpdateIn,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    _admin(user)
    target = await db.get(User, user_id)
    if target is None:
        raise HTTPException(status_code=404, detail={"code": "not_found", "message": "Không thấy người dùng."})
    if body.email is not None:
        email = str(body.email).strip().lower()
        clash = await db.scalar(select(User).where(User.email == email, User.id != user_id))
        if clash is not None:
            raise HTTPException(
                status_code=409,
                detail={"code": "email_taken", "message": "Email đã được sử dụng."},
            )
        target.email = email
    if body.display_name is not None:
        target.display_name = body.display_name.strip()
    if body.role is not None:
        if target.id == user.id and body.role != "admin":
            raise HTTPException(
                status_code=400,
                detail={
                    "code": "cannot_demote_self",
                    "message": "Không thể hạ quyền admin của chính mình.",
                },
            )
        target.role = body.role
    if body.password is not None:
        target.password_hash = hash_password(body.password)
    await db.commit()
    await db.refresh(target)
    return _user_out(target)


@router.delete("/users/{user_id}", status_code=204)
async def delete_user(
    user_id: str,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> None:
    _admin(user)
    if user_id == user.id:
        raise HTTPException(
            status_code=400,
            detail={"code": "cannot_delete_self", "message": "Không thể xoá tài khoản đang đăng nhập."},
        )
    target = await db.get(User, user_id)
    if target is None:
        raise HTTPException(status_code=404, detail={"code": "not_found", "message": "Không thấy người dùng."})
    contribs = await db.scalar(select(func.count()).select_from(Contribution).where(Contribution.user_id == user_id)) or 0
    posts = await db.scalar(select(func.count()).select_from(HeritagePost).where(HeritagePost.author_id == user_id)) or 0
    if contribs or posts:
        raise HTTPException(
            status_code=400,
            detail={
                "code": "user_has_content",
                "message": "Không xoá được: người dùng còn đóng góp hoặc bài di sản. Hãy hạ quyền thay vì xoá.",
            },
        )
    await db.delete(target)
    await db.commit()


@router.get("/reports")
async def list_reports(
    status: str | None = None,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[dict]:
    _admin(user)
    query = select(ViolationReport).order_by(ViolationReport.created_at.desc())
    if status:
        if status not in ALLOWED_REPORT_STATUSES:
            raise HTTPException(status_code=400, detail={"code": "invalid_status", "message": "Trạng thái không hợp lệ."})
        query = query.where(ViolationReport.status == status)
    rows = (await db.scalars(query.limit(100))).all()
    user_ids = {row.reporter_id for row in rows if row.reporter_id} | {
        row.target_user_id for row in rows if row.target_user_id
    }
    names: dict[str, str] = {}
    if user_ids:
        name_rows = (await db.execute(select(User.id, User.display_name).where(User.id.in_(user_ids)))).all()
        names = {uid: name for uid, name in name_rows}
    return [
        _report_out(
            row,
            reporter_name=names.get(row.reporter_id or ""),
            target_user_name=names.get(row.target_user_id or ""),
        )
        for row in rows
    ]


@router.post("/reports", status_code=201)
async def create_report(
    body: ReportCreateIn,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    _admin(user)
    if body.target_type not in ALLOWED_TARGET_TYPES:
        raise HTTPException(status_code=400, detail={"code": "invalid_target", "message": "Loại đối tượng không hợp lệ."})
    if body.target_user_id:
        target_user = await db.get(User, body.target_user_id)
        if target_user is None:
            raise HTTPException(status_code=404, detail={"code": "not_found", "message": "Không thấy người bị báo cáo."})
    row = ViolationReport(
        reporter_id=user.id,
        target_type=body.target_type,
        target_id=body.target_id,
        target_user_id=body.target_user_id,
        reason=body.reason.strip(),
        details=(body.details or "").strip(),
        status="open",
        created_at=datetime.now(timezone.utc),
    )
    db.add(row)
    await db.commit()
    await db.refresh(row)
    target_name = None
    if row.target_user_id:
        target = await db.get(User, row.target_user_id)
        target_name = target.display_name if target else None
    return _report_out(row, reporter_name=user.display_name, target_user_name=target_name)


@router.patch("/reports/{report_id}")
async def update_report(
    report_id: str,
    body: ReportUpdateIn,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    _admin(user)
    row = await db.get(ViolationReport, report_id)
    if row is None:
        raise HTTPException(status_code=404, detail={"code": "not_found", "message": "Không thấy báo cáo."})
    if body.status is not None:
        row.status = body.status
        if body.status in ("resolved", "dismissed"):
            row.resolver_id = user.id
            row.resolved_at = datetime.now(timezone.utc)
        elif body.status in ("open", "reviewing"):
            row.resolver_id = None
            row.resolved_at = None
    if body.resolution_note is not None:
        row.resolution_note = body.resolution_note.strip() or None
    await db.commit()
    await db.refresh(row)
    names: dict[str, str] = {}
    ids = [uid for uid in (row.reporter_id, row.target_user_id) if uid]
    if ids:
        name_rows = (await db.execute(select(User.id, User.display_name).where(User.id.in_(ids)))).all()
        names = {uid: name for uid, name in name_rows}
    return _report_out(
        row,
        reporter_name=names.get(row.reporter_id or ""),
        target_user_name=names.get(row.target_user_id or ""),
    )


@router.get("/lessons")
async def list_lessons(
    language_code: str | None = None,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[dict]:
    _staff(user)
    query = select(Lesson).options(selectinload(Lesson.phrases), selectinload(Lesson.questions)).order_by(Lesson.title_vi)
    if language_code:
        query = query.where(Lesson.language_code == language_code)
    rows = (await db.scalars(query)).all()
    return [
        _lesson_summary(
            row,
            phrase_total=len(row.phrases),
            phrase_verified=sum(1 for item in row.phrases if item.verified),
            question_total=len(row.questions),
        )
        for row in rows
    ]


@router.get("/lessons/{lesson_id}")
async def get_lesson(
    lesson_id: str,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    _staff(user)
    row = await db.scalar(
        select(Lesson)
        .where(Lesson.id == lesson_id)
        .options(selectinload(Lesson.phrases), selectinload(Lesson.questions))
    )
    if row is None:
        raise HTTPException(status_code=404, detail={"code": "not_found", "message": "Không thấy bài học."})
    payload = _lesson_summary(
        row,
        phrase_total=len(row.phrases),
        phrase_verified=sum(1 for item in row.phrases if item.verified),
        question_total=len(row.questions),
    )
    payload["phrases"] = [_phrase_out(item) for item in row.phrases]
    return payload


@router.patch("/lessons/{lesson_id}")
async def update_lesson(
    lesson_id: str,
    body: LessonUpdateIn,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    _staff(user)
    row = await db.get(Lesson, lesson_id)
    if row is None:
        raise HTTPException(status_code=404, detail={"code": "not_found", "message": "Không thấy bài học."})
    if body.title_vi is not None:
        row.title_vi = body.title_vi.strip()
    if body.title_en is not None:
        row.title_en = body.title_en.strip()
    if body.summary_vi is not None:
        row.summary_vi = body.summary_vi.strip()
    if body.summary_en is not None:
        row.summary_en = body.summary_en.strip()
    if body.level is not None:
        if body.level not in ALLOWED_LEVELS:
            raise HTTPException(status_code=400, detail={"code": "invalid_level", "message": "Cấp độ không hợp lệ."})
        row.level = body.level
    await db.commit()
    refreshed = await db.scalar(
        select(Lesson)
        .where(Lesson.id == lesson_id)
        .options(selectinload(Lesson.phrases), selectinload(Lesson.questions))
    )
    assert refreshed is not None
    payload = _lesson_summary(
        refreshed,
        phrase_total=len(refreshed.phrases),
        phrase_verified=sum(1 for item in refreshed.phrases if item.verified),
        question_total=len(refreshed.questions),
    )
    payload["phrases"] = [_phrase_out(item) for item in refreshed.phrases]
    return payload


@router.post("/lessons/{lesson_id}/phrases", status_code=201)
async def add_phrase(
    lesson_id: str,
    body: PhraseIn,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    _staff(user)
    lesson = await db.get(Lesson, lesson_id)
    if lesson is None:
        raise HTTPException(status_code=404, detail={"code": "not_found", "message": "Không thấy bài học."})
    native = " ".join(body.native_text.split())
    vi = " ".join(body.vi_text.split())
    row = Phrase(
        id=sid(f"admin-phrase:{lesson_id}:{native}:{vi}"),
        lesson_id=lesson_id,
        native_text=native,
        vi_text=vi,
        en_text=(body.en_text or "").strip(),
        verified=body.verified,
        source=body.source or "admin:console",
    )
    db.add(row)
    await db.commit()
    await db.refresh(row)
    return _phrase_out(row)


@router.patch("/phrases/{phrase_id}")
async def update_phrase(
    phrase_id: str,
    body: PhraseUpdateIn,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    _staff(user)
    row = await db.get(Phrase, phrase_id)
    if row is None:
        raise HTTPException(status_code=404, detail={"code": "not_found", "message": "Không thấy câu mẫu."})
    if body.native_text is not None:
        row.native_text = " ".join(body.native_text.split())
    if body.vi_text is not None:
        row.vi_text = " ".join(body.vi_text.split())
    if body.en_text is not None:
        row.en_text = body.en_text.strip()
    if body.verified is not None:
        row.verified = body.verified
    if body.source is not None:
        row.source = body.source
    await db.commit()
    await db.refresh(row)
    return _phrase_out(row)


@router.delete("/phrases/{phrase_id}", status_code=204)
async def delete_phrase(
    phrase_id: str,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> None:
    _staff(user)
    row = await db.get(Phrase, phrase_id)
    if row is None:
        raise HTTPException(status_code=404, detail={"code": "not_found", "message": "Không thấy câu mẫu."})
    await db.delete(row)
    await db.commit()
