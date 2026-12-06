from typing import Annotated, Self
from uuid import UUID

import phonenumbers
from pydantic import (
    BaseModel,
    EmailStr,
    Field,
    SecretStr,
    StringConstraints,
    field_validator,
    model_validator,
)


class UserRegisterRequest(BaseModel):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
    email: EmailStr
    phone: str
    password: SecretStr = Field(min_length=8, max_length=64)
    password_confirmation: SecretStr = Field(min_length=8, max_length=64)

    @field_validator("phone")
    @classmethod
    def validate_phone_number(cls, value: str) -> str:
        try:
            number = phonenumbers.parse(value, "RU")
        except phonenumbers.NumberParseException as exc:
            raise ValueError("Не удалось распознать номер") from exc

        if not phonenumbers.is_valid_number(number):
            raise ValueError("Некорректный номер телефона")

        return phonenumbers.format_number(number, phonenumbers.PhoneNumberFormat.E164)

    @model_validator(mode="after")
    def check_password_match(self) -> Self:
        if self.password != self.password_confirmation:
            raise ValueError("Пароли не совпадают")
        return self


class UserLoginRequest(BaseModel):
    email: EmailStr
    password: SecretStr


class UserResponse(BaseModel):
    id: UUID
    name: str
    email: EmailStr
    phone: str
