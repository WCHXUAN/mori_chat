from dataclasses import dataclass, field
from datetime import date

class DiaryError(Exception):
    def __init__(self, message, status=502):
        super().__init__(message)
        self.status = status

@dataclass
class DiaryContext:
    day: date
    memories: list[dict] = field(default_factory=list)
    background: list[dict] = field(default_factory=list)
    messages: list[dict] = field(default_factory=list)
    timezone_name: str = "Asia/Taipei"

@dataclass
class GeneratedDiary:
    title: str
    content: str
    memory_ids: list[str]
    generator: str = 'diary-v4'
    message_ids: list[str] = field(default_factory=list)

@dataclass(frozen=True)
class DiarySources:
    memory_ids: list[str] = field(default_factory=list)
    message_ids: list[str] = field(default_factory=list)
