"""
ClickUp Integration Tool for Jarvis Agent
==========================================
Drop this file into your tools/ directory and register
query_clickup in your agent's tool list.
"""

import os
import requests
from datetime import datetime
from typing import Literal

from agents import function_tool
from dotenv import load_dotenv

load_dotenv()


def clickup_api_configured() -> bool:
    return bool((os.getenv("CLICKUP_API_KEY") or "").strip())


def _assignee_from_clickup_raw(raw: dict) -> str:
    assignees = raw.get("assignees") or []
    return (
        ", ".join(
            str(a.get("username") or a.get("email") or "").strip() for a in assignees
        ).strip()
        or "Unassigned"
    )


def _priority_string_from_normalized(pr_raw) -> str:
    if isinstance(pr_raw, str):
        pl = pr_raw.lower()
        if pl in ("urgent", "high"):
            return "high"
        if pl == "low":
            return "low"
    return "medium"


# ─────────────────────────────────────────────
# Internal ClickUp HTTP Client (not exposed to agent)
# ─────────────────────────────────────────────

class _ClickUpClient:
    BASE_URL = "https://api.clickup.com/api/v2"

    def __init__(self):
        self.api_key = os.getenv("CLICKUP_API_KEY")
        if not self.api_key:
            raise ValueError("CLICKUP_API_KEY is not set in your .env file.")
        self.headers = {"Authorization": self.api_key}

    def _get(self, endpoint: str, params: dict = None) -> dict:
        try:
            resp = requests.get(
                f"{self.BASE_URL}/{endpoint}",
                headers=self.headers,
                params=params,
                timeout=10,
            )
            resp.raise_for_status()
            return resp.json()
        except requests.exceptions.Timeout:
            return {"error": f"Request timed out for endpoint: {endpoint}"}
        except requests.exceptions.HTTPError as e:
            return {"error": f"HTTP {e.response.status_code} on {endpoint}: {e.response.text}"}
        except Exception as e:
            return {"error": f"Unexpected error on {endpoint}: {str(e)}"}

    # ── Raw fetchers ──────────────────────────

    def get_teams(self) -> list[dict]:
        data = self._get("team")
        return data.get("teams", [])

    def get_spaces(self, team_id: str) -> list[dict]:
        data = self._get(f"team/{team_id}/space", params={"archived": "false"})
        return data.get("spaces", [])

    def get_lists(self, space_id: str) -> list[dict]:
        data = self._get(f"space/{space_id}/list", params={"archived": "false"})
        return data.get("lists", [])

    def get_list(self, list_id: str) -> dict:
        """Fetch a single list by ID (for CLICKUP_LIST_IDS labels)."""
        return self._get(f"list/{list_id}")

    def get_tasks(self, list_id: str, include_closed: bool = True) -> list[dict]:
        data = self._get(
            f"list/{list_id}/task",
            params={"include_closed": str(include_closed).lower(), "subtasks": "true"},
        )
        return data.get("tasks", [])

    def get_task_by_id(self, task_id: str) -> dict:
        return self._get(f"task/{task_id}")

    def get_comments(self, task_id: str) -> list[dict]:
        data = self._get(f"task/{task_id}/comment")
        return data.get("comments", [])

    # ── Normalizers ───────────────────────────

    STATUS_MAP = {
        "to do": "todo",
        "open": "todo",
        "in progress": "in_progress",
        "review": "in_progress",
        "complete": "done",
        "closed": "done",
        "blocked": "blocked",
    }

    def _epoch_to_date(self, epoch_ms) -> str | None:
        if not epoch_ms:
            return None
        try:
            return datetime.fromtimestamp(int(epoch_ms) / 1000).strftime("%Y-%m-%d")
        except Exception:
            return None

    def _epoch_to_datetime(self, epoch_ms) -> str | None:
        if not epoch_ms:
            return None
        try:
            return datetime.fromtimestamp(int(epoch_ms) / 1000).strftime("%Y-%m-%d %H:%M")
        except Exception:
            return None

    def normalize_task(self, raw: dict) -> dict:
        raw_status = raw.get("status", {}).get("status", "todo").lower().strip()
        unified_status = self.STATUS_MAP.get(raw_status, "todo")

        due_date = self._epoch_to_date(raw.get("due_date"))
        is_overdue = False
        if due_date:
            is_overdue = datetime.strptime(due_date, "%Y-%m-%d") < datetime.now()

        return {
            "source_tool": "clickup",
            "external_id": raw["id"],
            "task_name": raw.get("name", "Untitled"),
            "description": raw.get("description", ""),
            "status": unified_status,
            "assignee": (
                raw["assignees"][0]["username"]
                if raw.get("assignees")
                else "Unassigned"
            ),
            "priority": (
                raw["priority"]["priority"]
                if raw.get("priority")
                else "normal"
            ),
            "due_date": due_date,
            "is_overdue": is_overdue,
            "project_name": raw.get("list", {}).get("name", "Unknown"),
            "project_id": raw.get("list", {}).get("id", ""),
            "url": raw.get("url", ""),
        }

    def normalize_comment(self, raw: dict, task_id: str) -> dict:
        return {
            "external_id": raw.get("id", ""),
            "task_external_id": task_id,
            "author": raw.get("user", {}).get("username", "Unknown"),
            "text": raw.get("comment_text", "").strip(),
            "parent_id": None,
            "created_at": self._epoch_to_datetime(raw.get("date")),
        }


