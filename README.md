# Unified Project Intelligence Dashboard

Bring **Asana**, **Trello**, and **ClickUp**-shaped work into one **SQLite** database, explore it in a **Streamlit** UI, and ask questions through **Jarvis** — an assistant that combines **RAG** (ChromaDB + sentence-transformers), **SQL-backed aggregates**, optional **live ClickUp API** reads, and a local **Ollama** LLM via the **OpenAI Agents SDK**.

**In-depth behavior, APIs, and data model:** [`docs/TECHNICAL.md`](docs/TECHNICAL.md)

---

## Features

| Area | What you get |
|------|----------------|
| **Ingestion** | Normalized mock payloads for Asana, Trello, and ClickUp; **full sync replaces** the DB. If `CLICKUP_API_KEY` is set, ClickUp data can come from the **real API** during sync. |
| **Dashboard** | Streamlit drill-down: projects → tasks → task detail with **threaded comments**. Dashboard requests can merge **live ClickUp** lists/tasks (cached) with SQLite for other tools. |
| **CRUD** | REST APIs and **Manage** tab for projects, tasks, and comments (local ids use `local-prj-*`, `local-tsk-*`, `local-cmt-*`). Writes trigger a **best-effort Chroma reindex**. |
| **Assistant** | Multi-turn **chat sessions** stored in SQLite; agent tools for **semantic search**, **task summaries**, and **live ClickUp** queries; responses include `answer`, `explanation`, and `source_tasks`. |

---

## Architecture (high level)

```mermaid
flowchart LR
  subgraph ui [Streamlit]
    A[Dashboard / Manage / Assistant]
  end
  subgraph api [FastAPI]
    B["/api/*"]
  end
  subgraph data [Persistence]
    S[(SQLite)]
    C[(ChromaDB)]
  end
  subgraph llm [Local LLM]
    O[Ollama]
  end
  A -->|HTTP| B
  B --> S
  B -->|reindex| C
  B -->|retrieve + tools| C
  B -->|OpenAI-compatible| O
  B -.->|optional| CU[ClickUp API]
```

---

## Prerequisites

