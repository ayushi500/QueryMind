"""Provider-neutral LLM interface so the agent code never imports a vendor SDK.

Swap Gemini for another model by implementing `chat`. Tests use a scripted fake.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol

from pydantic import BaseModel


@dataclass
class ToolSpec:
    name: str
    description: str
    parameters: dict[str, Any]  # JSON schema (type: object)


@dataclass
class ToolCall:
    name: str
    args: dict[str, Any]


@dataclass
class Message:
    role: str  # "user" | "assistant" | "tool"
    text: str | None = None
    tool_calls: list[ToolCall] = field(default_factory=list)
    tool_name: str | None = None      # role == "tool"
    tool_result: dict | None = None   # role == "tool"
    raw: Any = None                   # provider-native content, replayed as-is (keeps e.g. thought signatures)


@dataclass
class LLMResponse:
    text: str | None
    tool_calls: list[ToolCall] = field(default_factory=list)
    input_tokens: int = 0
    output_tokens: int = 0
    raw: Any = None


class LLMClient(Protocol):
    def chat(
        self,
        system: str,
        messages: list[Message],
        tools: list[ToolSpec] | None = None,
        response_model: type[BaseModel] | None = None,
    ) -> LLMResponse: ...
