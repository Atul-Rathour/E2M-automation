"""ChromaDB vector store + sentence-transformers embeddings for RAG retrieval."""

from __future__ import annotations

import json
import logging
import os
import re
from typing import Any

import chromadb
from chromadb.utils import embedding_functions
from dotenv import load_dotenv
from sqlalchemy.orm import Session

from backend.database import Comment, Project, Task

load_dotenv()

logger = logging.getLogger(__name__)

CHROMA_PATH = os.getenv("CHROMA_PATH", "./data/chroma")
COLLECTION_NAME = "unified_rag"
EMBEDDING_MODEL = os.getenv("EMBEDDING_MODEL", "all-MiniLM-L6-v2")

# One SentenceTransformer + one PersistentClient per process. Creating a new
# embedding function on every /api/chat often reloads model weights from disk (slow).
_embedding_fn_singleton: Any = None
_chroma_client_singleton: chromadb.PersistentClient | None = None


def _embedding_function():
    global _embedding_fn_singleton
    if _embedding_fn_singleton is None:
        _embedding_fn_singleton = embedding_functions.SentenceTransformerEmbeddingFunction(
            model_name=EMBEDDING_MODEL,
        )
        logger.info("Loaded embedding model (cached for this process): %s", EMBEDDING_MODEL)
    return _embedding_fn_singleton


def _chroma_client() -> chromadb.PersistentClient:
    global _chroma_client_singleton
    if _chroma_client_singleton is None:
        os.makedirs(CHROMA_PATH, exist_ok=True)
        _chroma_client_singleton = chromadb.PersistentClient(path=CHROMA_PATH)
    return _chroma_client_singleton


def rebuild_rag_index(db: Session) -> None:
    """Replace Chroma: one chunk per project, task, and every comment."""
    client = _chroma_client()
    try:
        client.delete_collection(COLLECTION_NAME)
    except Exception:
        pass

    by_project = {p.id: p for p in db.query(Project).all()}
    by_task = {t.id: t for t in db.query(Task).all()}
    ids: list[str] = []
    documents: list[str] = []
    metadatas: list[dict[str, Any]] = []

    for p in by_project.values():
        doc = f"PROJECT: {p.name}\nTool: {p.tool}\nDescription: {p.description or 'N/A'}"
        ids.append(f"project:{p.id}")
        documents.append(doc)
        metadatas.append({"kind": "project", "project_id": str(p.id), "tool": str(p.tool)})

    for t in by_task.values():
        proj = by_project.get(t.project_id)
        pname = proj.name if proj else "Unknown"
        doc = (
            f"TASK: {t.name}\n"
            f"Status: {t.status}\n"
            f"Assignee: {t.assignee}\n"
            f"Priority: {t.priority}\n"
            f"Due date: {t.due_date or 'N/A'}\n"
            f"Project: {pname}\n"
            f"Source tool: {t.source_tool}"
        )
        ids.append(f"task:{t.id}")
        documents.append(doc)
        metadatas.append(
            {
                "kind": "task",
                "task_id": str(t.id),
                "project_id": str(t.project_id),
                "status": str(t.status),
                "tool": str(t.source_tool),
            }
        )

    for c in db.query(Comment).all():
        t = by_task.get(c.task_id)
        if not t:
            continue
        proj = by_project.get(t.project_id)
        pname = proj.name if proj else "Unknown"
        thread_note = ""
        if c.parent_id:
            thread_note = f"\nThread: reply (parent comment id: {c.parent_id})"
        doc = (
            f"COMMENT on task \"{t.name}\" (project: {pname}, task status: {t.status})\n"
            f"Author: {c.author}\n"
            f"Body: {c.body}"
            f"{thread_note}"
        )
        ids.append(f"comment:{c.id}")
        documents.append(doc)
        metadatas.append(
            {
                "kind": "comment",
                "comment_id": str(c.id),
                "task_id": str(c.task_id),
                "project_id": str(t.project_id),
                "author": str(c.author)[:200],
            }
        )

    if not documents:
        return

    coll = client.create_collection(
        name=COLLECTION_NAME,
        embedding_function=_embedding_function(),
        metadata={"hnsw:space": "cosine"},
    )
    coll.add(ids=ids, documents=documents, metadatas=metadatas)