- **Python 3.10+**
- **Ollama** installed and running — [ollama.com](https://ollama.com/). Example: `ollama pull llama3.1`
- (Optional) **ClickUp personal API token** for live workspace data — set `CLICKUP_API_KEY` in `.env`

---

## Quick start

Clone the repo and work from the **repository root** (so `backend` imports resolve).

```bash
python -m venv aienv

# Windows
aienv\Scripts\activate

# macOS / Linux
# source aienv/bin/activate

pip install -r requirements.txt
copy .env.example .env   # Windows — or: cp .env.example .env
# Edit .env if needed (DB path, Ollama model, optional ClickUp).
```

### Backend

```bash
uvicorn backend.main:app --reload --host 127.0.0.1 --port 8000
```

- **Health:** `GET http://127.0.0.1:8000/health` — includes `clickup_configured` when an API key is present.
- **Load data:** `POST http://127.0.0.1:8000/api/sync` — **replaces** all rows with a fresh ingest (mock Asana/Trello; ClickUp live or mock). Rebuilds the RAG index.

### Frontend

```bash
streamlit run frontend/app.py
```

Set `BACKEND_URL` in `.env` if the API is not on `http://127.0.0.1:8000`.

### First run notes

- First **sync** may download the **embedding model** (see `EMBEDDING_MODEL` in `.env`); allow time on slow networks.
- **Load demo data** in the UI is the same as `POST /api/sync` and **wipes** existing DB content — use for demos, not alongside data you need to keep unless you back up `DB_PATH`.

---

## Environment variables

| Variable | Purpose |
|----------|---------|
| `DB_PATH` | SQLite file (default `./data/unified.db`) |
| `CHROMA_PATH` | Chroma persistence directory |
| `EMBEDDING_MODEL` | Sentence-transformers model id |
| `OLLAMA_HOST` | Ollama base URL (default `http://127.0.0.1:11434`) |
| `OLLAMA_MODEL` | Model name (must be pulled in Ollama) |
| `BACKEND_URL` | Streamlit → FastAPI base URL |
| `CLICKUP_API_KEY` | Optional — enables live ClickUp sync, dashboard reads, and the `query_clickup` agent tool |
| `CLICKUP_LIST_IDS` | Optional — comma-separated list ids to scope ClickUp sync (otherwise lists are discovered from the first team’s spaces) |

See `.env.example` for copy-paste defaults.

---

## API summary

Base URL: `http://127.0.0.1:8000` (adjust as needed).

### Reads (dashboard)

| Method | Path | Notes |
|--------|------|--------|
| GET | `/api/projects` | Query `live_clickup=true` to overlay live ClickUp when configured |
| GET | `/api/projects/{id}/tasks` | Same `live_clickup` flag for ClickUp lists |
| GET | `/api/tasks/{id}` | Same; can fetch live task + comments for ClickUp |

**Task summary** on projects: `ongoing` = `in_progress`, `pending` = `todo` + `blocked`, `completed` = `done`.

### Writes (CRUD)

| Method | Path |
|--------|------|
| POST | `/api/projects` |
| PATCH / DELETE | `/api/projects/{id}` |
| POST | `/api/projects/{id}/tasks` |
| PATCH / DELETE | `/api/tasks/{id}` |
| POST | `/api/tasks/{id}/comments` |
| PATCH / DELETE | `/api/comments/{id}` |

### Sync & chat

| Method | Path | Purpose |
|--------|------|---------|
| POST | `/api/sync` | Mock/live ingest + full Chroma rebuild |
| POST | `/api/chat` | Body: `{ "query", "session_id?", "history?" }` → `{ "session_id", "answer", "explanation", "source_tasks" }` |
| GET | `/api/chat/sessions` | List active sessions |
| POST | `/api/chat/sessions` | Create session |
| PATCH | `/api/chat/sessions/{id}` | Rename |
| GET | `/api/chat/sessions/{id}/messages` | Message history |
| DELETE | `/api/chat/sessions/{id}/messages` | Clear turns in a session |
| DELETE | `/api/chat/sessions/{id}` | Soft-delete session |

Interactive docs: `http://127.0.0.1:8000/docs` (Swagger UI).

---

## Repository layout

| Path | Role |
|------|------|
| `backend/main.py` | FastAPI app, CORS, startup `init_db` |
| `backend/routes.py` | REST endpoints, ClickUp cache, chat orchestration |
| `backend/database.py` | SQLAlchemy models: `Project`, `Task`, `Comment`, `ChatSession`, `ChatMessage` |
| `backend/models.py` | Pydantic request/response schemas |
| `backend/ingestion.py` | Full-replace ingest from mocks + optional live ClickUp |
| `backend/mock_data/` | Tool-shaped mock JSON |
| `backend/rag/rag.py` | Chroma index, `retrieve_context`, response JSON parsing |
| `backend/rag/agent_runner.py` | Jarvis agent (Ollama + tools) |
| `backend/rag/agent_tools.py` | `search_knowledge_base`, `get_task_summary` |
| `backend/rag/clickup_tool.py` | Live ClickUp client + `query_clickup` tool |
| `frontend/app.py` | Streamlit UI |
| `docs/TECHNICAL.md` | Detailed design and behavior |

Runtime artifacts (`data/unified.db`, `data/chroma/`) are created under `data/` when that path is used; default `.gitignore` ignores `data/` and `.env`.

---

## Troubleshooting

| Symptom | What to check |
|---------|----------------|
| Chat errors / 503 | Ollama running? Model pulled? `OLLAMA_MODEL` matches `ollama list` |
| Empty assistant answers | Run **sync** so SQLite and Chroma have content |
| ClickUp not live | `CLICKUP_API_KEY` set on the **backend** process; health shows `clickup_configured` |
| Import errors | Run uvicorn/streamlit from **repo root**, not from `backend/` |

---

## Limitations

- Asana and Trello are **mock-only** in this repo; production would need OAuth, pagination, and incremental sync.
- RAG is **semantic chunk** retrieval plus **exact SQL grouping** via `get_task_summary`; exotic questions may still need product-specific tuning.
- Full Chroma **recreate** on each sync/write batch is appropriate for demo scale; production would favor incremental upserts.

For limitation details and assignment-style checklist, see **§13–14** in [`docs/TECHNICAL.md`](docs/TECHNICAL.md).

---

## License

Add a `LICENSE` file if you open-source this repository.
