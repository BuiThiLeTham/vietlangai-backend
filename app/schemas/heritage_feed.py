from typing import Literal

from pydantic import BaseModel, Field


class HeritagePostReviewIn(BaseModel):
    status: Literal["approved", "rejected"]
    review_note: str | None = Field(default=None, max_length=1000)


class HeritageCommentIn(BaseModel):
    body: str = Field(min_length=1, max_length=2000)


class HeritageTranslateIn(BaseModel):
    target_lang: str = Field(min_length=2, max_length=16)
    source_lang: str = Field(default="auto", min_length=2, max_length=16)
