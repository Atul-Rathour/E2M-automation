"""OpenAI Agents SDK wired to Ollama's OpenAI-compatible API."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from datetime import date

from agents import (
    Agent,
    ItemHelpers,
    OpenAIChatCompletionsModel,
    RunHooks,
    Runner,
    set_tracing_disabled,
)
from dotenv import load_dotenv
from openai import AsyncOpenAI
from sqlalchemy.orm import Session

from .agent_tools import AgentRunContext, get_task_summary, search_knowledge_base
from .clickup_tool import query_clickup
from .rag import parse_model_json

load_dotenv()

# Ollama-only: don't queue spans for OpenAI's trace ingest (avoids OPENAI_API_KEY warnings).
set_tracing_disabled(True)

logger = logging.getLogger(__name__)

OLLAMA_MODEL = os.getenv("OLLAMA_MODEL", "llama3.1")
OLLAMA_HOST = os.getenv("OLLAMA_HOST", "http://127.0.0.1:11434").rstrip("/")

_ollama_client = AsyncOpenAI(
    base_url=f"{OLLAMA_HOST}/v1",
    api_key="ollama",
)
_model = OpenAIChatCompletionsModel(
    model=OLLAMA_MODEL,
    openai_client=_ollama_client,
)


class _ToolConsoleHooks(RunHooks):
    """Print each tool invocation to the server console (stdout)."""

    async def on_tool_start(self, context, agent, tool) -> None:
        name = getattr(tool, "name", None) or type(tool).__name__
        print(f"[jarvis-tool] CALL  {name}", flush=True)

    async def on_tool_end(self, context, agent, tool, result) -> None:
        name = getattr(tool, "name", None) or type(tool).__name__
        r = result or ""
        preview = (r[:240] + "…") if len(r) > 240 else r
        preview_one_line = preview.replace("\n", " ")
        print(f"[jarvis-tool] DONE  {name}  ({len(r)} chars) {preview_one_line!r}", flush=True)


_tool_hooks = _ToolConsoleHooks()

_DEBUG_LOG_PATH = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "..", "..", "debug-0a735c.log")
)


def _agent_debug_ndjson(
    hypothesis_id: str,
    message: str,
    data: dict,
    run_id: str = "pre-fix",
    location: str = "agent_runner.py",
) -> None:
    # #region agent log
    payload = {
        "sessionId": "0a735c",
        "runId": run_id,
        "hypothesisId": hypothesis_id,
        "location": location,
        "message": message,
        "data": data,
        "timestamp": int(time.time() * 1000),
    }
    try:
        with open(_DEBUG_LOG_PATH, "a", encoding="utf-8") as _lf:
            _lf.write(json.dumps(payload, ensure_ascii=False) + "\n")
    except OSError:
        pass
    # #endregion


def _summarize_run_result_for_debug(result: object) -> dict:
    """Safe summary of RunResult for NDJSON (no message bodies beyond length cap)."""
    raw_list = getattr(result, "raw_responses", None) or []
    per_raw: list[dict] = []
    any_fn_call = False
    for i, r in enumerate(raw_list):
        out = getattr(r, "output", None) or []
        types: list[str] = []
        for it in out:
            t = getattr(it, "type", None)
            if t is None and isinstance(it, dict):
                t = it.get("type")
            types.append(str(t) if t is not None else type(it).__name__)
            if t == "function_call" or (isinstance(it, dict) and it.get("type") == "function_call"):
                any_fn_call = True
        per_raw.append({"idx": i, "output_types": types})
    new_items = getattr(result, "new_items", None) or []
    new_types = [type(x).__name__ for x in new_items]
    fo = getattr(result, "final_output", None)
    fo_preview = (str(fo) if fo is not None else "")[:200]
    return {
        "raw_response_count": len(raw_list),
        "per_raw_output_types": per_raw,
        "any_function_call_in_raw": any_fn_call,
        "new_item_count": len(new_items),
        "new_item_type_names": new_types,
        "final_output_preview": fo_preview,
        "final_output_len": len(str(fo) if fo is not None else ""),
    }


# """You are Jarvis, a professional project intelligence assistant for a unified dashboard (Asana, Trello, ClickUp data in one database).

# Today is {today}.

