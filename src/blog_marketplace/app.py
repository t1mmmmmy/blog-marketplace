from contextlib import asynccontextmanager

import aioboto3
from botocore.config import Config
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette import status

from blog_marketplace.articles.api.router import router as article_router
from blog_marketplace.articles.infrastructure.storage import ArticleStorage
from blog_marketplace.articles.services.errors import StorageUnavailable
from blog_marketplace.auth.api.middleware import authenticate_request
from blog_marketplace.auth.api.router import router as auth_router
from blog_marketplace.config import StorageSettings


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = StorageSettings()

    session = aioboto3.Session(
        aws_access_key_id=settings.minio_root_user,
        aws_secret_access_key=settings.minio_root_password.get_secret_value(),
        region_name="us-east-1",
    )

    config = Config(
        signature_version="s3v4",
        s3={"addressing_style": "path"},
        connect_timeout=3,
        read_timeout=10,
        retries={
            "mode": "standard",
            "total_max_attempts": 2,
        },
    )

    async with (
        session.client(
            "s3",
            endpoint_url=settings.s3_endpoint,
            config=config,
        ) as internal,
        session.client(
            "s3",
            endpoint_url=settings.s3_public_endpoint,
            config=config,
        ) as public,
    ):
        app.state.storage = ArticleStorage(
            internal=internal,
            public=public,
            bucket=settings.s3_bucket,
        )

        yield


app = FastAPI(lifespan=lifespan)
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


@app.exception_handler(StorageUnavailable)
async def storage_unavailable_exception_handler(
    request: Request,
    exc: StorageUnavailable,
) -> JSONResponse:
    return JSONResponse(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        content={"detail": str(exc)},
    )
