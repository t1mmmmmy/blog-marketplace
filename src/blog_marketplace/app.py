from fastapi import FastAPI

from blog_marketplace.auth.api.router import router as auth_router

app = FastAPI()
app.include_router(auth_router)
