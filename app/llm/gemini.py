"""Gemini implementation of LLMClient (google-genai SDK) with retry + exponential backoff."""
from __future__ import annotations

import random
import time
from typing import Any

from pydantic import BaseModel

from app.llm.base import LLMResponse, Message, ToolCall, ToolSpec

RETRYABLE_CODES = {429, 500, 502, 503, 504}


class GeminiClient:
    def __init__(self, api_key: str, model: str, max_retries: int = 4, temperature: float = 0.0):
        from google import genai

        self.client = genai.Client(api_key=api_key)
        self.model = model
        self.max_retries = max_retries
        self.temperature = temperature

    # ---- translation helpers ----
    @staticmethod
    def _tools(tools: list[ToolSpec] | None):
        from google.genai import types

        if not tools:
            return None
        decls = [
            types.FunctionDeclaration(
                name=t.name,
                description=t.description,
                parameters=types.Schema.model_validate(t.parameters),
            )
            for t in tools
        ]
        return [types.Tool(function_declarations=decls)]

    @staticmethod
    def _contents(messages: list[Message]) -> list[Any]:
        from google.genai import types

        contents: list[Any] = []
        pending_tool_parts: list[Any] = []

        def flush():
            if pending_tool_parts:
                # all responses to one model turn must be returned together in ONE content
                contents.append(types.Content(role="user", parts=list(pending_tool_parts)))
                pending_tool_parts.clear()

        for m in messages:
            if m.role == "tool":
                pending_tool_parts.append(
                    types.Part.from_function_response(name=m.tool_name or "tool", response=m.tool_result or {})
                )
                continue
            flush()
            if m.role == "assistant":
                if m.raw is not None:
                    contents.append(m.raw)  # replay exactly what the model produced
                else:
                    parts = []
                    if m.text:
                        parts.append(types.Part.from_text(text=m.text))
                    for tc in m.tool_calls:
                        parts.append(types.Part(function_call=types.FunctionCall(name=tc.name, args=tc.args)))
                    contents.append(types.Content(role="model", parts=parts))
            else:
                contents.append(types.Content(role="user", parts=[types.Part.from_text(text=m.text or "")]))
        flush()
        return contents

    # ---- main entry ----
    def chat(
        self,
        system: str,
        messages: list[Message],
        tools: list[ToolSpec] | None = None,
        response_model: type[BaseModel] | None = None,
    ) -> LLMResponse:
        from google.genai import types

        cfg: dict[str, Any] = {"system_instruction": system, "temperature": self.temperature}
        gtools = self._tools(tools)
        if gtools:
            cfg["tools"] = gtools
            cfg["automatic_function_calling"] = types.AutomaticFunctionCallingConfig(disable=True)
        if response_model is not None:
            cfg["response_mime_type"] = "application/json"
            cfg["response_schema"] = response_model
        config = types.GenerateContentConfig(**cfg)
        contents = self._contents(messages)

        resp = self._generate_with_retry(contents, config)

        text_parts: list[str] = []
        calls: list[ToolCall] = []
        raw_content = None
        if resp.candidates:
            raw_content = resp.candidates[0].content
            for part in (raw_content.parts if raw_content and raw_content.parts else []):
                if getattr(part, "function_call", None):
                    calls.append(ToolCall(part.function_call.name, dict(part.function_call.args or {})))
                elif getattr(part, "text", None) and not getattr(part, "thought", False):
                    text_parts.append(part.text)
        um = resp.usage_metadata
        in_tok = (um.prompt_token_count or 0) if um else 0
        out_tok = ((um.candidates_token_count or 0) + (getattr(um, "thoughts_token_count", 0) or 0)) if um else 0
        return LLMResponse(
            text="".join(text_parts) if text_parts else None,
            tool_calls=calls, input_tokens=in_tok, output_tokens=out_tok, raw=raw_content,
        )

    def _generate_with_retry(self, contents, config):
        from google.genai import errors

        for attempt in range(self.max_retries + 1):
            try:
                return self.client.models.generate_content(model=self.model, contents=contents, config=config)
            except errors.APIError as e:
                if getattr(e, "code", None) in RETRYABLE_CODES and attempt < self.max_retries:
                    time.sleep(min(30.0, 2 ** attempt + random.random()))  # exponential backoff + jitter
                    continue
                raise