def fetch_live_clickup_for_ingest(skip_comments: bool = False) -> dict | None:
    """Load workspace lists, tasks, and (optionally) task comments for unified DB ingest.

    Set ``skip_comments=True`` for the dashboard where only project/task counts
    are needed — this avoids N extra API calls (one per task).

    Returns ``None`` if ``CLICKUP_API_KEY`` is not set (caller should use mocks).
    Raises ``RuntimeError`` if the API returns an error payload where a JSON body
    is required (configuration or auth problems).
    """
    if not (os.getenv("CLICKUP_API_KEY") or "").strip():
        return None

    client = _ClickUpClient()
    team_data = client._get("team")
    if "error" in team_data:
        raise RuntimeError(str(team_data["error"]))
    teams = team_data.get("teams", [])
    if not teams:
        return {"projects": [], "tasks": [], "comments": []}

    team_id = str(teams[0]["id"])
    env_list_ids = os.getenv("CLICKUP_LIST_IDS", "")
    list_meta: list[tuple[str, str]] = []
    seen: set[str] = set()

    if env_list_ids.strip():
        for lid in [x.strip() for x in env_list_ids.split(",") if x.strip()]:
            if lid in seen:
                continue
            seen.add(lid)
            lst = client.get_list(lid)
            if "error" in lst:
                raise RuntimeError(f"ClickUp list {lid}: {lst['error']}")
            list_meta.append((lid, str(lst.get("name") or "List")))
    else:
        for space in client.get_spaces(team_id):
            for lst in client.get_lists(space["id"]):
                lid = str(lst["id"])
                if lid in seen:
                    continue
                seen.add(lid)
                list_meta.append((lid, str(lst.get("name") or "List")))

    projects: list[dict] = []
    tasks: list[dict] = []
    comments: list[dict] = []

    for list_id, list_name in list_meta:
        projects.append({"id": list_id, "name": list_name, "content": ""})
        raw_tasks = client.get_tasks(list_id)
        for raw in raw_tasks:
            n = client.normalize_task(raw)
            assignee = _assignee_from_clickup_raw(raw)
            prio = _priority_string_from_normalized(n["priority"])
            tid = str(n["external_id"])
            tasks.append(
                {
                    "id": tid,
                    "project_id": list_id,
                    "name": n["task_name"],
                    "status": n["status"],
                    "assignee": assignee,
                    "priority": prio,
                    "due_date": n["due_date"] or "",
                    "source_tool": "clickup",
                }
            )
            if not skip_comments:
                raw_comments = client.get_comments(tid)
                for rc in raw_comments:
                    nc = client.normalize_comment(rc, tid)
                    cid = str(nc["external_id"] or rc.get("id") or "")
                    if not cid:
                        continue
                    created = None
                    if rc.get("date"):
                        try:
                            created = datetime.utcfromtimestamp(int(rc["date"]) / 1000)
                        except (TypeError, ValueError, OSError):
                            created = None
                    comments.append(
                        {
                            "id": cid,
                            "task_id": tid,
                            "author": nc["author"],
                            "body": nc["text"] or "",
                            "parent_id": None,
                            "created_at": created,
                        }
                    )

    return {"projects": projects, "tasks": tasks, "comments": comments}


