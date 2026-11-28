"""Local demo fixtures for the staff console.

Ethnic-side fields never invent spoken minority-language sentences. Pending
pairs use Vietnamese fieldwork slot labels on the ethnic side and real
Vietnamese glosses on the vi side, so the review queue looks populated without
entering unverified ethnic speech into training data.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import hash_password
from app.models import Contribution, Lesson, Phrase, QuizAttempt, TranslationLog, User
from app.seed import sid

DEMO_USERS = [
    ("lan.nguyen@ngonsacviet.example.com", "Member1234", "Nguyễn Thị Lan", "member"),
    ("hung.tran@ngonsacviet.example.com", "Member1234", "Trần Văn Hùng", "member"),
    ("mai.pham@ngonsacviet.example.com", "Member1234", "Phạm Thu Mai", "reviewer"),
]

# Ethnic side = fieldwork slot label (Vietnamese), not fabricated ethnic speech.
PENDING = [
    (
        "tyz",
        "bản ghi cộng đồng · chào hỏi",
        "Xin chào",
        "Thu thập tại Cao Bằng — chờ cộng tác viên xác nhận chính tả.",
        "pending",
    ),
    (
        "rad",
        "bản ghi cộng đồng · cảm ơn",
        "Cảm ơn bạn",
        "Ghi tại Buôn Ma Thuột — cần đối chiếu với người bản ngữ.",
        "pending",
    ),
    (
        "hmn",
        "bản ghi cộng đồng · tạm biệt",
        "Tạm biệt",
        "Hà Giang — orthography trong nước, không dùng RPA hải ngoại.",
        "pending",
    ),
    (
        "jra",
        "bản ghi cộng đồng · hỏi đường",
        "Xin hỏi đường đi đâu?",
        "Gia Lai — chờ rà soát trước khi đưa vào bài học.",
        "pending",
    ),
    (
        "cjm",
        "bản ghi cộng đồng · chào buổi sáng",
        "Chào buổi sáng",
        "Ninh Thuận — bản Latin học liệu; Akhar Thrah là lớp OCR riêng.",
        "pending",
    ),
]

APPROVED = [
    (
        "tyz",
        "bản ghi đã duyệt · số đếm 1",
        "Một",
        "Đã đối chiếu với cộng tác viên Tày.",
    ),
    (
        "rad",
        "bản ghi đã duyệt · số đếm 2",
        "Hai",
        "Đã đối chiếu với cộng tác viên Ê Đê.",
    ),
]

REJECTED = [
    (
        "hmn",
        "bản ghi lỗi · trộn orthography",
        "Xin chào",
        "Từ chối: nghi trộn RPA hải ngoại.",
        "Vui lòng gửi lại theo chính tả trong nước.",
    ),
]

# Unverified lesson phrases — slot labels only until a reviewer verifies.
LESSON_PHRASES = [
    ("tyz", "bản ghi bài học · chào", "Xin chào", "Hello", False),
    ("rad", "bản ghi bài học · cảm ơn", "Cảm ơn", "Thank you", False),
    ("hmn", "bản ghi bài học · tạm biệt", "Tạm biệt", "Goodbye", False),
    ("jra", "bản ghi bài học · vâng", "Vâng", "Yes", True),
    ("cjm", "bản ghi bài học · không", "Không", "No", True),
]

TRANSLATION_SAMPLES = [
    ("xin chào", "Hello"),
    ("cảm ơn", "Thank you"),
    ("tạm biệt", "Goodbye"),
    ("chúc ngủ ngon", "Good night"),
    ("hẹn gặp lại", "See you again"),
]


async def seed_demo_data(session: AsyncSession) -> None:
    """Idempotent local fixtures. Also clears legacy DEMO_/mock:* rows."""
    await _purge_legacy_fixtures(session)
    now = datetime.now(timezone.utc)

    members: list[User] = []
    for email, password, name, role in DEMO_USERS:
        row = await session.scalar(select(User).where(User.email == email))
        if row is None:
            row = User(
                email=email,
                password_hash=hash_password(password),
                display_name=name,
                role=role,
                created_at=now - timedelta(days=5),
            )
            session.add(row)
            await session.flush()
        else:
            row.display_name = name
            row.role = role
        members.append(row)

    author = members[0]
    reviewer = members[2] if len(members) > 2 else members[0]

    for index, (lang, native, vi, note, status) in enumerate(PENDING):
        client_id = f"seed-pending-{lang}-{index + 1:02d}"
        existing = await session.scalar(select(Contribution).where(Contribution.client_id == client_id))
        if existing is not None:
            continue
        created = now - timedelta(hours=8 - index)
        session.add(
            Contribution(
                client_id=client_id,
                user_id=author.id,
                language_code=lang,
                source_lang=lang,
                target_lang="vi",
                source_text=native,
                target_text=vi,
                note=note,
                status=status,
                created_at=created,
                updated_at=created,
            )
        )

    for index, (lang, native, vi, note) in enumerate(APPROVED):
        client_id = f"seed-approved-{lang}-{index + 1:02d}"
        existing = await session.scalar(select(Contribution).where(Contribution.client_id == client_id))
        if existing is not None:
            continue
        created = now - timedelta(days=2, hours=index)
        session.add(
            Contribution(
                client_id=client_id,
                user_id=author.id,
                language_code=lang,
                source_lang=lang,
                target_lang="vi",
                source_text=native,
                target_text=vi,
                note=note,
                status="approved",
                reviewer_id=reviewer.id,
                review_note="Đã duyệt cho kho bài học.",
                created_at=created,
                updated_at=created + timedelta(hours=1),
            )
        )

    for index, (lang, native, vi, note, review_note) in enumerate(REJECTED):
        client_id = f"seed-rejected-{lang}-{index + 1:02d}"
        existing = await session.scalar(select(Contribution).where(Contribution.client_id == client_id))
        if existing is not None:
            continue
        created = now - timedelta(days=1, hours=index)
        session.add(
            Contribution(
                client_id=client_id,
                user_id=author.id,
                language_code=lang,
                source_lang=lang,
                target_lang="vi",
                source_text=native,
                target_text=vi,
                note=note,
                status="rejected",
                reviewer_id=reviewer.id,
                review_note=review_note,
                created_at=created,
                updated_at=created + timedelta(minutes=40),
            )
        )

    for lang, native, vi, en, verified in LESSON_PHRASES:
        lesson = await session.scalar(select(Lesson).where(Lesson.language_code == lang).limit(1))
        if lesson is None:
            continue
        exists = await session.scalar(
            select(Phrase).where(
                Phrase.lesson_id == lesson.id,
                Phrase.native_text == native,
                Phrase.vi_text == vi,
            )
        )
        if exists is not None:
            continue
        session.add(
            Phrase(
                id=sid(f"seed-phrase:{lang}:{native}"),
                lesson_id=lesson.id,
                native_text=native,
                vi_text=vi,
                en_text=en,
                verified=verified,
                source="community:seed",
            )
        )

    log_marker = await session.scalar(
        select(TranslationLog)
        .where(TranslationLog.source_text == "xin chào", TranslationLog.engine == "glossary")
        .limit(1)
    )
    if log_marker is None:
        for offset, (src, out) in enumerate(TRANSLATION_SAMPLES):
            session.add(
                TranslationLog(
                    user_id=author.id,
                    mode="text",
                    source_lang="vi",
                    target_lang="en",
                    source_text=src,
                    output_text=out,
                    route="direct",
                    engine="glossary",
                    created_at=now - timedelta(hours=offset + 1),
                )
            )

    for member in members[:2]:
        lesson = await session.scalar(select(Lesson).limit(1))
        if lesson is None:
            break
        attempt = await session.scalar(
            select(QuizAttempt)
            .where(QuizAttempt.user_id == member.id, QuizAttempt.lesson_id == lesson.id)
            .limit(1)
        )
        if attempt is None:
            session.add(
                QuizAttempt(
                    user_id=member.id,
                    lesson_id=lesson.id,
                    score=2,
                    total=3,
                    created_at=now - timedelta(hours=2),
                )
            )


async def _purge_legacy_fixtures(session: AsyncSession) -> None:
    await session.execute(delete(Contribution).where(Contribution.client_id.like("mock-pending-%")))
    await session.execute(delete(Contribution).where(Contribution.client_id.like("seed-pending-%")))
    await session.execute(delete(Contribution).where(Contribution.client_id.like("seed-approved-%")))
    await session.execute(delete(Contribution).where(Contribution.client_id.like("seed-rejected-%")))
    await session.execute(delete(Phrase).where(Phrase.source.in_(("mock:seed", "community:seed"))))
    await session.execute(delete(Phrase).where(Phrase.native_text.like("DEMO_%")))
    await session.execute(delete(Phrase).where(Phrase.native_text.like("bản ghi %")))
