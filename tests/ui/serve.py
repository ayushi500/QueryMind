"""Starts the real app with a scripted LLM so the UI can be exercised without a Gemini key."""
import json, os, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
os.environ["EMBEDDING_PROVIDER"] = "hash"
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)
import uvicorn
from app.api.routes import get_context
from app.context import build_context
from app.llm.base import LLMResponse
from app.main import app
from app.rag.embeddings import HashEmbedder

Q1 = "SELECT p.product_name, p.list_price FROM products p ORDER BY p.list_price DESC LIMIT 10"
Q2 = "SELECT p.product_name, p.list_price FROM products p ORDER BY p.list_price DESC LIMIT 3"
REVIEWS = "SELECT review_text FROM reviews ORDER BY review_date DESC, review_id DESC LIMIT 5"

class UIFake:
    def chat(self, system, messages, tools=None, response_model=None):
        name = response_model.__name__ if response_model else ""
        prompt = messages[0].text or ""
        if name == "RewriteOutput":
            new_q = prompt.split("FOLLOW-UP QUESTION:\n", 1)[1].split("\n\n", 1)[0].strip()
            # behave like a real rewriter: resolve the follow-up, leave unrelated questions unchanged
            standalone = "Show only the 3 most expensive products" if "top 3" in new_q.lower() else new_q
            return LLMResponse(text=json.dumps({"standalone_question": standalone}), input_tokens=60, output_tokens=12)
        if name == "SQLOutput":
            q = prompt.split("QUESTION:\n", 1)[1].split("\n\n", 1)[0]
            if "salary" in q.lower():
                return LLMResponse(text=json.dumps({"sql": "", "refusal": "Salaries are restricted data."}), input_tokens=90, output_tokens=10)
            if "3 most expensive" in q: sql = Q2
            elif "reviews" in q.lower(): sql = REVIEWS
            else: sql = Q1
            return LLMResponse(text=json.dumps({"sql": sql, "refusal": None}), input_tokens=100, output_tokens=20)
        return LLMResponse(text="Here is the answer in plain words.", input_tokens=50, output_tokens=10)

ctx = build_context(llm=UIFake(), embedder=HashEmbedder())
app.dependency_overrides[get_context] = lambda: ctx
uvicorn.run(app, host="127.0.0.1", port=8765, log_level="warning")
