from pydantic import BaseModel, EmailStr, Field


class RegisterIn(BaseModel):
    email: EmailStr
    password: str = Field(min_length=8, max_length=128)
    display_name: str = Field(min_length=1, max_length=120)


class LoginIn(BaseModel):
    email: EmailStr
    password: str


class RefreshIn(BaseModel):
    refresh_token: str


class ChangePasswordIn(BaseModel):
    current_password: str
    new_password: str = Field(min_length=8, max_length=128)


class ProfileUpdateIn(BaseModel):
    display_name: str | None = Field(default=None, min_length=1, max_length=120)
    email: EmailStr | None = None
    bio: str | None = Field(default=None, max_length=500)


class FeedbackIn(BaseModel):
    category: str = Field(default="feedback", max_length=32)
    subject: str = Field(min_length=3, max_length=200)
    body: str = Field(min_length=5, max_length=4000)
    contact_email: EmailStr | None = None


class GoogleIn(BaseModel):
    id_token: str = Field(min_length=20)


class TokenOut(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"
    expires_in: int


class UserOut(BaseModel):
    id: str
    email: EmailStr
    display_name: str
    role: str
    avatar_url: str | None = None
    bio: str | None = None


class SessionOut(BaseModel):
    id: str
    created_at: str | None = None
    expires_at: str
    current: bool = False
    user_agent: str | None = None
