from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import User
from ..rate_limit import limit
from ..schemas import LoginIn, RegisterIn, TokenOut, UserOut
from ..security import create_access_token, current_user, get_db, hash_password, verify_password

router = APIRouter(prefix="/api/auth", tags=["auth"])


def _user_out(u: User) -> UserOut:
    return UserOut(id=u.id, email=u.email, display_name=u.display_name, is_admin=u.is_admin)


def _token(request: Request, u: User) -> TokenOut:
    s = request.app.state.settings
    return TokenOut(access_token=create_access_token(u.id, s.app_secret_key, s.access_token_ttl_minutes),
                    user=_user_out(u))


@router.post("/register", response_model=TokenOut, status_code=201,
             dependencies=[Depends(limit("auth", "rate_limit_auth_per_min"))])
async def register(body: RegisterIn, request: Request, db: AsyncSession = Depends(get_db)):
    settings = request.app.state.settings
    if not settings.allow_registration:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Registration is disabled")
    email = body.email.lower()
    user = User(email=email, display_name=body.display_name.strip(),
                password_hash=hash_password(body.password), is_admin=email in settings.admin_email_set)
    db.add(user)
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, "An account with this email already exists")
    return _token(request, user)


@router.post("/login", response_model=TokenOut,
             dependencies=[Depends(limit("auth", "rate_limit_auth_per_min"))])
async def login(body: LoginIn, request: Request, db: AsyncSession = Depends(get_db)):
    user = (await db.execute(select(User).where(User.email == body.email.lower()))).scalar_one_or_none()
    if user is None or not verify_password(body.password, user.password_hash):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Incorrect email or password")
    return _token(request, user)


@router.get("/me", response_model=UserOut)
async def me(user: User = Depends(current_user)):
    return _user_out(user)
