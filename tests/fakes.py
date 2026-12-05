"""Scripted LLM for tests: returns canned responses in order and records every call."""
from __future__ import annotations

import json

from app.llm.base import LLMResponse, ToolCall


def sql_json(sql: str = "", refusal: str | None = None) -> LLMResponse:
    return LLMResponse(text=json.dumps({"sql": sql, "refusal": refusal}), input_tokens=100, output_tokens=20)


def text(t: str) -> LLMResponse:
    return LLMResponse(text=t, input_tokens=50, output_tokens=10)


def call(name: str, **args) -> LLMResponse:
    return LLMResponse(text=None, tool_calls=[ToolCall(name, args)], input_tokens=80, output_tokens=15)


class ScriptedLLM:
    def __init__(self, responses: list[LLMResponse], repeat_last: bool = False):
        self.responses = list(responses)
        self.repeat_last = repeat_last
        self.calls: list[dict] = []

    def chat(self, system, messages, tools=None, response_model=None):
        self.calls.append({"system": system, "messages": list(messages), "tools": tools, "response_model": response_model})
        if len(self.responses) > 1 or not self.repeat_last:
            return self.responses.pop(0)
        return self.responses[0]


def rewrite_json(question: str) -> LLMResponse:
    return LLMResponse(text=json.dumps({"standalone_question": question}), input_tokens=60, output_tokens=12)
