from fastapi import APIRouter, HTTPException, Request, Response

from blog_marketplace.auth.api.errors import InvalidCredentials, RegistrationConflict
from blog_marketplace.auth.api.schemas import (
    UserLoginRequest,
    UserRegisterRequest,
    UserResponse,
)
from blog_marketplace.auth.services.login import login as login_user
from blog_marketplace.auth.services.registration import register_user
from blog_marketplace.auth.services.tokens import create_access_token, jwt_settings
from blog_marketplace.database import SessionDep

router = APIRouter()


@router.post("/register", response_model=UserResponse, status_code=201)
async def register(data: UserRegisterRequest, session: SessionDep) -> UserResponse:
    try:
        return await register_user(data, session=session)
    except RegistrationConflict as e:
        raise HTTPException(status_code=409, detail=str(e)) from e


@router.post("/login", response_model=UserResponse, status_code=200)
async def login(
    data: UserLoginRequest, session: SessionDep, response: Response
) -> UserResponse:
    try:
        user = await login_user(data, session=session)
    except InvalidCredentials as e:
        raise HTTPException(status_code=401, detail=str(e)) from e

    response.set_cookie(
        key="access_token",
        value=create_access_token(user.id),
        max_age=jwt_settings.jwt_ttl_seconds,
        httponly=True,
        secure=jwt_settings.jwt_cookie_secure,
        samesite="lax",
        path="/",
    )
    return user


@router.get("/me")
async def me(request: Request):
    return {"id": request.state.user_id}
