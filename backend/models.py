from pydantic import BaseModel, Field, field_validator
from typing import Optional, List, Literal
from datetime import datetime

_STATUS = frozenset({"todo", "in_progress", "done", "blocked"})
_PRIORITY = frozenset({"low", "medium", "high"})
_TOOL = frozenset({"asana", "trello", "clickup", "local"})


def _norm_status(v: str) -> str:
    s = (v or "todo").strip().lower().replace(" ", "_")
    if s in _STATUS:
        return s
    raise ValueError(f"status must be one of {sorted(_STATUS)}")


def _norm_priority(v: str) -> str:
    s = (v or "medium").strip().lower()
    if s in _PRIORITY:
        return s
    raise ValueError(f"priority must be one of {sorted(_PRIORITY)}")


def _norm_tool(v: str) -> str:
    s = (v or "local").strip().lower()
    if s in _TOOL:
        return s
    raise ValueError(f"tool must be one of {sorted(_TOOL)}")


class TaskSummaryCounts(BaseModel):
    """ongoing=in_progress, pending=todo+blocked, completed=done"""

    ongoing: int
    pending: int
    completed: int


class ProjectListItem(BaseModel):
    id: str
    tool: str
    name: str
    description: str
    task_summary: TaskSummaryCounts


class TaskListItem(BaseModel):
    id: str
    project_id: str
    name: str
    status: str
    assignee: str
    priority: str
    due_date: str
    source_tool: str


class CommentSchema(BaseModel):
    id: str
    task_id: str
    author: str
    body: str
    parent_id: Optional[str] = None
    created_at: Optional[datetime] = None
    replies: List["CommentSchema"] = []

    class Config:
        from_attributes = True

CommentSchema.model_rebuild()


class TaskSchema(BaseModel):
    id: str
    project_id: str
    name: str
    status: str
    assignee: str
    priority: str
    due_date: str
    source_tool: str
    comments: List[CommentSchema] = []

    class Config:
        from_attributes = True


class ProjectSchema(BaseModel):
    id: str
    tool: str
    name: str
    description: str
    tasks: List[TaskSchema] = []

    class Config:
        from_attributes = True


class ChatHistoryTurn(BaseModel):
    """One user/assistant turn from the client UI (optional; aligns the LLM with the visible thread)."""

    role: Literal["user", "assistant"]
    content: str = ""

    @field_validator("content", mode="before")
    @classmethod
    def content_str(cls, v) -> str:
        return ("" if v is None else str(v)).strip()


class ChatRequest(BaseModel):
    """If session_id is omitted, the server creates a new chat session for this turn."""

    query: str = Field(..., min_length=1, max_length=4000)
    session_id: Optional[str] = None
    history: Optional[List[ChatHistoryTurn]] = None

    @field_validator("query")
    @classmethod
    def strip_query(cls, v: str) -> str:
        s = v.strip()
        if not s:
            raise ValueError("query cannot be empty or whitespace")
        return s

    @field_validator("session_id")
    @classmethod
    def session_strip(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        s = str(v).strip()
        return s if s else None


class ChatResponse(BaseModel):
    session_id: str
    answer: str
    explanation: str
    source_tasks: List[str] = []


class ChatSessionCreate(BaseModel):
    title: Optional[str] = Field(None, max_length=500)

    @field_validator("title")
    @classmethod
    def title_strip(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        s = v.strip()
        return s if s else None


class ChatSessionRename(BaseModel):
    title: str = Field(..., min_length=1, max_length=500)

    @field_validator("title")
    @classmethod
    def title_strip(cls, v: str) -> str:
        s = v.strip()
        if not s:
            raise ValueError("title cannot be empty")
        return s


class ChatSessionItem(BaseModel):
    id: str
    title: str
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None


class ChatMessageItem(BaseModel):
    role: Literal["user", "assistant"]
    content: str
    explanation: Optional[str] = None
    source_tasks: List[str] = []


# --- CRUD bodies ---


class ProjectCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=500)
    description: str = ""
    tool: Literal["asana", "trello", "clickup", "local"] = "local"

    @field_validator("name")
    @classmethod
    def name_strip(cls, v: str) -> str:
        s = v.strip()
        if not s:
            raise ValueError("name cannot be empty")
        return s


class ProjectUpdate(BaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=500)
    description: Optional[str] = None
    tool: Optional[Literal["asana", "trello", "clickup", "local"]] = None

    @field_validator("name")
    @classmethod
    def name_strip(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        s = v.strip()
        if not s:
            raise ValueError("name cannot be empty")
        return s


class TaskCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=500)
    status: str = "todo"
    assignee: str = "Unassigned"
    priority: str = "medium"
    due_date: str = ""
    source_tool: str = "local"

    @field_validator("name")
    @classmethod
    def name_strip(cls, v: str) -> str:
        s = v.strip()
        if not s:
            raise ValueError("name cannot be empty")
        return s

    @field_validator("status", mode="before")
    @classmethod
    def val_status(cls, v):
        return _norm_status(str(v) if v is not None else "todo")

    @field_validator("priority", mode="before")
    @classmethod
    def val_priority(cls, v):
        return _norm_priority(str(v) if v is not None else "medium")

    @field_validator("assignee", mode="before")
    @classmethod
    def assignee_strip(cls, v):
        s = (v or "").strip() if isinstance(v, str) else ""
        return s if s else "Unassigned"

    @field_validator("due_date", "source_tool", mode="before")
    @classmethod
    def strip_opt(cls, v):
        if v is None:
            return ""
        return (v or "").strip() if isinstance(v, str) else ""


class TaskUpdate(BaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=500)
    status: Optional[str] = None
    assignee: Optional[str] = None
    priority: Optional[str] = None
    due_date: Optional[str] = None
    source_tool: Optional[str] = None

    @field_validator("name")
    @classmethod
    def name_strip(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        s = v.strip()
        if not s:
            raise ValueError("name cannot be empty")
        return s

    @field_validator("status", mode="before")
    @classmethod
    def val_status(cls, v):
        if v is None:
            return None
        return _norm_status(str(v))

    @field_validator("priority", mode="before")
    @classmethod
    def val_priority(cls, v):
        if v is None:
            return None
        return _norm_priority(str(v))

    @field_validator("assignee", mode="before")
    @classmethod
    def assignee_patch(cls, v):
        if v is None:
            return None
        s = str(v).strip()
        return s if s else "Unassigned"

    @field_validator("due_date", "source_tool", mode="before")
    @classmethod
    def strip_opt_u(cls, v):
        if v is None:
            return None
        return (str(v) or "").strip()


class CommentCreate(BaseModel):
    author: str = Field(..., min_length=1, max_length=200)
    body: str = Field(..., min_length=1, max_length=10000)
    parent_id: Optional[str] = None

    @field_validator("author", "body", mode="before")
    @classmethod
    def strip_text(cls, v):
        if v is None:
            return v
        s = str(v).strip()
        if not s:
            raise ValueError("cannot be empty")
        return s

    @field_validator("parent_id", mode="before")
    @classmethod
    def parent_strip(cls, v):
        if v is None or v == "":
            return None
        return str(v).strip() or None


class CommentUpdate(BaseModel):
    author: Optional[str] = Field(None, min_length=1, max_length=200)
    body: Optional[str] = Field(None, min_length=1, max_length=10000)

    @field_validator("author", "body")
    @classmethod
    def strip_opt(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        s = v.strip()
        if not s:
            raise ValueError("cannot be empty")
        return s
