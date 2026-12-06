from dataclasses import dataclass, field
from uuid import UUID


@dataclass
class User:
    id: UUID
    name: str
    email: str
    phone: str
    password_hash: str = field(repr=False)
