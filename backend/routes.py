import json
import logging
import time
import uuid
from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy import func
from sqlalchemy.orm import Session

from backend.database import ChatMessage, ChatSession, Comment, Project, Task, get_db
from backend.ingestion import ingest_from_mocks
from backend.models import (
    ChatMessageItem,
    ChatRequest,
    ChatResponse,
    ChatSessionCreate,
    ChatSessionItem,
    ChatSessionRename,
    CommentCreate,
    CommentSchema,
    CommentUpdate,
    ProjectCreate,
    ProjectListItem,
    ProjectUpdate,
    TaskCreate,
    TaskListItem,
    TaskSchema,
    TaskSummaryCounts,
    TaskUpdate,
)
from backend.rag import rebuild_rag_index
from backend.rag.agent_runner import run_agent_async
from backend.rag.clickup_tool import (
    clickup_api_configured,
    fetch_live_clickup_for_ingest,
    fetch_live_clickup_task_detail,
    fetch_live_task_rows_for_list,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api")

_CHAT_TITLE_MAX = 80

# ---------------------------------------------------------------------------
# In-memory TTL cache for live ClickUp API responses.
# Prevents hammering the ClickUp API on every Streamlit rerun.
# ---------------------------------------------------------------------------
_clickup_cache: dict[str, tuple[float, Any]] = {}
_CLICKUP_CACHE_TTL = 120  # seconds


def _cached_clickup(key: str, fetcher):
    """Return cached value if fresh, otherwise call fetcher and cache the result."""
    now = time.time()
    entry = _clickup_cache.get(key)
    if entry and now - entry[0] < _CLICKUP_CACHE_TTL:
        logger.debug("ClickUp cache HIT: %s", key)
        return entry[1]
    logger.info("ClickUp cache MISS: %s — fetching from API", key)
    result = fetcher()
    _clickup_cache[key] = (now, result)
    return result


def _title_from_first_message(q: str) -> str:
    s = (q or "").strip().replace("\n", " ")
    if not s:
        return "New chat"
    return s[:_CHAT_TITLE_MAX] + ("…" if len(s) > _CHAT_TITLE_MAX else "")


def _require_active_session(db: Session, session_id: str) -> ChatSession:
    s = (
        db.query(ChatSession)
        .filter(ChatSession.id == session_id, ChatSession.is_active.is_(True))
        .first()
    )
    if not s:
        raise HTTPException(status_code=404, detail="Chat session not found")
    return s


def _session_list_item(s: ChatSession) -> ChatSessionItem:
    return ChatSessionItem(
        id=s.id,
        title=s.title,
        created_at=s.created_at,
        updated_at=s.updated_at,
    )


def _message_to_item(m: ChatMessage) -> ChatMessageItem:
    if m.role == "user":
        return ChatMessageItem(role="user", content=m.content or "")
    expl: str | None = None
    sources: list[str] = []
    if m.response_json:
        try:
            data = json.loads(m.response_json)
            expl = (data.get("explanation") or "").strip() or None
            raw_st = data.get("source_tasks")
            if isinstance(raw_st, list):
                sources = [str(x).strip() for x in raw_st if str(x).strip()]
        except json.JSONDecodeError:
            pass
    return ChatMessageItem(
        role="assistant",
        content=m.content or "",
        explanation=expl,
        source_tasks=sources,
    )


def _reindex_safe(db: Session) -> None:
    try:
        rebuild_rag_index(db)
    except Exception:
        logger.exception("RAG reindex after mutation failed; data saved but chat retrieval may be stale")


def _delete_comment_subtree(db: Session, comment_id: str, task_id: str) -> None:
    all_c = db.query(Comment).filter(Comment.task_id == task_id).all()
    by_id = {c.id: c for c in all_c}
    if comment_id not in by_id:
        raise HTTPException(status_code=404, detail="Comment not found")
    stack = [comment_id]
    subtree: set[str] = set()
    while stack:
        cid = stack.pop()
        if cid in subtree:
            continue
        subtree.add(cid)
        for c in all_c:
            if c.parent_id == cid:
                stack.append(c.id)
    remaining = set(subtree)
    while remaining:
        leaves = [
            i
            for i in remaining
            if not any(c.parent_id == i and c.id in remaining for c in all_c)
        ]
        if not leaves:
            break
        for lid in leaves:
            db.query(Comment).filter(Comment.id == lid).delete(synchronize_session=False)
            remaining.discard(lid)


def _task_counts(tasks: list[Task]) -> TaskSummaryCounts:
    ongoing = sum(1 for t in tasks if t.status == "in_progress")
    pending = sum(1 for t in tasks if t.status in ("todo", "blocked"))
    completed = sum(1 for t in tasks if t.status == "done")
    return TaskSummaryCounts(ongoing=ongoing, pending=pending, completed=completed)


def _task_counts_from_dict_tasks(task_dicts: list[dict]) -> TaskSummaryCounts:
    ongoing = sum(1 for t in task_dicts if t.get("status") == "in_progress")
    pending = sum(1 for t in task_dicts if t.get("status") in ("todo", "blocked"))
    completed = sum(1 for t in task_dicts if t.get("status") == "done")
    return TaskSummaryCounts(ongoing=ongoing, pending=pending, completed=completed)


def _comment_node(c: Comment, all_comments: list[Comment]) -> CommentSchema:
    children = sorted(
        [x for x in all_comments if x.parent_id == c.id],
        key=lambda x: ((x.created_at or datetime.min).timestamp(), x.id),
    )
    return CommentSchema(
        id=c.id,
        task_id=c.task_id,
        author=c.author,
        body=c.body,
        parent_id=c.parent_id,
        created_at=c.created_at,
        replies=[_comment_node(ch, all_comments) for ch in children],
    )


def _comment_forest(all_comments: list[Comment]) -> list[CommentSchema]:
    roots = sorted(
        [c for c in all_comments if c.parent_id is None],
        key=lambda x: ((x.created_at or datetime.min).timestamp(), x.id),
    )
    return [_comment_node(c, all_comments) for c in roots]


# --- read ---


@router.get("/projects", response_model=list[ProjectListItem])
def list_projects(
    live_clickup: bool = Query(
        default=False,
        description="When true and CLICKUP_API_KEY is set, ClickUp lists/tasks come from the live API (Dashboard).",
    ),
    db: Session = Depends(get_db),
):
    live_clickup_items: list[ProjectListItem] | None = None
    if live_clickup and clickup_api_configured():
        try:
            cu = _cached_clickup(
                "projects_no_comments",
                lambda: fetch_live_clickup_for_ingest(skip_comments=True),
            )
        except RuntimeError:
            cu = None
        if cu is not None:
            by_list: dict[str, list[dict]] = {}
            for t in cu["tasks"]:
                by_list.setdefault(t["project_id"], []).append(t)
            live_clickup_items = [
                ProjectListItem(
                    id=proj["id"],
                    tool="clickup",
                    name=proj["name"],
                    description=proj.get("content") or "",
                    task_summary=_task_counts_from_dict_tasks(
                        by_list.get(proj["id"], [])
                    ),
                )
                for proj in cu["projects"]
            ]

    projects = db.query(Project).order_by(Project.tool, Project.name).all()
    out: list[ProjectListItem] = []
    for p in projects:
        if live_clickup_items is not None and p.tool == "clickup":
            continue
        tasks = db.query(Task).filter(Task.project_id == p.id).all()
        out.append(
            ProjectListItem(
                id=p.id,
                tool=p.tool,
                name=p.name,
                description=p.description or "",
                task_summary=_task_counts(tasks),
            )
        )
    if live_clickup_items is not None:
        out.extend(live_clickup_items)
    out.sort(key=lambda x: (x.tool, (x.name or "").lower()))
    return out


@router.get("/projects/{project_id}/tasks", response_model=list[TaskListItem])
def list_project_tasks(
    project_id: str,
    live_clickup: bool = Query(
        default=False,
        description="When true and key is set, fetch tasks for this ClickUp list from the API.",
    ),
    db: Session = Depends(get_db),
):
    p = db.query(Project).filter(Project.id == project_id).first()
    use_live = (
        live_clickup
        and clickup_api_configured()
        and (p is None or p.tool == "clickup")
    )
    if use_live:
        rows, err = _cached_clickup(
            f"task_rows:{project_id}",
            lambda: fetch_live_task_rows_for_list(project_id),
        )
        if err is None:
            return [
                TaskListItem(
                    id=r["id"],
                    project_id=r["project_id"],
                    name=r["name"],
                    status=r["status"],
                    assignee=r["assignee"],
                    priority=r["priority"],
                    due_date=r["due_date"],
                    source_tool=r["source_tool"],
                )
                for r in rows
            ]
        if err != "not_configured":
            raise HTTPException(status_code=404, detail=err)
    if not p:
        raise HTTPException(status_code=404, detail="Project not found")
    tasks = (
        db.query(Task)
        .filter(Task.project_id == project_id)
        .order_by(Task.status, Task.name)
        .all()
    )
    return [
        TaskListItem(
            id=t.id,
            project_id=t.project_id,
            name=t.name,
            status=t.status,
            assignee=t.assignee,
            priority=t.priority,
            due_date=t.due_date,
            source_tool=t.source_tool,
        )
        for t in tasks
    ]


@router.get("/tasks/{task_id}", response_model=TaskSchema)
def get_task(
    task_id: str,
    live_clickup: bool = Query(
        default=False,
        description="When true and key is set, load this task from ClickUp if missing or source_tool=clickup.",
    ),
    db: Session = Depends(get_db),
):
    t = db.query(Task).filter(Task.id == task_id).first()
    use_live = live_clickup and clickup_api_configured() and (
        t is None or t.source_tool == "clickup"
    )
    if use_live:
        live = _cached_clickup(
            f"task_detail:{task_id}",
            lambda: fetch_live_clickup_task_detail(task_id),
        )
        if live:
            return TaskSchema(
                id=live["id"],
                project_id=live["project_id"],
                name=live["name"],
                status=live["status"],
                assignee=live["assignee"],
                priority=live["priority"],
                due_date=live["due_date"],
                source_tool=live["source_tool"],
                comments=[CommentSchema(**c) for c in live["comments"]],
            )
    if not t:
        raise HTTPException(status_code=404, detail="Task not found")
    comments = db.query(Comment).filter(Comment.task_id == task_id).all()
    tree = _comment_forest(comments)
    return TaskSchema(
        id=t.id,
        project_id=t.project_id,
        name=t.name,
        status=t.status,
        assignee=t.assignee,
        priority=t.priority,
        due_date=t.due_date,
        source_tool=t.source_tool,
        comments=tree,
    )


# --- projects CRUD ---


def _project_to_list_item(p: Project, db: Session) -> ProjectListItem:
    tasks = db.query(Task).filter(Task.project_id == p.id).all()
    return ProjectListItem(
        id=p.id,
        tool=p.tool,
        name=p.name,
        description=p.description or "",
        task_summary=_task_counts(tasks),
    )


@router.post("/projects", response_model=ProjectListItem, status_code=201)
def create_project(payload: ProjectCreate, db: Session = Depends(get_db)):
    pid = f"local-prj-{uuid.uuid4().hex[:12]}"
    p = Project(
        id=pid,
        tool=payload.tool,
        name=payload.name.strip(),
        description=(payload.description or "").strip(),
    )
    db.add(p)
    db.commit()
    db.refresh(p)
    _reindex_safe(db)
    return _project_to_list_item(p, db)


@router.patch("/projects/{project_id}", response_model=ProjectListItem)
def update_project(
    project_id: str, payload: ProjectUpdate, db: Session = Depends(get_db)
):
    p = db.query(Project).filter(Project.id == project_id).first()
    if not p:
        raise HTTPException(status_code=404, detail="Project not found")
    data = payload.model_dump(exclude_unset=True)
    if "name" in data:
        p.name = data["name"]
    if "description" in data:
        p.description = data["description"] or ""
    if "tool" in data and data["tool"] is not None:
        p.tool = data["tool"]
    db.commit()
    db.refresh(p)
    _reindex_safe(db)
    return _project_to_list_item(p, db)


@router.delete("/projects/{project_id}", status_code=204)
def delete_project(project_id: str, db: Session = Depends(get_db)):
    p = db.query(Project).filter(Project.id == project_id).first()
    if not p:
        raise HTTPException(status_code=404, detail="Project not found")
    db.delete(p)
    db.commit()
    _reindex_safe(db)
    return Response(status_code=204)


# --- tasks CRUD ---


@router.post("/projects/{project_id}/tasks", response_model=TaskSchema, status_code=201)
def create_task(project_id: str, payload: TaskCreate, db: Session = Depends(get_db)):
    if not db.query(Project).filter(Project.id == project_id).first():
        raise HTTPException(status_code=404, detail="Project not found")
    tid = f"local-tsk-{uuid.uuid4().hex[:12]}"
    t = Task(
        id=tid,
        project_id=project_id,
        name=payload.name,
        status=payload.status,
        assignee=payload.assignee or "Unassigned",
        priority=payload.priority,
        due_date=payload.due_date or "",
        source_tool=payload.source_tool or "local",
    )
    db.add(t)
    db.commit()
    db.refresh(t)
    _reindex_safe(db)
    return TaskSchema(
        id=t.id,
        project_id=t.project_id,
        name=t.name,
        status=t.status,
        assignee=t.assignee,
        priority=t.priority,
        due_date=t.due_date,
        source_tool=t.source_tool,
        comments=[],
    )


@router.patch("/tasks/{task_id}", response_model=TaskSchema)
def update_task(task_id: str, payload: TaskUpdate, db: Session = Depends(get_db)):
    t = db.query(Task).filter(Task.id == task_id).first()
    if not t:
        raise HTTPException(status_code=404, detail="Task not found")
    data = payload.model_dump(exclude_unset=True)
    if "name" in data:
        t.name = data["name"]
    if "status" in data and data["status"] is not None:
        t.status = data["status"]
    if "assignee" in data:
        t.assignee = data["assignee"] or "Unassigned"
    if "priority" in data and data["priority"] is not None:
        t.priority = data["priority"]
    if "due_date" in data:
        t.due_date = data["due_date"] or ""
    if "source_tool" in data:
        t.source_tool = data["source_tool"] or ""
    db.commit()
    db.refresh(t)
    _reindex_safe(db)
    comments = db.query(Comment).filter(Comment.task_id == task_id).all()
    return TaskSchema(
        id=t.id,
        project_id=t.project_id,
        name=t.name,
        status=t.status,
        assignee=t.assignee,
        priority=t.priority,
        due_date=t.due_date,
        source_tool=t.source_tool,
        comments=_comment_forest(comments),
    )


@router.delete("/tasks/{task_id}", status_code=204)
def delete_task(task_id: str, db: Session = Depends(get_db)):
    t = db.query(Task).filter(Task.id == task_id).first()
    if not t:
        raise HTTPException(status_code=404, detail="Task not found")
    db.delete(t)
    db.commit()
    _reindex_safe(db)
    return Response(status_code=204)


# --- comments CRUD ---


@router.post("/tasks/{task_id}/comments", response_model=CommentSchema, status_code=201)
def create_comment(task_id: str, payload: CommentCreate, db: Session = Depends(get_db)):
    t = db.query(Task).filter(Task.id == task_id).first()
    if not t:
        raise HTTPException(status_code=404, detail="Task not found")
    if payload.parent_id:
        parent = (
            db.query(Comment)
            .filter(Comment.id == payload.parent_id, Comment.task_id == task_id)
            .first()
        )
        if not parent:
            raise HTTPException(status_code=400, detail="parent_id not on this task")
    cid = f"local-cmt-{uuid.uuid4().hex[:12]}"
    c = Comment(
        id=cid,
        task_id=task_id,
        author=payload.author,
        body=payload.body,
        parent_id=payload.parent_id,
    )
    db.add(c)
    db.commit()
    db.refresh(c)
    _reindex_safe(db)
    return CommentSchema(
        id=c.id,
        task_id=c.task_id,
        author=c.author,
        body=c.body,
        parent_id=c.parent_id,
        created_at=c.created_at,
        replies=[],
    )


@router.patch("/comments/{comment_id}", response_model=CommentSchema)
def update_comment(comment_id: str, payload: CommentUpdate, db: Session = Depends(get_db)):
    c = db.query(Comment).filter(Comment.id == comment_id).first()
    if not c:
        raise HTTPException(status_code=404, detail="Comment not found")
    data = payload.model_dump(exclude_unset=True)
    if "author" in data and data["author"] is not None:
        c.author = data["author"]
    if "body" in data and data["body"] is not None:
        c.body = data["body"]
    db.commit()
    db.refresh(c)
    _reindex_safe(db)
    return CommentSchema(
        id=c.id,
        task_id=c.task_id,
        author=c.author,
        body=c.body,
        parent_id=c.parent_id,
        created_at=c.created_at,
        replies=[],
    )


@router.delete("/comments/{comment_id}", status_code=204)
def delete_comment(comment_id: str, db: Session = Depends(get_db)):
    c = db.query(Comment).filter(Comment.id == comment_id).first()
    if not c:
        raise HTTPException(status_code=404, detail="Comment not found")
    tid = c.task_id
    _delete_comment_subtree(db, comment_id, tid)
    db.commit()
    _reindex_safe(db)
    return Response(status_code=204)


# --- sync & chat ---


@router.post("/sync")
def sync_mock_data(db: Session = Depends(get_db)):
    try:
        counts = ingest_from_mocks(db)
        rebuild_rag_index(db)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Ingest or reindex failed: {e!s}") from e
    return {"ok": True, **counts}


@router.get("/chat/sessions", response_model=list[ChatSessionItem])
def list_chat_sessions(db: Session = Depends(get_db)):
    rows = (
        db.query(ChatSession)
        .filter(ChatSession.is_active.is_(True))
        .order_by(ChatSession.updated_at.desc())
        .all()
    )
    return [_session_list_item(s) for s in rows]


@router.post("/chat/sessions", response_model=ChatSessionItem, status_code=201)
def create_chat_session(payload: ChatSessionCreate, db: Session = Depends(get_db)):
    sid = str(uuid.uuid4())
    title = payload.title.strip() if payload.title else "New chat"
    now = datetime.utcnow()
    s = ChatSession(
        id=sid,
        title=title,
        created_at=now,
        updated_at=now,
        is_active=True,
    )
    db.add(s)
    db.commit()
    db.refresh(s)
    return _session_list_item(s)


@router.patch("/chat/sessions/{session_id}", response_model=ChatSessionItem)
def rename_chat_session(
    session_id: str, payload: ChatSessionRename, db: Session = Depends(get_db)
):
    s = _require_active_session(db, session_id)
    s.title = payload.title
    s.updated_at = datetime.utcnow()
    db.commit()
    db.refresh(s)
    return _session_list_item(s)


@router.delete("/chat/sessions/{session_id}/messages", status_code=204)
def clear_session_messages(session_id: str, db: Session = Depends(get_db)):
    """Remove all turns for this session (same row in chat_sessions; LLM memory resets)."""
    session = _require_active_session(db, session_id)
    db.query(ChatMessage).filter(ChatMessage.session_id == session_id).delete(
        synchronize_session=False
    )
    session.updated_at = datetime.utcnow()
    db.commit()
    return Response(status_code=204)


@router.delete("/chat/sessions/{session_id}", status_code=204)
def delete_chat_session(session_id: str, db: Session = Depends(get_db)):
    s = db.query(ChatSession).filter(ChatSession.id == session_id).first()
    if not s:
        raise HTTPException(status_code=404, detail="Chat session not found")
    db.query(ChatMessage).filter(ChatMessage.session_id == session_id).delete(
        synchronize_session=False
    )
    s.is_active = False
    s.updated_at = datetime.utcnow()
    db.commit()
    return Response(status_code=204)


@router.get("/chat/sessions/{session_id}/messages", response_model=list[ChatMessageItem])
def get_session_messages(session_id: str, db: Session = Depends(get_db)):
    _require_active_session(db, session_id)
    rows = (
        db.query(ChatMessage)
        .filter(ChatMessage.session_id == session_id)
        .order_by(ChatMessage.turn_index.asc())
        .all()
    )
    return [_message_to_item(m) for m in rows]


@router.post("/chat", response_model=ChatResponse)
async def chat(payload: ChatRequest, db: Session = Depends(get_db)):
    try:
        now = datetime.utcnow()
        if payload.session_id:
            session = _require_active_session(db, payload.session_id)
        else:
            sid = str(uuid.uuid4())
            session = ChatSession(
                id=sid,
                title="New chat",
                created_at=now,
                updated_at=now,
                is_active=True,
            )
            db.add(session)
            db.commit()
            db.refresh(session)

        prior_rows = (
            db.query(ChatMessage)
            .filter(ChatMessage.session_id == session.id)
            .order_by(ChatMessage.turn_index.asc())
            .all()
        )
        prior_messages: list[dict[str, str]] = []
        for m in prior_rows:
            if m.role == "user":
                prior_messages.append({"role": "user", "content": m.content or ""})
            else:
                body = (m.content or "").strip() or (m.response_json or "").strip()
                prior_messages.append({"role": "assistant", "content": body})

        _hist_cap = 20
        client_prior: list[dict[str, str]] = []
        if payload.history:
            client_prior = [
                {"role": t.role, "content": t.content}
                for t in payload.history[-_hist_cap:]
            ]
        if len(client_prior) > len(prior_messages):
            prior_messages = client_prior

        prior_messages = prior_messages[-_hist_cap:]

        answer, explanation, source_tasks, response_json = await run_agent_async(
            db, payload.query, prior_messages
        )

        max_idx_row = (
            db.query(func.max(ChatMessage.turn_index))
            .filter(ChatMessage.session_id == session.id)
            .scalar()
        )
        turn_base = (max_idx_row + 1) if max_idx_row is not None else 0

        if not prior_rows:
            session.title = _title_from_first_message(payload.query)

        uid = str(uuid.uuid4())
        aid = str(uuid.uuid4())
        user_row = ChatMessage(
            id=uid,
            session_id=session.id,
            role="user",
            content=payload.query,
            context_used="",
            response_json="",
            created_at=now,
            turn_index=turn_base,
        )
        asst_row = ChatMessage(
            id=aid,
            session_id=session.id,
            role="assistant",
            content=answer,
            context_used="",
            response_json=response_json,
            created_at=now,
            turn_index=turn_base + 1,
        )
        session.updated_at = now
        db.add(user_row)
        db.add(asst_row)
        db.commit()

        return ChatResponse(
            session_id=session.id,
            answer=answer,
            explanation=explanation,
            source_tasks=source_tasks,
        )
    except HTTPException:
        raise
    except RuntimeError as e:
        raise HTTPException(status_code=503, detail=str(e)) from e
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Chat failed: {e!s}") from e
