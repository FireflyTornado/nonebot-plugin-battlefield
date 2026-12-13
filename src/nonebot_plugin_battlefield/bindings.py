import re

from .database import BindingDatabase, BindingState, BindResult, UserKey, VerifiedBinding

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

    async def lookup(self, user: UserKey, platform: str) -> tuple[str, int | None] | None:
        return await self.database.lookup(user, platform)

    async def remember(
        self,
        user: UserKey,
        eaid: str,
        platform: str,
        persona_id: int,
        *,
        revision: bytes | None = None,
    ) -> None:
        await self.database.remember(user, eaid, platform, persona_id, revision=revision)

    async def lookup_verified(self, user: UserKey) -> BindingState | None:
        return await self.database.lookup_verified(user)

    async def remember_verified(
        self, user: UserKey, binding: BindingState, proof: VerifiedBinding
    ) -> None:
        await self.database.remember_verified(user, binding, proof)

    async def unbind(self, user: UserKey) -> bool:
        return await self.database.unbind(user)
