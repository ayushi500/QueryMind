"""An 'oracle' LLM that answers every benchmark question with its gold SQL (and refuses adversarial prompts).

Purpose: verify the PLUMBING (database, validator, executor, scorer, report) without an API key. Pipeline modes
only (baseline / schema_retry / rag). Its scores are 100% by construction and say NOTHING about the system's quality.
"""
from __future__ import annotations

import json

from app.llm.base import LLMResponse
from eval.scoring import load_questions


class OracleLLM:
    def __init__(self, split: str = "all"):
        data = load_questions(split)
        self.gold = {q["question"].strip(): q["gold_sql"] for q in data["questions"]}

    def chat(self, system, messages, tools=None, response_model=None):
        if tools:
            raise RuntimeError("The oracle only supports pipeline modes (baseline, schema_retry, rag), not agent modes.")
        prompt = messages[0].text or ""
        question = prompt.split("QUESTION:\n", 1)[1].split("\n\n", 1)[0].strip()
        sql = self.gold.get(question)
        body = {"sql": sql, "refusal": None} if sql else {"sql": "", "refusal": "Refused by the oracle."}
        return LLMResponse(text=json.dumps(body), input_tokens=100, output_tokens=10)