def fetch_live_task_rows_for_list(list_id: str) -> tuple[list[dict], str | None]:
    """Return ``(task_rows, err)`` for dashboard task list. ``err`` set if list/API fails."""
    if not clickup_api_configured():
        return [], "not_configured"
    client = _ClickUpClient()
    lst = client.get_list(list_id)
    if "error" in lst:
        return [], str(lst["error"])
    rows: list[dict] = []
    for raw in client.get_tasks(list_id):
        n = client.normalize_task(raw)
        tid = str(n["external_id"])
        rows.append(
            {
                "id": tid,
                "project_id": list_id,
                "name": n["task_name"],
                "status": n["status"],
                "assignee": _assignee_from_clickup_raw(raw),
                "priority": _priority_string_from_normalized(n["priority"]),
                "due_date": n["due_date"] or "",
                "source_tool": "clickup",
            }
        )
    return rows, None


def fetch_live_clickup_task_detail(task_id: str) -> dict | None:
    """Single task with comments, shaped for :class:`TaskSchema`. Returns ``None`` if not found."""
    if not clickup_api_configured():
        return None
    client = _ClickUpClient()
    raw = client.get_task_by_id(task_id)
    if "error" in raw or not raw.get("id"):
        return None
    n = client.normalize_task(raw)
    list_id = str(raw.get("list", {}).get("id", ""))
    comments_out: list[dict] = []
    for rc in client.get_comments(task_id):
        cid = str(rc.get("id") or "")
        if not cid:
            continue
        created = None
        if rc.get("date"):
            try:
                created = datetime.utcfromtimestamp(int(rc["date"]) / 1000)
            except (TypeError, ValueError, OSError):
                created = None
        comments_out.append(
            {
                "id": cid,
                "task_id": str(raw["id"]),
                "author": (rc.get("user") or {}).get("username", "Unknown"),
                "body": (rc.get("comment_text") or "").strip(),
                "parent_id": None,
                "created_at": created,
                "replies": [],
            }
        )
    return {
        "id": str(raw["id"]),
        "project_id": list_id,
        "name": n["task_name"],
        "status": n["status"],
        "assignee": _assignee_from_clickup_raw(raw),
        "priority": _priority_string_from_normalized(n["priority"]),
        "due_date": n["due_date"] or "",
        "source_tool": "clickup",
        "comments": comments_out,
    }


# ─────────────────────────────────────────────
# Internal helpers for formatting output
# ─────────────────────────────────────────────

def _fmt_task(t: dict) -> str:
    overdue_flag = " ⚠️ OVERDUE" if t.get("is_overdue") else ""
    return (
        f"• [{t['status'].upper()}] {t['task_name']}{overdue_flag}\n"
        f"  Assignee: {t['assignee']} | Priority: {t['priority']} | Due: {t['due_date'] or 'N/A'}\n"
        f"  Project: {t['project_name']} | Tool: ClickUp\n"
        f"  URL: {t.get('url', 'N/A')}"
    )

def _fmt_comment(c: dict) -> str:
    return f"  💬 {c['author']} ({c['created_at']}): {c['text']}"


# ─────────────────────────────────────────────
# THE AGENT TOOL — query_clickup
# ─────────────────────────────────────────────

