"""The optional SQL-writing assistant.

Talks to any OpenAI-compatible ``/chat/completions`` endpoint, so it works with
Ollama, vLLM, llama.cpp, LiteLLM or a hosted API without code changes.

Two properties matter and are load-bearing:

- **Only the schema is sent.** Table names, column names, types, row counts.
  Never a row value. On a work share that difference is the whole reason this
  is allowed to exist.
- **Nothing it writes executes on its own.** The SQL lands in a draft box; a
  human presses "Put in editor", and it still has to clear ``check_query``.
"""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.request

from dp_hub.sqlguard import QueryRejected

__all__ = ["SYSTEM_PROMPT", "Assistant"]

SYSTEM_PROMPT = """You write DuckDB SQL for a read-only analytics console.

Rules:
- Return a single SELECT (or WITH ... SELECT) statement. Never write DDL, DML,
  COPY, ATTACH, INSTALL or PRAGMA - they are blocked and the query will fail.
- Use the fully qualified names shown in the schema below, exactly as written.
- Quote identifiers with double quotes when they contain spaces or capitals.
- Prefer explicit column lists over SELECT * unless the user asks to see a sample.
- Add a sensible LIMIT (200 or fewer) unless the user asks for an aggregate.
- If the schema cannot answer the question, say so in the note and return the
  closest useful query instead of inventing columns.

Reply with JSON only, no markdown fences:
{"sql": "<the query>", "note": "<one short sentence on what it does or what you assumed>"}
"""


class Assistant:
    def __init__(
        self, base: str | None, model: str, api_key: str | None, timeout: float = 90.0
    ) -> None:
        self.base = base.rstrip("/") if base else None
        self.model = model
        self.api_key = api_key
        self.timeout = timeout

    @property
    def configured(self) -> bool:
        return bool(self.base and self.model)

    def ask(self, question: str, schema_text: str, current_sql: str = "") -> dict[str, str]:
        if not self.configured:
            raise QueryRejected(
                "The assistant is not connected. Set DP_LLM_BASE and DP_LLM_MODEL - "
                "for example a local Ollama at http://127.0.0.1:11434/v1."
            )
        if not question.strip():
            raise QueryRejected("Ask a question first.")

        user = f"Schema:\n{schema_text}\n\n"
        if current_sql.strip():
            user += f"The analyst is currently editing this query:\n{current_sql}\n\n"
        user += f"Question: {question}"

        payload = json.dumps(
            {
                "model": self.model,
                "temperature": 0,
                "max_tokens": 1200,
                "messages": [
                    {"role": "system", "content": SYSTEM_PROMPT},
                    {"role": "user", "content": user},
                ],
            }
        ).encode()
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        req = urllib.request.Request(
            f"{self.base}/chat/completions", data=payload, headers=headers, method="POST"
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                body = json.loads(resp.read().decode())
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode(errors="replace")[:300]
            raise QueryRejected(f"The model endpoint returned {exc.code}: {detail}") from None
        except Exception as exc:
            raise QueryRejected(f"Could not reach the model at {self.base}: {exc}") from None

        text = (body.get("choices") or [{}])[0].get("message", {}).get("content", "")
        return self.parse(text)

    @staticmethod
    def parse(text: str) -> dict[str, str]:
        """Pull SQL out of the reply, tolerating fences and stray prose."""
        cleaned = re.sub(r"^\s*```(?:json|sql)?|```\s*$", "", text.strip(), flags=re.M).strip()
        try:
            data = json.loads(cleaned)
            if isinstance(data, dict) and data.get("sql"):
                return {
                    "sql": str(data["sql"]).strip(),
                    "note": str(data.get("note", "")).strip(),
                }
        except json.JSONDecodeError:
            pass
        match = re.search(r"(?is)\b(with|select)\b.*", cleaned)
        if match:
            return {"sql": match.group(0).strip().rstrip("`"), "note": ""}
        raise QueryRejected("The model did not return a query. Try rephrasing the question.")
