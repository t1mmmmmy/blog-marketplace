from datetime import datetime
from uuid import UUID

from sqlalchemy import Computed, DateTime, ForeignKey, Index, func
from sqlalchemy.dialects.postgresql import TSVECTOR
from sqlalchemy.orm import Mapped, mapped_column

from blog_marketplace.db_base import Base


class CategoryModel(Base):
    __tablename__ = "categories"

    id: Mapped[UUID] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(nullable=False)

    __table_args__ = (Index("ix_categories_lower_name", func.lower(name), unique=True),)


class ArticleModel(Base):
    __tablename__ = "articles"

    id: Mapped[UUID] = mapped_column(primary_key=True)
    title: Mapped[str] = mapped_column(nullable=False)
    description: Mapped[str | None] = mapped_column(nullable=True)
    text: Mapped[str] = mapped_column(nullable=False)
    category_id: Mapped[UUID] = mapped_column(
        ForeignKey("categories.id"), nullable=False
    )
    author_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"), nullable=False)
    image_key: Mapped[str] = mapped_column(nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )
    search_vector: Mapped[str] = mapped_column(
        TSVECTOR,
        Computed(
            "setweight(to_tsvector('russian', coalesce(title, '')), 'A')"
            "||"
            "setweight(to_tsvector('russian', coalesce(description, '')), 'B')"
            "||"
            "setweight(to_tsvector('russian', coalesce(text, '')), 'C')",
            persisted=True,
        ),
        deferred=True,
    )

    __table_args__ = (
        Index(
            "ix_articles_created_at_id",
            "created_at",
            "id",
        ),
        Index(
            "ix_articles_category_created_at_id",
            "category_id",
            "created_at",
            "id",
        ),
        Index(
            "ix_articles_search_vector",
            "search_vector",
            postgresql_using="gin",
        ),
    )


class DeletedArticleModel(Base):
    __tablename__ = "deleted_articles"

    id: Mapped[UUID] = mapped_column(primary_key=True)
    title: Mapped[str] = mapped_column(nullable=False)
    description: Mapped[str | None] = mapped_column(nullable=True)
    text: Mapped[str] = mapped_column(nullable=False)
    category_id: Mapped[UUID] = mapped_column(nullable=False)
    author_id: Mapped[UUID] = mapped_column(nullable=False)
    image_key: Mapped[str] = mapped_column(nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
    )
    deleted_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )
