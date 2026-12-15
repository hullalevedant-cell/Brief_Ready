from datetime import datetime, timezone
import secrets
from sqlalchemy import ForeignKey, Text, create_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship, sessionmaker
from . import config

_args = {"check_same_thread": False} if config.DATABASE_URL.startswith("sqlite") else {}
engine = create_engine(config.DATABASE_URL, connect_args=_args, pool_pre_ping=True)
SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)


def now():
    return datetime.now(timezone.utc)


def new_share_token():
    return secrets.token_urlsafe(32)


class Base(DeclarativeBase):
    pass


class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(Text)
    email: Mapped[str] = mapped_column(Text, unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(Text)
    role: Mapped[str] = mapped_column(Text, default="member")  # lead | member | reviewer
    created_at: Mapped[datetime] = mapped_column(default=now)


class Project(Base):
    __tablename__ = "projects"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(Text)
    ptype: Mapped[str] = mapped_column(Text)
    customer: Mapped[str] = mapped_column(Text, default="")
    customer_email: Mapped[str] = mapped_column(Text, default="")
    owner_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), default=None)
    share_token: Mapped[str] = mapped_column(Text, unique=True, index=True, default=new_share_token)
    status: Mapped[str] = mapped_column(Text, default="draft")
    customer_confirmed_at: Mapped[datetime | None] = mapped_column(default=None)
    created_at: Mapped[datetime] = mapped_column(default=now)
    owner: Mapped[User | None] = relationship()
    fields: Mapped[list["Field"]] = relationship(back_populates="project", cascade="all, delete-orphan", order_by="Field.id")
    share_links: Mapped[list["ShareLink"]] = relationship(back_populates="project", cascade="all, delete-orphan", order_by="ShareLink.id.desc()")


class ShareLink(Base):
    __tablename__ = "share_links"
    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id"), index=True)
    token: Mapped[str] = mapped_column(Text, unique=True, index=True, default=new_share_token)
    created_at: Mapped[datetime] = mapped_column(default=now)
    revoked: Mapped[bool] = mapped_column(default=False)
    project: Mapped[Project] = relationship(back_populates="share_links")


class Field(Base):
    __tablename__ = "fields"
    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id"))
    key: Mapped[str] = mapped_column(Text)
    label: Mapped[str] = mapped_column(Text)
    hint: Mapped[str] = mapped_column(Text, default="")
    required: Mapped[bool] = mapped_column(default=True)
    value: Mapped[str] = mapped_column(Text, default="")
    quote: Mapped[str] = mapped_column(Text, default="")
    note: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(Text, default="missing")  # missing | unclear | awaiting | confirmed | done
    source_message_id: Mapped[int | None] = mapped_column(default=None)
    project: Mapped[Project] = relationship(back_populates="fields")


class Message(Base):
    __tablename__ = "messages"
    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id"))
    kind: Mapped[str] = mapped_column(Text)  # request | reply
    text: Mapped[str] = mapped_column(Text)
    ext_id: Mapped[str] = mapped_column(Text, default="")  # email Message-ID, to avoid reading a reply twice
    created_at: Mapped[datetime] = mapped_column(default=now)


class EmailDraft(Base):
    __tablename__ = "emails"
    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id"))
    round: Mapped[int] = mapped_column(default=1)
    subject: Mapped[str] = mapped_column(Text, default="")
    body: Mapped[str] = mapped_column(Text, default="")
    questions: Mapped[str] = mapped_column(Text, default="[]")  # JSON: [{number,key,question}]
    sent: Mapped[bool] = mapped_column(default=False)
    llm_used: Mapped[bool] = mapped_column(default=True)
    source: Mapped[str] = mapped_column(Text, default="ai")  # ai | template
    fail_reason: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(default=now)


class Change(Base):
    __tablename__ = "changes"
    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id"))
    field_key: Mapped[str] = mapped_column(Text, default="")
    old_value: Mapped[str] = mapped_column(Text, default="")
    new_value: Mapped[str] = mapped_column(Text, default="")
    quote: Mapped[str] = mapped_column(Text, default="")
    message_id: Mapped[int | None] = mapped_column(default=None)
    kind: Mapped[str] = mapped_column(Text, default="auto")  # auto | edit | conflict | ambiguous
    status: Mapped[str] = mapped_column(Text, default="applied")  # applied | pending | rejected
    reason: Mapped[str] = mapped_column(Text, default="")
    actor_name: Mapped[str] = mapped_column(Text, default="")
    actor_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), default=None)
    created_at: Mapped[datetime] = mapped_column(default=now)


def init_db():
    Base.metadata.create_all(engine)
    # add columns introduced later to an older database file
    from sqlalchemy import inspect, text
    insp = inspect(engine)
    migrations = (
        ("projects", "customer_email", "TEXT DEFAULT ''"),
        ("projects", "owner_id", "INTEGER"),
        ("projects", "share_token", "TEXT DEFAULT ''"),
        ("projects", "status", "TEXT DEFAULT 'draft'"),
        ("projects", "customer_confirmed_at", "DATETIME"),
        ("messages", "ext_id", "TEXT DEFAULT ''"),
        ("changes", "actor_name", "TEXT DEFAULT ''"),
        ("changes", "actor_id", "INTEGER"),
        ("emails", "source", "TEXT DEFAULT 'ai'"),
        ("emails", "fail_reason", "TEXT DEFAULT ''"),
    )
    for table, col, ddl in migrations:
        if col not in [c["name"] for c in insp.get_columns(table)]:
            with engine.begin() as cx:
                cx.execute(text(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}"))
    with engine.begin() as cx:
        cx.execute(text("UPDATE emails SET source = CASE WHEN llm_used THEN 'ai' ELSE 'template' END WHERE source IS NULL OR source = '' OR (NOT llm_used AND source = 'ai')"))
        rows = cx.execute(text("SELECT id FROM projects WHERE share_token IS NULL OR share_token = ''")).fetchall()
        for (pid,) in rows:
            cx.execute(text("UPDATE projects SET share_token = :tok WHERE id = :pid"), {"tok": new_share_token(), "pid": pid})
        cx.execute(text("CREATE UNIQUE INDEX IF NOT EXISTS ix_projects_share_token ON projects (share_token)"))
        if "share_links" in insp.get_table_names() or True:
            missing_links = cx.execute(text(
                "SELECT id, share_token FROM projects "
                "WHERE id NOT IN (SELECT DISTINCT project_id FROM share_links)"
            )).fetchall()
            for pid, tok in missing_links:
                token_val = tok or new_share_token()
                cx.execute(
                    text("INSERT INTO share_links (project_id, token, created_at, revoked) VALUES (:pid, :tok, :ts, 0)"),
                    {"pid": pid, "tok": token_val, "ts": now()},
                )
