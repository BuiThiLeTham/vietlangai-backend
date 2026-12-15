import uuid
from datetime import datetime, timezone

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.security import hash_password
from app.learn_seed_data import CURATED_CULTURE_QUIZZES, CURATED_LESSON_PHRASES
from app.models import (
    EthnicGroup,
    HeritageItem,
    Language,
    Lesson,
    Phrase,
    QuizChoice,
    QuizQuestion,
    User,
)
from app.paths import load_catalog

NS = uuid.UUID("6f1d6b6a-1c1e-4a7a-9a1a-0c0a0a0a0a0a")
FAMILY_POOL = [
    "Tai-Kadai",
    "Austronesian, Chamic",
    "Hmong-Mien",
    "Austroasiatic, Vietic",
]
SCRIPT_LABELS = {
    "Latn": "Latin",
    "Cham": "Akhar Thrah (Cham)",
    "Khmr": "Chữ Khmer (Khmr)",
    "Hans": "Chữ Hán giản thể (Hans)",
    "Hant": "Chữ Hán phồn thể (Hant)",
    "Laoo": "Chữ Lào (Laoo)",
    "Thai": "Chữ Thái (Thai)",
    "Mymr": "Chữ Shan/Myanmar (Mymr)",
}
SCRIPT_POOL = ["Latin", "Akhar Thrah (Cham)", "Chữ Thái", "Chữ Nôm"]


def sid(name: str) -> str:
    return str(uuid.uuid5(NS, name))


def _rotate(options: list[str], key: str) -> list[str]:
    shift = sum(ord(char) for char in key) % len(options)
    return options[shift:] + options[:shift]


async def seed(session: AsyncSession) -> None:
    catalog = load_catalog()
    languages = {row["code"]: row for row in catalog["languages"]}
    for row in catalog["languages"]:
        current = await session.get(Language, row["code"])
        values = dict(
            iso639_3=row["iso639_3"],
            name_vi=row["name_vi"],
            name_en=row["name_en"],
            script=row["script"],
            family=row["family"],
            role=row["role"],
            evaluation_tier=row["evaluation_tier"],
            orthography=row["orthography"],
        )
        if current is None:
            session.add(Language(code=row["code"], **values))
        else:
            for key, value in values.items():
                setattr(current, key, value)
    await session.flush()

    for row in catalog["peoples"]:
        language = languages[row["language_code"]]
        group = await session.scalar(select(EthnicGroup).where(EthnicGroup.slug == row["slug"]))
        if group is None:
            group = EthnicGroup(id=sid(f"people:{row['slug']}"), slug=row["slug"])
            session.add(group)
        group.name_vi = row["name_vi"]
        group.name_en = row["name_en"]
        group.family = language["family"]
        group.region_vi = row["region_vi"]
        group.region_en = row["region_en"]
        group.origin_vi = row["origin_vi"]
        group.origin_en = row["origin_en"]
        group.language_code = row["language_code"]
        await session.flush()
        await _ensure_heritage(session, group.id, row["slug"])
        await _ensure_lesson(session, group, language, catalog["peoples"])

    settings = get_settings()
    if settings.app_env != "production":
        if settings.seed_demo_user:
            await _ensure_user(
                session,
                email=settings.demo_email,
                password=settings.demo_password,
                display_name=settings.demo_name,
                role="reviewer",
            )
        if settings.seed_admin_user:
            await _ensure_user(
                session,
                email=settings.admin_email,
                password=settings.admin_password,
                display_name=settings.admin_name,
                role="admin",
            )
        if settings.seed_mock_data:
            from app.demo_seed import seed_demo_data

            await seed_demo_data(session)
    await session.commit()


async def _ensure_user(
    session: AsyncSession,
    *,
    email: str,
    password: str,
    display_name: str,
    role: str,
) -> None:
    row = await session.scalar(select(User).where(User.email == email.lower()))
    if row is None:
        session.add(
            User(
                email=email.lower(),
                password_hash=hash_password(password),
                display_name=display_name,
                role=role,
                created_at=datetime.now(timezone.utc),
            )
        )
        return
    row.role = role
    row.display_name = display_name
    # Keep password stable across reseeds so local demos stay loginable.


async def _ensure_heritage(session: AsyncSession, group_id: str, slug: str) -> None:
    catalog = load_catalog()
    for item in catalog["heritage"]:
        if item["slug"] != slug:
            continue
        existing = await session.scalar(
            select(HeritageItem).where(
                HeritageItem.group_id == group_id,
                HeritageItem.title_vi == item["title_vi"],
            )
        )
        if existing is None:
            session.add(
                HeritageItem(
                    group_id=group_id,
                    kind=item["kind"],
                    title_vi=item["title_vi"],
                    title_en=item["title_en"],
                    body_vi=item["body_vi"],
                    body_en=item["body_en"],
                    media_url=None,
                )
            )


