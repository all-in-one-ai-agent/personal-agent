"""MailSource: 메일 읽기 (3번 문서 4장, #8).

poll(since) → 새 메일 ID 목록 (본문 없음), get(id) → 메일 한 통. 본문은 메모리에만 두고 DB에 넣지 않는다 (N-07).
- ReplayMailSource: test_data/mail의 메일 파일을 받은 시각 순서대로 흘려보낸다 (재현 · 채점용)
- GmailSource: #11
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import yaml


@dataclass(frozen=True)
class Email:
    message_id: str
    received_at: datetime
    sender: str
    subject: str
    body: str

    @property
    def sender_domain(self) -> str:
        return self.sender.rsplit("@", 1)[-1].lower() if "@" in self.sender else ""


class MailSource(ABC):
    @abstractmethod
    def poll(self, since: datetime | None, until: datetime | None = None) -> list[str]:
        """since 이후 (until까지) 받은 메일 ID. 받은 시각 순서."""

    @abstractmethod
    def get(self, message_id: str) -> Email | None:
        """메일 한 통 (본문 포함)."""


class ReplayMailSource(MailSource):
    """메일 파일 한 개 = 메일 한 통. until을 주면 그 시각까지 받은 것만 (배속 재생은 부르는 쪽이 시계를 돌린다)."""

    def __init__(self, folder: str | Path):
        self.mails: dict[str, Email] = {}
        for f in sorted(Path(folder).glob("*.yaml")):
            d = yaml.safe_load(f.read_text(encoding="utf-8"))
            self.mails[str(d["message_id"])] = Email(
                message_id=str(d["message_id"]), received_at=datetime.fromisoformat(str(d["received_at"])),
                sender=str(d.get("from", "")), subject=str(d.get("subject", "")), body=str(d.get("body", "")),
            )

    def poll(self, since: datetime | None, until: datetime | None = None) -> list[str]:
        out = [m for m in self.mails.values()
               if (since is None or m.received_at > since) and (until is None or m.received_at <= until)]
        return [m.message_id for m in sorted(out, key=lambda m: (m.received_at, m.message_id))]

    def get(self, message_id: str) -> Email | None:
        return self.mails.get(message_id)
