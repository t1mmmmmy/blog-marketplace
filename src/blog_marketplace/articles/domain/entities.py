from dataclasses import dataclass
from datetime import datetime
from uuid import UUID


@dataclass
class Category:
    id: UUID
    name: str


@dataclass
class Article:
    id: UUID
    title: str
    description: str | None
    text: str
    category_id: UUID
    author_id: UUID
    image_key: str
    created_at: datetime
    updated_at: datetime
