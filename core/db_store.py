"""메시지 저장소 추상화: SQLite(WAL + 스레드 잠금)와 PostgreSQL을 같은 인터페이스로 전환한다.

기본값은 SQLite 파일 경로(core_messages.db)이며, 환경변수 DATABASE_URL이
postgresql:// 또는 postgres://로 시작하면 PostgreSQL 백엔드를 사용한다(psycopg 설치 필요).
스키마 DDL은 core/schema_postgres.sql과 일치한다.
"""
from __future__ import annotations

import os
import sqlite3
import threading
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

DEFAULT_SQLITE_DB = "core_messages.db"


@runtime_checkable
class MessageStore(Protocol):
    """웹훅 수신과 라이브 카드 생성이 공유하는 메시지 저장소 인터페이스."""

    def insert_message(
        self,
        webhook_event_id: str,
        group_id: str | None,
        user_id: str | None,
        message_id: str | None,
        text: str,
        ts: int,
        is_redelivery: bool | int,
        quoted_message_id: str | None = None,
    ) -> bool: ...

    def stats(self) -> dict[str, Any]: ...

    def load_rows(self, group_id: str) -> list[tuple[Any, ...]]: ...

    def groups_for_user(self, user_id: str) -> list[str]: ...

    def latest_group(self) -> str | None: ...

    def group_summaries(self) -> list[dict[str, Any]]: ...

    def backup_to(self, dest_path: str | os.PathLike[str]) -> bool: ...

    def close(self) -> None: ...


class SQLiteMessageStore:
    """로컬 개발 및 부스 시연용 SQLite(WAL) 메시지 저장소."""

    def __init__(self, path: str | os.PathLike[str] = DEFAULT_SQLITE_DB) -> None:
        self.path = os.path.abspath(os.fspath(path))
        parent = os.path.dirname(self.path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        self.lock = threading.Lock()
        self.con = sqlite3.connect(self.path, check_same_thread=False)
        self.con.execute("PRAGMA journal_mode=WAL")
        self.con.execute("PRAGMA busy_timeout=5000")
        self.con.execute(
            """CREATE TABLE IF NOT EXISTS messages(
              webhook_event_id TEXT PRIMARY KEY,
              group_id TEXT,
              user_id TEXT,
              message_id TEXT,
              text TEXT,
              ts INTEGER,
              is_redelivery INTEGER,
              quoted_message_id TEXT
            )"""
        )
        cols = {r[1] for r in self.con.execute("PRAGMA table_info(messages)").fetchall()}
        if "quoted_message_id" not in cols:
            self.con.execute("ALTER TABLE messages ADD COLUMN quoted_message_id TEXT")
        self.con.commit()

    def insert_message(
        self,
        webhook_event_id: str,
        group_id: str | None,
        user_id: str | None,
        message_id: str | None,
        text: str,
        ts: int,
        is_redelivery: bool | int,
        quoted_message_id: str | None = None,
    ) -> bool:
        """새 메시지를 저장한다. 이미 같은 webhook_event_id가 있으면 중복으로 폐기하고 False를 반환한다."""
        with self.lock:
            try:
                self.con.execute(
                    "INSERT INTO messages("
                    "webhook_event_id, group_id, user_id, message_id, text, ts, is_redelivery, quoted_message_id"
                    ") VALUES(?,?,?,?,?,?,?,?)",
                    (
                        webhook_event_id,
                        group_id,
                        user_id,
                        message_id,
                        text,
                        ts,
                        int(bool(is_redelivery)),
                        quoted_message_id,
                    ),
                )
                self.con.commit()
                return True
            except sqlite3.IntegrityError:
                return False

    def stats(self) -> dict[str, Any]:
        with self.lock:
            total = self.con.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
            groups = self.con.execute(
                "SELECT group_id, COUNT(*) FROM messages GROUP BY group_id"
            ).fetchall()
            redelivered = self.con.execute(
                "SELECT COUNT(*) FROM messages WHERE is_redelivery=1"
            ).fetchone()[0]
        return {"stored": total, "redelivered_stored": redelivered, "by_group": groups}

    def load_rows(self, group_id: str) -> list[tuple[Any, ...]]:
        with self.lock:
            return self.con.execute(
                "SELECT rowid, user_id, text, ts, message_id, quoted_message_id "
                "FROM messages WHERE group_id=? ORDER BY ts, rowid",
                (group_id,),
            ).fetchall()

    def groups_for_user(self, user_id: str) -> list[str]:
        with self.lock:
            rows = self.con.execute(
                "SELECT group_id, MAX(ts) FROM messages "
                "WHERE user_id=? AND group_id IS NOT NULL "
                "GROUP BY group_id ORDER BY 2 DESC",
                (user_id,),
            ).fetchall()
        return [g for g, _ in rows]

    def latest_group(self) -> str | None:
        with self.lock:
            row = self.con.execute(
                "SELECT group_id FROM messages WHERE group_id IS NOT NULL ORDER BY ts DESC LIMIT 1"
            ).fetchone()
        return row[0] if row else None

    def group_summaries(self) -> list[dict[str, Any]]:
        with self.lock:
            rows = self.con.execute(
                "SELECT group_id, COUNT(*), MAX(ts) FROM messages GROUP BY group_id ORDER BY 3 DESC"
            ).fetchall()
        return [{"group_id": g, "count": n, "last_ts": ts} for g, n, ts in rows]

    def backup_to(self, dest_path: str | os.PathLike[str]) -> bool:
        target = Path(dest_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        with self.lock:
            dst = sqlite3.connect(str(target))
            try:
                self.con.backup(dst)
            finally:
                dst.close()
        return True

    def close(self) -> None:
        with self.lock:
            self.con.close()


class PostgresMessageStore:
    """운영 환경용 PostgreSQL 저장소 (psycopg v3 드라이버 사용)."""

    def __init__(self, dsn: str) -> None:
        try:
            import psycopg  # type: ignore
        except ImportError as exc:
            raise RuntimeError(
                "PostgreSQL 백엔드를 쓰려면 `pip install psycopg[binary]`가 필요합니다."
            ) from exc
        self.dsn = dsn
        self._psycopg = psycopg
        self.lock = threading.Lock()
        self.con = psycopg.connect(dsn, autocommit=True)
        with self.con.cursor() as cur:
            cur.execute(
                """CREATE TABLE IF NOT EXISTS messages (
                    id BIGSERIAL PRIMARY KEY,
                    webhook_event_id TEXT NOT NULL UNIQUE,
                    group_id TEXT,
                    user_id TEXT,
                    message_id TEXT,
                    text TEXT NOT NULL,
                    ts BIGINT NOT NULL,
                    is_redelivery SMALLINT NOT NULL DEFAULT 0,
                    quoted_message_id TEXT
                )"""
            )
            cur.execute(
                "CREATE INDEX IF NOT EXISTS idx_messages_group_ts ON messages (group_id, ts, id)"
            )

    def insert_message(
        self,
        webhook_event_id: str,
        group_id: str | None,
        user_id: str | None,
        message_id: str | None,
        text: str,
        ts: int,
        is_redelivery: bool | int,
        quoted_message_id: str | None = None,
    ) -> bool:
        with self.lock, self.con.cursor() as cur:
            cur.execute(
                "INSERT INTO messages("
                "webhook_event_id, group_id, user_id, message_id, text, ts, is_redelivery, quoted_message_id"
                ") VALUES(%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT(webhook_event_id) DO NOTHING",
                (
                    webhook_event_id,
                    group_id,
                    user_id,
                    message_id,
                    text,
                    ts,
                    int(bool(is_redelivery)),
                    quoted_message_id,
                ),
            )
            return cur.rowcount == 1

    def stats(self) -> dict[str, Any]:
        with self.lock, self.con.cursor() as cur:
            cur.execute("SELECT COUNT(*) FROM messages")
            total = cur.fetchone()[0]
            cur.execute("SELECT group_id, COUNT(*) FROM messages GROUP BY group_id")
            groups = cur.fetchall()
            cur.execute("SELECT COUNT(*) FROM messages WHERE is_redelivery=1")
            redelivered = cur.fetchone()[0]
        return {"stored": total, "redelivered_stored": redelivered, "by_group": groups}

    def load_rows(self, group_id: str) -> list[tuple[Any, ...]]:
        with self.lock, self.con.cursor() as cur:
            cur.execute(
                "SELECT id, user_id, text, ts, message_id, quoted_message_id "
                "FROM messages WHERE group_id=%s ORDER BY ts, id",
                (group_id,),
            )
            return cur.fetchall()

    def groups_for_user(self, user_id: str) -> list[str]:
        with self.lock, self.con.cursor() as cur:
            cur.execute(
                "SELECT group_id, MAX(ts) FROM messages "
                "WHERE user_id=%s AND group_id IS NOT NULL "
                "GROUP BY group_id ORDER BY 2 DESC",
                (user_id,),
            )
            return [g for g, _ in cur.fetchall()]

    def latest_group(self) -> str | None:
        with self.lock, self.con.cursor() as cur:
            cur.execute(
                "SELECT group_id FROM messages WHERE group_id IS NOT NULL ORDER BY ts DESC LIMIT 1"
            )
            row = cur.fetchone()
        return row[0] if row else None

    def group_summaries(self) -> list[dict[str, Any]]:
        with self.lock, self.con.cursor() as cur:
            cur.execute(
                "SELECT group_id, COUNT(*), MAX(ts) FROM messages GROUP BY group_id ORDER BY 3 DESC"
            )
            rows = cur.fetchall()
        return [{"group_id": g, "count": n, "last_ts": ts} for g, n, ts in rows]

    def backup_to(self, dest_path: str | os.PathLike[str]) -> bool:
        return False

    def close(self) -> None:
        with self.lock:
            self.con.close()


def resolve_default_db_target() -> str:
    """환경변수 우선순위에 따라 기본 저장소 대상(DSN 또는 SQLite 경로)을 결정한다."""
    return (
        os.environ.get("DATABASE_URL")
        or os.environ.get("CORE_DB_PATH")
        or os.environ.get("POC1_DB")
        or DEFAULT_SQLITE_DB
    )


def open_message_store(dsn_or_path: str | os.PathLike[str] | None = None) -> SQLiteMessageStore | PostgresMessageStore:
    """DSN 또는 파일 경로로 알맞은 메시지 저장소 구현체를 연다."""
    target = os.fspath(dsn_or_path) if dsn_or_path is not None else resolve_default_db_target()
    if target.startswith(("postgresql://", "postgres://")):
        return PostgresMessageStore(target)
    if target.startswith("sqlite:///"):
        target = target[len("sqlite:///"):]
    return SQLiteMessageStore(target)
