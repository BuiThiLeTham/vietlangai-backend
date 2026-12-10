"""Replace lesson quizzes with MCQs built only from verified flashcard phrases.

No invented trivia (family/script/region). Distractors come from other phrases
in the same lesson (or same language). Never invent answer text.
"""

from __future__ import annotations

import asyncio
import random
import uuid
from datetime import datetime, timezone

from sqlalchemy import delete, select
from sqlalchemy.orm import selectinload

from app.core import db as db_mod
from app.core.config import get_settings
from app.models import Lesson, QuizChoice, QuizQuestion

NS = uuid.UUID("6f1d6b6a-1c1e-4a7a-9a1a-0c0a0a0a0a0a")
MAX_QUESTIONS = 8
RNG = random.Random(42)


def sid(name: str) -> str:
    return str(uuid.uuid5(NS, name))


def _unique(values: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for value in values:
        key = value.strip()
        if not key or key in seen:
            continue
        seen.add(key)
        out.append(key)
    return out


def _pick_distractors(correct: str, pool: list[str], need: int = 3) -> list[str]:
    candidates = [item for item in _unique(pool) if item != correct]
    RNG.shuffle(candidates)
    return candidates[:need]


async def _clear_quiz(session, lesson_id: str) -> None:
    old = (
        await session.scalars(select(QuizQuestion).where(QuizQuestion.lesson_id == lesson_id))
    ).all()
    for question in old:
        await session.execute(delete(QuizChoice).where(QuizChoice.question_id == question.id))
        await session.delete(question)
    await session.flush()


async def _add_mcq(
    session,
    *,
    lesson_id: str,
    key: str,
    prompt_vi: str,
    prompt_en: str,
    correct: str,
    distractors: list[str],
    explanation_vi: str,
    explanation_en: str,
) -> bool:
    options = _unique([correct, *distractors])
    if correct not in options or len(options) < 2:
        return False
    # Prefer 4 choices when possible.
    while len(options) < 4 and distractors:
        break
    distractors = [item for item in options if item != correct][:3]
    options = [correct, *distractors]
    shift = sum(ord(ch) for ch in key) % len(options)
    options = options[shift:] + options[:shift]

    qid = sid(f"vocabq:{key}")
    session.add(
        QuizQuestion(
            id=qid,
            lesson_id=lesson_id,
            prompt_vi=prompt_vi,
            prompt_en=prompt_en,
            explanation_vi=explanation_vi,
            explanation_en=explanation_en,
        )
    )
    for index, text in enumerate(options):
        session.add(
            QuizChoice(
                id=sid(f"vocabc:{key}:{index}:{text[:48]}"),
                question_id=qid,
                text_vi=text,
                text_en=text,
                is_correct=text == correct,
            )
        )
    return True


async def _build_for_lesson(session, lesson: Lesson, lang_name: str) -> int:
    phrases = [
        row
        for row in lesson.phrases
        if row.verified and row.native_text.strip() and row.vi_text.strip()
    ]
    await _clear_quiz(session, lesson.id)
    if len(phrases) < 2:
        return 0

    natives = [row.native_text.strip() for row in phrases]
    vis = [row.vi_text.strip() for row in phrases]
    created = 0

    # Alternate native→vi and vi→native across the deck.
    for index, phrase in enumerate(phrases[:MAX_QUESTIONS]):
        native = phrase.native_text.strip()
        vi = phrase.vi_text.strip()
        if index % 2 == 0:
            distractors = _pick_distractors(vi, vis)
            ok = await _add_mcq(
                session,
                lesson_id=lesson.id,
                key=f"{lesson.language_code}:n2v:{phrase.id}",
                prompt_vi=f'“{native}” nghĩa tiếng Việt là gì?',
                prompt_en=f'What does “{native}” mean in Vietnamese?',
                correct=vi,
                distractors=distractors,
                explanation_vi=f'“{native}” → “{vi}”.',
                explanation_en=f'“{native}” → “{vi}”.',
            )
        else:
            distractors = _pick_distractors(native, natives)
            ok = await _add_mcq(
                session,
                lesson_id=lesson.id,
                key=f"{lesson.language_code}:v2n:{phrase.id}",
                prompt_vi=f'“{vi}” trong tiếng {lang_name} viết thế nào?',
                prompt_en=f'How do you say “{vi}” in {lang_name}?',
                correct=native,
                distractors=distractors,
                explanation_vi=f'“{vi}” → “{native}”.',
                explanation_en=f'“{vi}” → “{native}”.',
            )
        if ok:
            created += 1
    return created


async def main() -> None:
    get_settings.cache_clear()
    settings = get_settings()
    await db_mod.init_db(settings.database_url)
    assert db_mod.SessionLocal is not None

    async with db_mod.SessionLocal() as session:
        lessons = (
            await session.scalars(
                select(Lesson).options(selectinload(Lesson.phrases)).order_by(Lesson.language_code)
            )
        ).all()
        total_q = 0
        for lesson in lessons:
            # Prefer Vietnamese lesson title fragment; fall back to code.
            lang_name = (
                lesson.title_vi.replace("Làm quen với ", "").removeprefix("Tiếng ").strip()
                or lesson.language_code
            )
            n = await _build_for_lesson(session, lesson, lang_name)
            total_q += n
            print(f"{lesson.language_code}: phrases={sum(1 for p in lesson.phrases if p.verified)} questions={n}")
        await session.commit()
        print(f"done questions={total_q} at {datetime.now(timezone.utc).isoformat()}")


if __name__ == "__main__":
    asyncio.run(main())
