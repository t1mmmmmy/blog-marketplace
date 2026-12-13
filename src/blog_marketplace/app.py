from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette import status

from blog_marketplace.articles.api.router import router as article_router
from blog_marketplace.auth.api.middleware import authenticate_request
from blog_marketplace.auth.api.router import router as auth_router

app = FastAPI()
app.middleware("http")(authenticate_request)
app.include_router(auth_router)
app.include_router(article_router)


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(
    request: Request,
    exc: RequestValidationError,
) -> JSONResponse:
    clean_errors = [
        {
            "loc": error["loc"],
            "msg": error["msg"],
            "type": error["type"],
        }
        for error in exc.errors()
    ]
    return JSONResponse(
        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        content={"detail": clean_errors},
    )
