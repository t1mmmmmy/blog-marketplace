import jwt
from fastapi import Request
from starlette.responses import JSONResponse

from blog_marketplace.auth.services.tokens import decode_access_token

PUBLIC_PATHS = {"/login", "/register", "/docs", "/redoc", "/openapi.json"}


async def authenticate_request(request: Request, call_next):
    if request.url.path in PUBLIC_PATHS:
        return await call_next(request)

    token = request.cookies.get("access_token")
    if not token:
        return JSONResponse(
            status_code=401,
            content={"detail": "Требуется вход"},
        )
    try:
        request.state.user_id = decode_access_token(token)
    except jwt.InvalidTokenError:
        return JSONResponse(
            status_code=401,
            content={"detail": "Недействительный или просроченный токен"},
        )

    return await call_next(request)
