from fastapi import APIRouter, HTTPException

from blog_marketplace.auth.api.errors import RegistrationConflict
from blog_marketplace.auth.api.schemas import UserRegisterRequest, UserResponse
from blog_marketplace.auth.services.registration import register_user
from blog_marketplace.database import SessionDep

router = APIRouter()


@router.post("/register", response_model=UserResponse, status_code=201)
async def register(data: UserRegisterRequest, session: SessionDep) -> UserResponse:
    try:
        return await register_user(data, session=session)
    except RegistrationConflict as e:
        raise HTTPException(status_code=409, detail=str(e)) from e
