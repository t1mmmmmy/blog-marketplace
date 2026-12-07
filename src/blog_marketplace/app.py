from fastapi import FastAPI

from blog_marketplace.articles.api.router import router as article_router
from blog_marketplace.auth.api.middleware import authenticate_request
from blog_marketplace.auth.api.router import router as auth_router

app = FastAPI()
app.middleware("http")(authenticate_request)
app.include_router(auth_router)
app.include_router(article_router)
