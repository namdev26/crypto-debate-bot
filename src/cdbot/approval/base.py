from typing import Protocol

from cdbot.models import OrderIntent


class Approver(Protocol):
    async def request(self, intent: OrderIntent) -> str:
        """Return "approved" | "rejected" | "expired"."""
        ...


class AutoApprover:
    async def request(self, intent: OrderIntent) -> str:
        return "approved"
