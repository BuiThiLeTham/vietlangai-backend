from fastapi import APIRouter, Depends, File, Header, Request, UploadFile
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.deps import get_current_user, get_db, get_optional_user
from app.models import User
from app.schemas.auth import (
    ChangePasswordIn,
    FeedbackIn,
    GoogleIn,
    LoginIn,
    ProfileUpdateIn,
    RefreshIn,
    RegisterIn,
    SessionOut,
    TokenOut,
    UserOut,
)
from app.services import auth as auth_service

router = APIRouter(prefix="/auth", tags=["auth"])


def _agent(request: Request) -> str | None:
    return request.headers.get("user-agent")


@router.post("/register", response_model=TokenOut, status_code=201)
async def register(body: RegisterIn, request: Request, db: AsyncSession = Depends(get_db)) -> TokenOut:
    return await auth_service.register(db, body, user_agent=_agent(request))


@router.post("/login", response_model=TokenOut)
async def login(body: LoginIn, request: Request, db: AsyncSession = Depends(get_db)) -> TokenOut:
    return await auth_service.login(db, body, user_agent=_agent(request))


@router.get("/google-config")
async def google_config() -> dict:
    return auth_service.google_config()


@router.post("/google", response_model=TokenOut)
async def google_login(body: GoogleIn, request: Request, db: AsyncSession = Depends(get_db)) -> TokenOut:
    return await auth_service.google_login(db, body, user_agent=_agent(request))


@router.post("/refresh", response_model=TokenOut)
async def refresh(body: RefreshIn, request: Request, db: AsyncSession = Depends(get_db)) -> TokenOut:
    return await auth_service.refresh(db, body, user_agent=_agent(request))


@router.post("/logout", status_code=204)
async def logout(body: RefreshIn, db: AsyncSession = Depends(get_db)) -> None:
    await auth_service.logout(db, body)


@router.get("/me", response_model=UserOut)
async def me(user: User = Depends(get_current_user)) -> UserOut:
    return auth_service.user_out(user)


@router.patch("/me", response_model=UserOut)
async def update_me(
    body: ProfileUpdateIn,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> UserOut:
    return await auth_service.update_profile(db, user, body)


@router.delete("/me", status_code=204)
async def delete_me(
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> None:
    await auth_service.delete_account(db, user)


@router.post("/avatar", response_model=UserOut)
async def upload_avatar(
    file: UploadFile = File(...),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> UserOut:
    data = await file.read()
    return await auth_service.upload_avatar(
        db,
        user,
        image_bytes=data,
        filename=file.filename,
        content_type=file.content_type,
    )


@router.post("/change-password", status_code=204)
async def change_password(
    body: ChangePasswordIn,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> None:
    await auth_service.change_password(db, user, body)


@router.get("/sessions", response_model=list[SessionOut])
async def sessions(
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    x_refresh_token: str | None = Header(default=None, alias="X-Refresh-Token"),
) -> list[SessionOut]:
    return await auth_service.list_sessions(db, user, current_refresh=x_refresh_token)


@router.post("/sessions/revoke-others")
async def revoke_other_sessions(
    body: RefreshIn,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    count = await auth_service.revoke_other_sessions(db, user, current_refresh=body.refresh_token)
    return {"revoked": count}


@router.post("/feedback", status_code=204)
async def feedback(
    body: FeedbackIn,
    db: AsyncSession = Depends(get_db),
    user: User | None = Depends(get_optional_user),
) -> None:
    await auth_service.submit_feedback(db, user, body)
