"""Function tools for the OpenAI Agents SDK (descriptions come from docstrings)."""

from __future__ import annotations

import json
import os
import time
from collections import defaultdict
from dataclasses import dataclass
from typing import Literal

from agents import RunContextWrapper, function_tool
from sqlalchemy.orm import Session

from backend.database import Task

from .rag import retrieve_context


@dataclass
class AgentRunContext:
    """Dependencies passed to Runner.run(..., context=...). Not visible to the LLM."""

    db: Session


@function_tool
def search_knowledge_base(
    query: str,
    source_tool: str = "",
    k: int = 5,
) -> str:
    """Search the unified project database (Asana, Trello, ClickUp) using semantic search.

    Use for specific tasks, projects, comments, blockers, or status questions.
    Set source_tool to filter results by platform: "asana", "clickup", or "trello".
    Leave source_tool empty to search across all platforms.
    """
    # #region agent log
    _lp = os.path.abspath(
        os.path.join(os.path.dirname(__file__), "..", "..", "debug-0a735c.log")
    )
    try:
        with open(_lp, "a", encoding="utf-8") as _lf:
            _lf.write(
                json.dumps(
                    {
                        "sessionId": "0a735c",
                        "runId": "pre-fix",
                        "hypothesisId": "H1",
                        "location": "agent_tools.py:search_knowledge_base",
                        "message": "tool invoked",
                        "data": {
                            "query_len": len(query or ""),
                            "query_head": (query or "")[:80],
                            "source_tool": source_tool,
                            "k": k,
                        },
                        "timestamp": int(time.time() * 1000),
                    },
                    ensure_ascii=False,
                )
                + "\n"
            )
    except OSError:
        pass
    # #endregion
    tool_filter = source_tool.strip().lower() if source_tool else None
    text = retrieve_context(query, k=min(k, 8), source_tool=tool_filter)
    if not (text or "").strip():
        tool_note = f" for {source_tool}" if source_tool else ""
        return f"No matching records found{tool_note}. The database may need a sync (/api/sync)."
    return text


@function_tool
def get_task_summary(
    ctx: RunContextWrapper[AgentRunContext],
    group_by: Literal["status", "assignee", "project", "tool"],
) -> str:
    """Get an accurate count and summary of ALL tasks from the database grouped by a field.

    Call this for aggregate/counting questions: "who has most tasks", "how many tasks are done", "workload distribution", "task breakdown".

    More accurate than search for any question involving counting or totals.

    group_by options: status (counts by todo/in_progress/done/blocked), assignee (counts per person), project (counts per project), tool (counts per source tool).
    """
    db = ctx.context.db
    tasks: list[Task] = db.query(Task).all()
    if not tasks:
        return "No tasks found. Please run Sync first."

    groups: defaultdict[str, list[Task]] = defaultdict(list)
    for t in tasks:
        if group_by == "status":
            key = (t.status or "").strip() or "unknown"
        elif group_by == "assignee":
            key = (t.assignee or "").strip() or "Unassigned"
        elif group_by == "project":
            key = (t.project.name if t.project else None) or t.project_id or "Unknown project"
        else:
            key = (t.source_tool or "").strip() or "unknown"

        groups[key].append(t)

    lines: list[str] = []
    for key in sorted(groups.keys(), key=lambda x: (-len(groups[x]), str(x).lower())):
        bucket = groups[key]
        count = len(bucket)
        names = [t.name for t in bucket[:5]]
        suffix = ""
        if count > 5:
            suffix = ", ..."
        names_part = ", ".join(names) + suffix
        lines.append(f"{key} — {count} tasks: {names_part}")

    return "\n".join(lines)
