from typing import Protocol


class Notifier(Protocol):
    async def report(self, text: str, incident_id: str | None = None) -> None:
        """ 사용자에게 글을 보낸다!!! """
        ...

    async def request_approval(self, text: str, incident_id: str) -> str:
        """ 승인 요청을 보내고 그 메시지의 번호를 돌려준다 """
        ...

    async def close_approval(self, message_id: str) -> None:
        """ 기한이 지난 승인 요청에서 버튼을 없앤다 """
        ...