def retrieve_context(query: str, k: int = 10, source_tool: str | None = None) -> str:
    if not (query or "").strip():
        return ""
    try:
        client = _chroma_client()
        coll = client.get_collection(
            COLLECTION_NAME,
            embedding_function=_embedding_function(),
        )
    except Exception as e:
        logger.warning("Chroma load failed (empty index or missing collection): %s", e)
        return ""

    try:
        count = coll.count()
        if count == 0:
            return ""
        query_params: dict = {
            "query_texts": [query.strip()],
            "n_results": min(k, count),
        }
        if source_tool:
            query_params["where"] = {"tool": source_tool.lower().strip()}
        res = coll.query(**query_params)
    except Exception as e:
        logger.warning("Chroma query failed: %s", e)
        return ""

    docs = (res.get("documents") or [[]])[0]
    metas = (res.get("metadatas") or [[]])[0]
    lines: list[str] = []
    for i, text in enumerate(docs or []):
        meta = metas[i] if i < len(metas or []) else {}
        lines.append(f"[{meta.get('kind', '?')}] {text}")
    return "\n\n".join(lines) if lines else ""


def format_rag_user_content(context: str, question: str) -> str:
    return f"CONTEXT:\n{context.strip()}\n\nQUESTION:\n{question.strip()}"


def _json_object_candidates(text: str) -> list[str]:
    """Split top-level `{...}` segments by brace depth (best-effort; ignores string literals)."""
    chunks: list[str] = []
    depth = 0
    start: int | None = None
    for i, ch in enumerate(text):
        if ch == "{":
            if depth == 0:
                start = i
            depth += 1
        elif ch == "}":
            if depth > 0:
                depth -= 1
                if depth == 0 and start is not None:
                    chunks.append(text[start : i + 1])
                    start = None
    return chunks


def _looks_like_tool_call_leak(data: dict) -> bool:
    """Local models sometimes emit function-call shaped JSON instead of the assistant schema."""
    if (data.get("answer") or "").strip():
        return False
    if "parameters" in data and "name" in data:
        return True
    if "arguments" in data and "name" in data:
        return True
    fn = data.get("function")
    if isinstance(fn, dict) and "name" in fn:
        return True
    return False


def _is_greeting_message(q: str) -> bool:
    t = (q or "").strip().lower().rstrip("!?. ")
    if not t:
        return False
    greetings = frozenset(
        {
            "hi",
            "hello",
            "hey",
            "hey there",
            "hi there",
            "yo",
            "gm",
            "good morning",
            "good afternoon",
            "good evening",
        }
    )
    if t in greetings:
        return True
    if len(t) <= 24 and t.startswith("hey") and t.replace("hey", "").strip() in ("", "jarvis", "jarvis!", "there"):
        return True
    return False


def _is_casual_intro_message(q: str) -> bool:
    """Hi + name / intro; avoids treating data questions as smalltalk."""
    if _is_greeting_message(q):
        return True
    t = (q or "").strip().lower()
    if "my name is" in t[:200]:
        return True
    if re.match(r"^(hi|hello|hey)\b", t) and len(t) <= 72:
        if re.search(r"\b(can you|could you|please|list|show|how many|what are|which tasks?)\b", t):
            return False
        return True
    return False


def _text_outside_json_objects(text: str) -> str:
    stripped = text
    for ch in _json_object_candidates(text):
        stripped = stripped.replace(ch, "", 1)
    return " ".join(stripped.split()).strip()


def _default_jarvis_invite() -> tuple[str, str, list[str], str]:
    ans = (
        "I'm Jarvis, your project assistant. Ask about tasks, projects, comments, "
        "or workload — I can use your synced tool data to answer."
    )
    expl = "No plain-language reply was extracted from the model output."
    payload = {"answer": ans, "explanation": expl, "source_tasks": []}
    return ans, expl, [], json.dumps(payload, ensure_ascii=False)


