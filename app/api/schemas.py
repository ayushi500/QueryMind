from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, Field

Mode = Literal["baseline", "schema_retry", "rag", "agent", "agent_rag"]


class AskRequest(BaseModel):
    question: str = Field(min_length=3, max_length=500, examples=["Which 5 products generated the most revenue?"])
    mode: Mode = "rag"
    explain: bool = True
    conversation_id: UUID | None = Field(default=None, description="Send the id from the previous response to ask a follow-up question.")


class AskResponse(BaseModel):
    question: str
    mode: str
    status: str = Field(description="ok | refused | failed | error")
    sql: str | None = None
    columns: list[str] = []
    rows: list[list[Any]] = []
    row_count: int = 0
    truncated: bool = False
    answer: str = ""
    attempts: int = 0
    sql_errors: int = 0
    retrieved_tables: list[str] = []
    trace: list[dict] = []
    input_tokens: int = 0
    output_tokens: int = 0
    latency_ms: float = 0.0
    error: str | None = None
    conversation_id: str | None = None
    turn: int | None = None
    standalone_question: str | None = Field(default=None, description="How a follow-up was interpreted; null when the question was already standalone.")
