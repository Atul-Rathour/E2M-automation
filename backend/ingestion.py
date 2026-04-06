"""Normalize mock tool payloads into the unified schema and persist to SQLite."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy.orm import Session

from backend.database import Comment, Project, Task
from backend.mock_data.asana import get_asana_payload, normalize_asana_status
from backend.mock_data.clickup import get_clickup_payload, normalize_clickup_status
from backend.mock_data.trello import get_trello_payload, trello_list_to_status
from backend.rag.clickup_tool import fetch_live_clickup_for_ingest


def _clear_unified_data(db: Session) -> None:
    db.query(Comment).delete(synchronize_session=False)
    db.query(Task).delete(synchronize_session=False)
    db.query(Project).delete(synchronize_session=False)
    db.commit()


def _clickup_due_date(ms: str) -> str:
    if not ms:
        return ""
    try:
        return datetime.utcfromtimestamp(int(ms) / 1000).strftime("%Y-%m-%d")
    except (TypeError, ValueError, OSError):
        return ""


def _priority_heuristic(name: str) -> str:
    n = (name or "").lower()
    if any(x in n for x in ("blocker", "critical", "legal", "security")):
        return "high"
    if "audit" in n or "newsletter" in n:
        return "medium"
    return "medium"


def ingest_from_mocks(db: Session) -> dict:
    """
    Replace all unified rows with freshly normalized mock data from three tools.
    Returns counts for logging/UI.
    """
    _clear_unified_data(db)
    projects: list[Project] = []
    tasks: list[Task] = []
    comments: list[Comment] = []
    clickup_source: str = "mock"

    # --- Asana ---
    asana = get_asana_payload()
    for proj in asana["data"]["projects"]:
        projects.append(
            Project(
                id=proj["gid"],
                tool="asana",
                name=proj["name"],
                description=proj.get("notes") or "",
            )
        )
        for t in proj.get("tasks", []):
            tasks.append(
                Task(
                    id=t["gid"],
                    project_id=proj["gid"],
                    name=t["name"],
                    status=normalize_asana_status(t),
                    assignee=(t.get("assignee") or {}).get("name") or "Unassigned",
                    priority=_priority_heuristic(t["name"]),
                    due_date=t.get("due_on") or "",
                    source_tool="asana",
                )
            )
            for c in t.get("comments", []):
                comments.append(
                    Comment(
                        id=c["gid"],
                        task_id=t["gid"],
                        author=c["author"],
                        body=c["text"],
                        parent_id=c.get("parent_gid"),
                    )
                )

    # --- Trello (one board = one project) ---
    board = get_trello_payload()["board"]
    lists = board["lists"]
    projects.append(
        Project(
            id=board["id"],
            tool="trello",
            name=board["name"],
            description=board.get("desc") or "",
        )
    )
    for card in board.get("cards", []):
        members = card.get("members") or []
        assignee = ", ".join(m.get("fullName", "") for m in members) or "Unassigned"
        due_raw = card.get("due") or ""
        due_date = due_raw[:10] if due_raw else ""
        tasks.append(
            Task(
                id=card["id"],
                project_id=board["id"],
                name=card["name"],
                status=trello_list_to_status(card["idList"], lists),
                assignee=assignee,
                priority=_priority_heuristic(card["name"]),
                due_date=due_date,
                source_tool="trello",
            )
        )
        for c in card.get("comments", []):
            creator = (c.get("memberCreator") or {}).get("fullName", "Unknown")
            body = (c.get("data") or {}).get("text", "")
            comments.append(
                Comment(
                    id=c["id"],
                    task_id=card["id"],
                    author=creator,
                    body=body,
                    parent_id=c.get("parent"),
                )
            )

    # --- ClickUp (live API if CLICKUP_API_KEY is set, else mocks) ---
    live_clickup = fetch_live_clickup_for_ingest()
    if live_clickup is not None:
        clickup_source = "live"
        for proj in live_clickup["projects"]:
            projects.append(
                Project(
                    id=proj["id"],
                    tool="clickup",
                    name=proj["name"],
                    description=proj.get("content") or "",
                )
            )
        for t in live_clickup["tasks"]:
            tasks.append(
                Task(
                    id=t["id"],
                    project_id=t["project_id"],
                    name=t["name"],
                    status=t["status"],
                    assignee=t["assignee"],
                    priority=t["priority"],
                    due_date=t["due_date"],
                    source_tool="clickup",
                )
            )
        for c in live_clickup["comments"]:
            comments.append(
                Comment(
                    id=c["id"],
                    task_id=c["task_id"],
                    author=c["author"],
                    body=c["body"],
                    parent_id=c.get("parent_id"),
                    created_at=c.get("created_at") or datetime.utcnow(),
                )
            )
    else:
        for proj in get_clickup_payload()["projects"]:
            projects.append(
                Project(
                    id=proj["id"],
                    tool="clickup",
                    name=proj["name"],
                    description=proj.get("content") or "",
                )
            )
            for t in proj.get("tasks", []):
                assignees = t.get("assignees") or []
                assignee = ", ".join(a.get("username", "") for a in assignees) or "Unassigned"
                tasks.append(
                    Task(
                        id=t["id"],
                        project_id=proj["id"],
                        name=t["name"],
                        status=normalize_clickup_status(t.get("status") or {}),
                        assignee=assignee,
                        priority=_priority_heuristic(t["name"]),
                        due_date=_clickup_due_date(str(t.get("due_date") or "")),
                        source_tool="clickup",
                    )
                )
                for c in t.get("comments", []):
                    author = (c.get("user") or {}).get("username", "Unknown")
                    comments.append(
                        Comment(
                            id=c["id"],
                            task_id=t["id"],
                            author=author,
                            body=c.get("comment_text") or "",
                            parent_id=c.get("parent"),
                        )
                    )

    db.add_all(projects)
    db.add_all(tasks)
    db.add_all(comments)
    db.commit()

    return {
        "projects": len(projects),
        "tasks": len(tasks),
        "comments": len(comments),
        "clickup_source": clickup_source,
    }