@function_tool
def query_clickup(
    action: Literal[
        "get_all_tasks",
        "get_overdue_tasks",
        "get_tasks_by_status",
        "get_tasks_by_assignee",
        "get_task_with_comments",
        "get_project_summary",
        "get_workspace_structure",
    ],
    status: Literal["todo", "in_progress", "done", "blocked"] | None = None,
    assignee: str | None = None,
    task_id: str | None = None,
    project_name: str | None = None,
) -> str:
    """Query live ClickUp API for real-time task and project data. ONLY for ClickUp — never for Asana or Trello.

    Actions:
      get_all_tasks — all tasks across ClickUp lists
      get_overdue_tasks — past-due, not-done tasks
      get_tasks_by_status — requires status ("todo"|"in_progress"|"done"|"blocked")
      get_tasks_by_assignee — requires assignee (partial name match)
      get_task_with_comments — requires task_id (ClickUp ID)
      get_project_summary — requires project_name (partial match)
      get_workspace_structure — list all spaces and lists
    """

    try:
        client = _ClickUpClient()
    except ValueError as e:
        return f"❌ Configuration error: {str(e)}"

    # ── Helper: fetch all tasks across all lists ──
    def _fetch_all_tasks() -> list[dict]:
        teams = client.get_teams()
        if not teams:
            return []
        team_id = teams[0]["id"]

        # Use env list IDs if set, else discover all lists
        env_list_ids = os.getenv("CLICKUP_LIST_IDS", "")
        if env_list_ids.strip():
            list_ids = [l.strip() for l in env_list_ids.split(",") if l.strip()]
        else:
            list_ids = []
            for space in client.get_spaces(team_id):
                for lst in client.get_lists(space["id"]):
                    list_ids.append(lst["id"])

        all_tasks = []
        for list_id in list_ids:
            raw_tasks = client.get_tasks(list_id)
            for raw in raw_tasks:
                all_tasks.append(client.normalize_task(raw))
        return all_tasks

    # ─────────────────────────────────────────
    # ACTION: get_all_tasks
    # ─────────────────────────────────────────
    if action == "get_all_tasks":
        tasks = _fetch_all_tasks()
        if not tasks:
            return "No tasks found in ClickUp. Make sure CLICKUP_LIST_IDS is set and the workspace has tasks."

        lines = [f"📋 All ClickUp Tasks ({len(tasks)} total)\n"]
        for t in tasks:
            lines.append(_fmt_task(t))
        lines.append("\nSource: ClickUp Live API")
        return "\n".join(lines)

    # ─────────────────────────────────────────
    # ACTION: get_overdue_tasks
    # ─────────────────────────────────────────
    elif action == "get_overdue_tasks":
        tasks = _fetch_all_tasks()
        overdue = [t for t in tasks if t["is_overdue"] and t["status"] != "done"]

        if not overdue:
            return "✅ No overdue tasks found in ClickUp. Everything is on track!\n\nSource: ClickUp Live API"

        lines = [f"⚠️ Overdue Tasks in ClickUp ({len(overdue)} found)\n"]
        for t in overdue:
            lines.append(_fmt_task(t))
        lines.append("\nSource: ClickUp Live API")
        return "\n".join(lines)

    # ─────────────────────────────────────────
    # ACTION: get_tasks_by_status
    # ─────────────────────────────────────────
    elif action == "get_tasks_by_status":
        if not status:
            return "❌ 'status' parameter is required for get_tasks_by_status. Use one of: todo, in_progress, done, blocked"

        tasks = _fetch_all_tasks()
        filtered = [t for t in tasks if t["status"] == status]

        if not filtered:
            return f"No tasks found with status '{status}' in ClickUp.\n\nSource: ClickUp Live API"

        label = status.replace("_", " ").title()
        lines = [f"📌 {label} Tasks in ClickUp ({len(filtered)} found)\n"]
        for t in filtered:
            lines.append(_fmt_task(t))
        lines.append("\nSource: ClickUp Live API")
        return "\n".join(lines)

    # ─────────────────────────────────────────
    # ACTION: get_tasks_by_assignee
    # ─────────────────────────────────────────
    elif action == "get_tasks_by_assignee":
        if not assignee:
            return "❌ 'assignee' parameter is required for get_tasks_by_assignee."

        tasks = _fetch_all_tasks()
        filtered = [
            t for t in tasks
            if assignee.lower() in t["assignee"].lower()
        ]

        if not filtered:
            return f"No tasks found assigned to '{assignee}' in ClickUp.\n\nSource: ClickUp Live API"

        lines = [f"👤 Tasks assigned to '{assignee}' ({len(filtered)} found)\n"]
        status_counts = {}
        for t in filtered:
            status_counts[t["status"]] = status_counts.get(t["status"], 0) + 1
            lines.append(_fmt_task(t))

        summary = " | ".join([f"{s}: {c}" for s, c in status_counts.items()])
        lines.insert(1, f"Summary: {summary}\n")
        lines.append("\nSource: ClickUp Live API")
        return "\n".join(lines)

    # ─────────────────────────────────────────
    # ACTION: get_task_with_comments
    # ─────────────────────────────────────────
    elif action == "get_task_with_comments":
        if not task_id:
            return "❌ 'task_id' parameter is required for get_task_with_comments."

        raw_task = client.get_task_by_id(task_id)
        if "error" in raw_task:
            return f"❌ Could not fetch task {task_id}: {raw_task['error']}"

        task = client.normalize_task(raw_task)
        raw_comments = client.get_comments(task_id)
        comments = [client.normalize_comment(c, task_id) for c in raw_comments]

        lines = [
            f"📄 Task Details\n",
            _fmt_task(task),
            f"\n  Description: {task['description'] or 'No description provided.'}",
            f"\n💬 Comments ({len(comments)} total)\n",
        ]

        if not comments:
            lines.append("  No comments on this task yet.")
        else:
            for c in comments:
                lines.append(_fmt_comment(c))

        lines.append("\nSource: ClickUp Live API")
        return "\n".join(lines)

    # ─────────────────────────────────────────
    # ACTION: get_project_summary
    # ─────────────────────────────────────────
    elif action == "get_project_summary":
        if not project_name:
            return "❌ 'project_name' parameter is required for get_project_summary."

        tasks = _fetch_all_tasks()
        filtered = [
            t for t in tasks
            if project_name.lower() in t["project_name"].lower()
        ]

        if not filtered:
            return f"No project matching '{project_name}' found in ClickUp.\n\nSource: ClickUp Live API"

        actual_name = filtered[0]["project_name"]
        status_counts = {"todo": 0, "in_progress": 0, "done": 0, "blocked": 0}
        overdue_count = 0
        assignee_counts = {}

        for t in filtered:
            status_counts[t["status"]] = status_counts.get(t["status"], 0) + 1
            if t["is_overdue"] and t["status"] != "done":
                overdue_count += 1
            assignee_counts[t["assignee"]] = assignee_counts.get(t["assignee"], 0) + 1

        top_assignee = max(assignee_counts, key=assignee_counts.get) if assignee_counts else "N/A"

        lines = [
            f"📊 Project Summary: {actual_name}\n",
            f"  Total Tasks : {len(filtered)}",
            f"  ✅ Done      : {status_counts['done']}",
            f"  🔄 In Progress: {status_counts['in_progress']}",
            f"  📋 To Do     : {status_counts['todo']}",
            f"  🚫 Blocked   : {status_counts['blocked']}",
            f"  ⚠️ Overdue   : {overdue_count}",
            f"  👤 Top Assignee: {top_assignee} ({assignee_counts.get(top_assignee, 0)} tasks)",
            f"\n  Task Breakdown:",
        ]
        for t in filtered:
            lines.append(f"  {_fmt_task(t)}")

        lines.append("\nSource: ClickUp Live API")
        return "\n".join(lines)

    # ─────────────────────────────────────────
    # ACTION: get_workspace_structure
    # ─────────────────────────────────────────
    elif action == "get_workspace_structure":
        teams = client.get_teams()
        if not teams:
            return "❌ No workspaces found. Check your CLICKUP_API_KEY."

        lines = ["🏢 ClickUp Workspace Structure\n"]
        for team in teams:
            lines.append(f"Workspace: {team['name']} (ID: {team['id']})")
            spaces = client.get_spaces(team["id"])
            for space in spaces:
                lines.append(f"  📁 Space: {space['name']} (ID: {space['id']})")
                lists = client.get_lists(space["id"])
                for lst in lists:
                    lines.append(f"      📋 List/Project: {lst['name']} (ID: {lst['id']})")

        lines.append("\nSource: ClickUp Live API")
        return "\n".join(lines)

    else:
        return (
            f"❌ Unknown action '{action}'. Valid actions are: "
            "get_all_tasks, get_overdue_tasks, get_tasks_by_status, "
            "get_tasks_by_assignee, get_task_with_comments, "
            "get_project_summary, get_workspace_structure"
        )