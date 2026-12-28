from typing import Any, Generic, List, Optional, TypeVar
from pydantic import BaseModel

T = TypeVar("T")


class SuccessResponse(BaseModel):
    """Standard success response envelope."""
    message: str
    data: Optional[Any] = None


class PaginatedResponse(BaseModel, Generic[T]):
    """Paginated list response. `total` is the total number of *pages*."""
    data: List[T]
    total: int       # total pages
    page: int
    page_size: int
    total_records: int


class ErrorResponse(BaseModel):
    """Standard error response envelope."""
    detail: str