async def _ensure_lesson(session, group: EthnicGroup, language: dict, peoples: list[dict]) -> None:
    lesson_id = sid(f"lesson:{group.slug}")
    lesson = await session.get(Lesson, lesson_id)
    if lesson is None:
        lesson = Lesson(
            id=lesson_id,
            language_code=language["code"],
            title_vi=f"Làm quen với {language['name_vi']}",
            title_en=f"Getting started with {language['name_en']}",
            summary_vi=group.origin_vi,
            summary_en=group.origin_en,
            level="basic",
        )
        session.add(lesson)
        await session.flush()
        # Bootstrap catalog quizzes so Learn/CI work out of the box.
        # Prefer replacing these later via scripts/seed_vocab_quizzes.py
        # (verified Phrase flashcards) when phrase data is available.
        await _add_question(
            session,
            lesson_id,
            f"{group.slug}:family",
            f"{group.name_vi} nói ngôn ngữ thuộc họ nào?",
            f"Which family does the language of the {group.name_en} belong to?",
            language["family"],
            language["family"],
            [item for item in FAMILY_POOL if item != language["family"]],
            "Họ ngôn ngữ được ghi trong hồ sơ dân tộc.",
            "The family is stored on the people profile.",
        )
        script_label = SCRIPT_LABELS.get(language["script"], language["script"])
        await _add_question(
            session,
            lesson_id,
            f"{group.slug}:script",
            f"Chữ viết đang theo dõi cho {language['name_vi']} là gì?",
            f"Which writing system is tracked for {language['name_en']}?",
            script_label,
            script_label,
            [item for item in SCRIPT_POOL if item != script_label],
            language["orthography"],
            language["orthography"],
        )
        other_regions = [item["region_vi"] for item in peoples if item["slug"] != group.slug][:3]
        await _add_question(
            session,
            lesson_id,
            f"{group.slug}:region",
            f"{group.name_vi} sinh sống chủ yếu ở đâu?",
            f"Where do the {group.name_en} mainly live?",
            group.region_vi,
            group.region_en,
            other_regions,
            group.region_vi,
            group.region_en,
        )
    # Remove ugly legacy placeholder phrases if present and seed verified lesson phrases idempotently.
    await session.execute(
        delete(Phrase).where(
            Phrase.lesson_id == lesson_id,
            Phrase.native_text.like("bản ghi bài học%"),
        )
    )
    existing_native = set(
        (await session.scalars(select(Phrase.native_text).where(Phrase.lesson_id == lesson_id))).all()
    )
    for native_text, vi_text, en_text, source in CURATED_LESSON_PHRASES.get(language["code"], []):
        if native_text in existing_native:
            continue
        session.add(
            Phrase(
                id=sid(f"phrase:{lesson_id}:{native_text}"),
                lesson_id=lesson_id,
                native_text=native_text,
                vi_text=vi_text,
                en_text=en_text,
                verified=True,
                source=source,
            )
        )
    for suffix, p_vi, p_en, c_vi, c_en, dist, e_vi, e_en in CURATED_CULTURE_QUIZZES.get(language["code"], []):
        q_key = f"{group.slug}:{suffix}"
        if await session.get(QuizQuestion, sid(f"question:{q_key}")) is None:
            await _add_question(session, lesson_id, q_key, p_vi, p_en, c_vi, c_en, dist, e_vi, e_en)


async def _add_question(
    session,
    lesson_id: str,
    key: str,
    prompt_vi: str,
    prompt_en: str,
    correct_vi: str,
    correct_en: str,
    distractors: list[str],
    explanation_vi: str,
    explanation_en: str,
) -> None:
    question_id = sid(f"question:{key}")
    session.add(
        QuizQuestion(
            id=question_id,
            lesson_id=lesson_id,
            prompt_vi=prompt_vi,
            prompt_en=prompt_en,
            explanation_vi=explanation_vi,
            explanation_en=explanation_en,
        )
    )
    options = _rotate([correct_vi, *distractors[:3]], key)
    for label in options:
        session.add(
            QuizChoice(
                id=sid(f"choice:{key}:{label}"),
                question_id=question_id,
                text_vi=label,
                text_en=correct_en if label == correct_vi else label,
                is_correct=label == correct_vi,
            )
        )
