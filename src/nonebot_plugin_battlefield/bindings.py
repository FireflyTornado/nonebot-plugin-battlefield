import re

from .database import BindingDatabase, BindResult, UserKey

EAID_PATTERN = re.compile(r"[A-Za-z0-9_-]{4,16}")


class InvalidEAID(ValueError):
    pass


def validate_eaid(eaid: str) -> str:
    if EAID_PATTERN.fullmatch(eaid) is None or not any(char.isalnum() for char in eaid):
        raise InvalidEAID
    return eaid


class BindingService:
    def __init__(self, database: BindingDatabase) -> None:
        self.database = database

    async def bind(self, user: UserKey, eaid: str) -> BindResult:
        return await self.database.bind(user, validate_eaid(eaid))

    async def get(self, user: UserKey) -> str | None:
        return await self.database.get(user)

    async def unbind(self, user: UserKey) -> bool:
        return await self.database.unbind(user)
