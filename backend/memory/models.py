from dataclasses import dataclass, field
from typing import Literal

@dataclass(frozen=True)
class SourceRef:
    kind: Literal['message', 'diary']
    id: str
    revision: int | None = None

@dataclass(frozen=True)
class AddMemoryResult:
    status: Literal['added','duplicate','conflict','unsupported','corrected','updated']
    memory_id: str | None = None
    review_id: str | None = None
    reason: str = ''

class MemoryValidationError(ValueError):
    pass


@dataclass(frozen=True)
class PreparedMemoryAdd:
    candidate: dict
    refs: tuple[SourceRef, ...]
    sources: list[dict]
    current: list[dict]
    search: dict | None
    evidence: list[dict]
    duplicates: list[str]
    conflicts: list[str]
    question: str = ''
    rejection: str | None = None

    replacements: dict = field(default_factory=dict)