def _greeting_reply() -> tuple[str, str, list[str], str]:
    ans = (
        "Hey! I'm Jarvis, your project intelligence assistant. "
        "Ask me about tasks, projects, comments, or team workload — "
        "I'll pull live data from your synced tools."
    )
    expl = "Greeting only; no database lookup was needed."
    payload = {"answer": ans, "explanation": expl, "source_tasks": []}
    return ans, expl, [], json.dumps(payload, ensure_ascii=False)


def parse_model_json(raw: str, user_message: str | None = None) -> tuple[str, str, list[str], str]:
    """Return answer, explanation, source_tasks, canonical JSON string for persistence."""
    text = (raw or "").strip()
    default_expl = "Derived from retrieved task and project records."

    # Prefer any JSON object that contains a non-empty "answer" (last wins: often the final reply).
    for chunk in reversed(_json_object_candidates(text)):
        try:
            data = json.loads(chunk)
        except json.JSONDecodeError:
            continue
        if not isinstance(data, dict):
            continue
        ans = (data.get("answer") or "").strip()
        if not ans:
            continue
        expl = (data.get("explanation") or "").strip() or default_expl
        sources_raw = data.get("source_tasks")
        if not isinstance(sources_raw, list):
            sources: list[str] = []
        else:
            sources = [str(x).strip() for x in sources_raw if str(x).strip()]
        payload = {"answer": ans, "explanation": expl, "source_tasks": sources}
        return ans, expl, sources, json.dumps(payload, ensure_ascii=False)

    # Parsed JSON without a usable "answer" (e.g. tool-call-shaped blobs from local LLMs)
    m = re.search(r"\{[\s\S]*\}", text)
    if m:
        try:
            data = json.loads(m.group())
            if isinstance(data, dict):
                if _looks_like_tool_call_leak(data) or not (data.get("answer") or "").strip():
                    if user_message is not None and _is_casual_intro_message(user_message):
                        return _greeting_reply()
                    residual = _text_outside_json_objects(text)
                    if residual:
                        expl = "Plain-language reply extracted from the model output."
                        payload = {
                            "answer": residual,
                            "explanation": expl,
                            "source_tasks": [],
                        }
                        return residual, expl, [], json.dumps(payload, ensure_ascii=False)
                    return _default_jarvis_invite()
        except json.JSONDecodeError:
            pass

    if text:
        if user_message is not None and _is_casual_intro_message(user_message):
            return _greeting_reply()
        payload = {
            "answer": text,
            "explanation": "Plain-language assistant reply.",
            "source_tasks": [],
        }
        return (
            text,
            "Plain-language assistant reply.",
            [],
            json.dumps(payload, ensure_ascii=False),
        )
    payload = {
        "answer": "No answer generated.",
        "explanation": "The model returned an empty response.",
        "source_tasks": [],
    }
    return "No answer generated.", "The model returned an empty response.", [], json.dumps(payload, ensure_ascii=False)


def db_chat_to_ollama_messages(rows: list[Any]) -> list[dict[str, str]]:
    """Rebuild LLM-visible turns from stored ChatMessage rows (ordered by turn_index)."""
    out: list[dict[str, str]] = []
    for m in rows:
        role = (getattr(m, "role", "") or "").strip()
        if role == "user":
            ctx = (getattr(m, "context_used", None) or "").strip()
            if not ctx:
                ctx = "(No retrieved context for this turn.)"
            q = (getattr(m, "content", "") or "").strip()
            out.append({"role": "user", "content": format_rag_user_content(ctx, q)})
        elif role == "assistant":
            body = (getattr(m, "response_json", None) or "").strip()
            if not body:
                body = (getattr(m, "content", "") or "").strip()
            out.append({"role": "assistant", "content": body})
    return out
