from blog_marketplace.articles.infrastructure.models import CategoryModel
from blog_marketplace.auth.infrastructure.models import UserModel
from blog_marketplace.db_base import Base
from blog_marketplace.outbox.models import OutboxEvent

__all__ = [
    "Base",
    "CategoryModel",
    "OutboxEvent",
    "UserModel",
]


def main() -> None:
    print("Hello from blog-marketplace!")
