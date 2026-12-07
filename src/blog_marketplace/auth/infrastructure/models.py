from uuid import UUID

from sqlalchemy.orm import Mapped, mapped_column

from blog_marketplace.db_base import Base


class UserModel(Base):
    __tablename__ = "users"

    id: Mapped[UUID] = mapped_column(primary_key=True)
    name: Mapped[str]
    email: Mapped[str] = mapped_column(unique=True)
    phone: Mapped[str] = mapped_column(unique=True)
    password_hash: Mapped[str]
