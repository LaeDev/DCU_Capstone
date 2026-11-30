"""메시지 저장소 추상화 — PoC SQLite(WAL + 스레드 잠금)와 본 개발 PostgreSQL을 같은 인터페이스로 전환한다.

기본값은 SQLite 파일 경로(poc1_messages.db)이며, 환경변수 DATABASE_URL 이 postgresql:// 로 시작하면
PostgreSQL 백엔드를 사용한다(psycopg 설치 필요). 스키마 DDL은 schema_postgres.sql 과 일치한다.
"""
import os
import sqlite3
import threading


class SQLiteMessageStore:
    def __init__(self, path="poc1_messages.db"):
        self.path = path
        self.lock = threading.Lock()
        self.con = sqlite3.connect(path, check_same_thread=False)
        self.con.execute("PRAGMA journal_mode=WAL")
        self.con.execute("PRAGMA busy_timeout=5000")
        self.con.execute("""CREATE TABLE IF NOT EXISTS messages(
          webhook_event_id TEXT PRIMARY KEY, group_id TEXT, user_id TEXT,
          message_id TEXT, text TEXT, ts INTEGER, is_redelivery INTEGER,
          quoted_message_id TEXT)""")
        if "quoted_message_id" not in {r[1] for r in self.con.execute("PRAGMA table_info(messages)").fetchall()}:
            self.con.execute("ALTER TABLE messages ADD COLUMN quoted_message_id TEXT")
        self.con.commit()

    def insert_message(self, webhook_event_id, group_id, user_id, message_id, text, ts, is_redelivery, quoted_message_id=None):
        """새 메시지를 저장하고, 이미 같은 webhook_event_id가 있어 중복 폐기되면 False를 반환한다."""
        with self.lock:
            try:
                self.con.execute(
                    "INSERT INTO messages(webhook_event_id, group_id, user_id, message_id, text, ts, is_redelivery, quoted_message_id) VALUES(?,?,?,?,?,?,?,?)",
                    (webhook_event_id, group_id, user_id, message_id, text, ts, int(bool(is_redelivery)), quoted_message_id),
                )
                self.con.commit()
                return True
            except sqlite3.IntegrityError:
                return False

    def stats(self):
        with self.lock:
            n = self.con.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
            groups = self.con.execute("SELECT group_id, COUNT(*) FROM messages GROUP BY group_id").fetchall()
            redeliv = self.con.execute("SELECT COUNT(*) FROM messages WHERE is_redelivery=1").fetchone()[0]
        return {"stored": n, "redelivered_stored": redeliv, "by_group": groups}

    def load_rows(self, group_id):
        with self.lock:
            return self.con.execute(
                "SELECT rowid, user_id, text, ts, message_id, quoted_message_id FROM messages WHERE group_id=? ORDER BY ts, rowid",
                (group_id,),
            ).fetchall()

    def close(self):
        with self.lock:
            self.con.close()


class PostgresMessageStore:
    """본 개발용 PostgreSQL 저장소 (psycopg v3 드라이버 사용)."""

    def __init__(self, dsn):
        try:
            import psycopg  # type: ignore
        except ImportError as e:
            raise RuntimeError("PostgreSQL 백엔드를 쓰려면 `pip install psycopg[binary]`가 필요합니다.") from e
        self.dsn = dsn
        self._psycopg = psycopg
        self.lock = threading.Lock()
        self.con = psycopg.connect(dsn, autocommit=True)
        with self.con.cursor() as cur:
            cur.execute("""CREATE TABLE IF NOT EXISTS messages (
                id BIGSERIAL PRIMARY KEY,
                webhook_event_id TEXT NOT NULL UNIQUE,
                group_id TEXT, user_id TEXT, message_id TEXT,
                text TEXT NOT NULL, ts BIGINT NOT NULL,
                is_redelivery SMALLINT NOT NULL DEFAULT 0,
                quoted_message_id TEXT)""")
            cur.execute("CREATE INDEX IF NOT EXISTS idx_messages_group_ts ON messages (group_id, ts, id)")

    def insert_message(self, webhook_event_id, group_id, user_id, message_id, text, ts, is_redelivery, quoted_message_id=None):
        with self.lock, self.con.cursor() as cur:
            cur.execute(
                "INSERT INTO messages(webhook_event_id, group_id, user_id, message_id, text, ts, is_redelivery, quoted_message_id) "
                "VALUES(%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT(webhook_event_id) DO NOTHING",
                (webhook_event_id, group_id, user_id, message_id, text, ts, int(bool(is_redelivery)), quoted_message_id),
            )
            return cur.rowcount == 1

    def stats(self):
        with self.lock, self.con.cursor() as cur:
            cur.execute("SELECT COUNT(*) FROM messages")
            n = cur.fetchone()[0]
            cur.execute("SELECT group_id, COUNT(*) FROM messages GROUP BY group_id")
            groups = cur.fetchall()
            cur.execute("SELECT COUNT(*) FROM messages WHERE is_redelivery=1")
            redeliv = cur.fetchone()[0]
        return {"stored": n, "redelivered_stored": redeliv, "by_group": groups}

    def load_rows(self, group_id):
        with self.lock, self.con.cursor() as cur:
            cur.execute(
                "SELECT id, user_id, text, ts, message_id, quoted_message_id FROM messages WHERE group_id=%s ORDER BY ts, id",
                (group_id,),
            )
            return cur.fetchall()

    def close(self):
        with self.lock:
            self.con.close()


def open_message_store(dsn_or_path=None):
    target = dsn_or_path or os.environ.get("DATABASE_URL") or "poc1_messages.db"
    if target.startswith(("postgresql://", "postgres://")):
        return PostgresMessageStore(target)
    if target.startswith("sqlite:///"):
        target = target[len("sqlite:///"):]
    return SQLiteMessageStore(target)