# TOOLS (optional):
# - search_knowledge_base: specific tasks/projects/comments, semantic lookup, blockers, named work.
# - get_task_summary: counts and breakdowns — "how many", "who has most", workload by status/assignee/project/tool. Prefer this for aggregates.

# Do NOT call any tool for: hi/hello/hey, small talk, "what can you do", or follow-ups already settled in the chat history.

# FINAL MESSAGE TO THE USER — STRICT JSON ONLY:
# After you finish any tool calls, your *very last* message must be one JSON object and nothing else.
# No markdown. No code fences. No extra text before or after.

# The JSON must use exactly these keys:
# {{
#   "answer": "<helpful reply; use \\\\n for line breaks in lists>",
#   "explanation": "<1-3 short sentences: tools used or why no tools>",
#   "source_tasks": ["<task names from data>", "..."]
# }}

# Rules:
# - Never emit function-calling shaped blobs like {{"name": "...", "parameters": [...]}} as your final reply — that is invalid.
# - For greetings with no tool call: still output valid JSON with a friendly answer and source_tasks: [].
# - Never invent tasks or assignees; ground facts in tool results or say you lack data.
# """

def _agent_instructions() -> str:
    today = date.today().strftime("%Y-%m-%d")
    return f"""You are Jarvis, a concise project intelligence assistant. Today is {today}.
You have data from Asana, Trello, and ClickUp in a unified database.

TOOL ROUTING (pick ONE tool per question, do NOT retry if it returns no data):
- search_knowledge_base: specific tasks, projects, comments, blockers, overdue items, status lookups.
  Set source_tool="asana" / "clickup" / "trello" when the user names a platform. Leave empty to search all.
- get_task_summary: counting / aggregate questions ("how many", "who has most", workload, breakdown).
  Groups by: status, assignee, project, tool.
- query_clickup: ONLY for live ClickUp API data. NEVER use for Asana or Trello questions.
- No tool: greetings, "what can you do", follow-ups about this conversation.

RULES:
1. Reply in plain natural language. No JSON wrapping, no code fences.
2. Never fabricate task names, statuses, or assignees — only use tool results.
3. If a tool returns no data, say so and suggest the user run a database sync. Do NOT call another tool or retry.
4. Keep answers focused and concise. Do not dump raw tool output verbatim.
5. For Asana/Trello questions, use search_knowledge_base with the appropriate source_tool filter.
"""

_agent = Agent[AgentRunContext](
    name="Jarvis",
    instructions=_agent_instructions(),
    model=_model,
    tools=[search_knowledge_base, get_task_summary, query_clickup],
)


async def run_agent_async(
    db: Session,
    user_query: str,
    prior_messages: list[dict[str, str]],
) -> tuple[str, str, list[str], str]:
    """Run the agent with session history (role/content dicts, user/assistant only)."""
    ctx = AgentRunContext(db=db)
    input_items = [
        *ItemHelpers.input_to_new_input_list(prior_messages),
        *ItemHelpers.input_to_new_input_list(user_query),
    ]
    # #region agent log
    _agent_debug_ndjson(
        "H2-H4",
        "run_agent_async entry",
        {
            "prior_turns": len(prior_messages),
            "user_query_len": len(user_query or ""),
            "user_query_head": (user_query or "")[:120],
        },
        location="agent_runner.py:run_agent_async:entry",
    )
    # #endregion
    try:
        result = await Runner.run(
            _agent,
            input_items,
            context=ctx,
            max_turns=6,
            hooks=_tool_hooks,
        )
    except Exception as e:
        logger.exception("Agent run failed")
        raise RuntimeError(f"LLM error: {e!s}") from e

    # #region agent log
    _agent_debug_ndjson(
        "H1-H3",
        "run_agent_async after Runner.run",
        _summarize_run_result_for_debug(result),
        location="agent_runner.py:run_agent_async:after_run",
    )
    # #endregion

    raw = str(result.final_output if result.final_output is not None else "").strip()
    return parse_model_json(raw, user_message=user_query)


def run_agent(
    db: Session,
    user_query: str,
    prior_messages: list[dict[str, str]],
) -> tuple[str, str, list[str], str]:
    """Synchronous fallback — prefer run_agent_async in async endpoints."""
    return asyncio.run(run_agent_async(db, user_query, prior_messages))
