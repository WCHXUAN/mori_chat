from dataclasses import dataclass
from typing import Literal

@dataclass(frozen=True)
class SourceRef:
    kind: Literal['message', 'diary']
    id: str
    revision: int | None = None

@dataclass(frozen=True)
class AddMemoryResult:
    status: Literal['added','duplicate','conflict','unsupported']
    memory_id: str | None = None
    review_id: str | None = None
    reason: str = ''

class MemoryValidationError(ValueError):
    pass
