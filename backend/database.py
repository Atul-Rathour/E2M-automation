from sqlalchemy import create_engine, Column, String, Text, DateTime, ForeignKey, Boolean, Integer
from sqlalchemy.orm import declarative_base, sessionmaker, relationship
from datetime import datetime
import os
from dotenv import load_dotenv

load_dotenv()

DB_PATH = os.getenv("DB_PATH", "./data/unified.db")
_db_dir = os.path.dirname(os.path.abspath(DB_PATH))
if _db_dir:
    os.makedirs(_db_dir, exist_ok=True)

engine = create_engine(f"sqlite:///{DB_PATH}", connect_args={"check_same_thread": False})
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)
Base = declarative_base()


class Project(Base):
    __tablename__ = "projects"
    id          = Column(String, primary_key=True)
    tool        = Column(String, nullable=False)   # asana | trello | clickup
    name        = Column(String, nullable=False)
    description = Column(Text, default="")
    created_at  = Column(DateTime, default=datetime.utcnow)
    tasks       = relationship("Task", back_populates="project", cascade="all, delete")


class Task(Base):
    __tablename__ = "tasks"
    id          = Column(String, primary_key=True)
    project_id  = Column(String, ForeignKey("projects.id"), nullable=False)
    name        = Column(String, nullable=False)
    status      = Column(String, default="todo")   # todo | in_progress | done | blocked
    assignee    = Column(String, default="Unassigned")
    priority    = Column(String, default="medium") # low | medium | high
    due_date    = Column(String, default="")
    source_tool = Column(String, default="")
    project     = relationship("Project", back_populates="tasks")
    comments    = relationship("Comment", back_populates="task", cascade="all, delete")


class Comment(Base):
    __tablename__ = "comments"
    id         = Column(String, primary_key=True)
    task_id    = Column(String, ForeignKey("tasks.id"), nullable=False)
    author     = Column(String, nullable=False)
    body       = Column(Text, nullable=False)
    parent_id  = Column(String, ForeignKey("comments.id"), nullable=True)  # threading
    created_at = Column(DateTime, default=datetime.utcnow)
    task    = relationship("Task", back_populates="comments")
    parent  = relationship("Comment", remote_side=[id], back_populates="replies")
    replies = relationship("Comment", back_populates="parent")


class ChatSession(Base):
    __tablename__ = "chat_sessions"
    id = Column(String, primary_key=True)
    title = Column(String, nullable=False, default="New chat")
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    is_active = Column(Boolean, nullable=False, default=True)
    messages = relationship(
        "ChatMessage",
        back_populates="session",
        cascade="all, delete-orphan",
        order_by="ChatMessage.turn_index",
    )


class ChatMessage(Base):
    __tablename__ = "chat_messages"
    id = Column(String, primary_key=True)
    session_id = Column(String, ForeignKey("chat_sessions.id"), nullable=False)
    role = Column(String, nullable=False)  # user | assistant
    content = Column(Text, nullable=False)
    context_used = Column(Text, nullable=False, default="")
    response_json = Column(Text, nullable=False, default="")
    created_at = Column(DateTime, default=datetime.utcnow)
    turn_index = Column(Integer, nullable=False)
    session = relationship("ChatSession", back_populates="messages")


def init_db():
    Base.metadata.create_all(bind=engine)

def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()