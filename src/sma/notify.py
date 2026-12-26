from typing import Protocol


class Notifier(Protocol):
    async def report(self, text: str, incident_id: str | None = None) -> None:
        """ 사용자에게 글을 보낸다!!! """
        ...