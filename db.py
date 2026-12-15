import json
import os
import sqlite3
from pathlib import Path
from typing import Any, Optional

DB_PATH = Path(__file__).parent / "bot.db"
DATABASE_URL = os.getenv("DATABASE_URL", "").strip()
USE_PG = DATABASE_URL.startswith("postgres://") or DATABASE_URL.startswith("postgresql://")

if USE_PG:
    import psycopg2
    import psycopg2.extras

WEEKDAYS_UZ = {
    0: "Dushanba",
    1: "Seshanba",
    2: "Chorshanba",
    3: "Payshanba",
    4: "Juma",
    5: "Shanba",
    6: "Yakshanba",
}

WEEKDAY_ALIASES = {
    "dushanba": 0, "du": 0, "1": 0, "mon": 0, "monday": 0, "понедельник": 0, "пн": 0,
    "seshanba": 1, "se": 1, "2": 1, "tue": 1, "tuesday": 1, "вторник": 1, "вт": 1,
    "chorshanba": 2, "chor": 2, "ch": 2, "3": 2, "wed": 2, "wednesday": 2, "среда": 2, "ср": 2,
    "payshanba": 3, "pay": 3, "pa": 3, "4": 3, "thu": 3, "thursday": 3, "четверг": 3, "чт": 3,
    "juma": 4, "ju": 4, "5": 4, "fri": 4, "friday": 4, "пятница": 4, "пт": 4,
    "shanba": 5, "sha": 5, "sh": 5, "6": 5, "sat": 5, "saturday": 5, "суббота": 5, "сб": 5,
    "yakshanba": 6, "yak": 6, "ya": 6, "7": 6, "sun": 6, "sunday": 6, "воскресенье": 6, "вс": 6,
}

DEFAULT_SETTINGS = {
    "owner_id": "1429915986",
    "group_id": "-1005732109022",
    "day_off_remind_time": "15:00",
    "cleaning_remind_times": "21:00,00:00",
    "daily_report_time": "05:30",
    "auto_photo_enabled": "1",
}


class DBWrapper:
    def __init__(self) -> None:
        if USE_PG:
            self.conn = psycopg2.connect(DATABASE_URL)
            self.cur = self.conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
        else:
            self.conn = sqlite3.connect(DB_PATH)
            self.conn.row_factory = sqlite3.Row
            self.cur = self.conn.cursor()

    def _q(self, sql: str) -> str:
        return sql.replace("?", "%s") if USE_PG else sql

    def execute(self, sql: str, params: tuple = ()) -> Any:
        self.cur.execute(self._q(sql), params)
        return self.cur

    def fetchone(self) -> Optional[dict]:
        row = self.cur.fetchone()
        return dict(row) if row is not None else None

    def fetchall(self) -> list[dict]:
        return [dict(r) for r in self.cur.fetchall()]

    def commit(self) -> None:
        self.conn.commit()

    def __enter__(self) -> "DBWrapper":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        if exc_type:
            self.conn.rollback()
        else:
            self.conn.commit()
        self.cur.close()
        self.conn.close()


def init_db() -> None:
    id_col = "SERIAL PRIMARY KEY" if USE_PG else "INTEGER PRIMARY KEY AUTOINCREMENT"
    with DBWrapper() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            )
            """
        )
        conn.execute(
            f"""
            CREATE TABLE IF NOT EXISTS operators (
                id {id_col},
                full_name TEXT UNIQUE NOT NULL,
                username TEXT DEFAULT '',
                tg_id BIGINT,
                cleaning_day INTEGER,
                schedule_json TEXT NOT NULL DEFAULT '{{}}'
            )
            """
        )
        conn.execute(
            f"""
            CREATE TABLE IF NOT EXISTS photo_checks (
                id {id_col},
                shift_date TEXT NOT NULL,
                operator_id INTEGER NOT NULL,
                shift_end TEXT NOT NULL,
                reminded_at TEXT NOT NULL,
                submitted_at TEXT DEFAULT '',
                escalated INTEGER DEFAULT 0,
                UNIQUE(shift_date, operator_id, shift_end)
            )
            """
        )
        if not USE_PG:
            cols = [r["name"] for r in conn.execute("PRAGMA table_info(operators)").fetchall()]
            if "tg_id" not in cols:
                conn.execute("ALTER TABLE operators ADD COLUMN tg_id INTEGER")

        for key, value in DEFAULT_SETTINGS.items():
            conn.execute(
                "INSERT INTO settings (key, value) VALUES (?, ?) ON CONFLICT(key) DO NOTHING",
                (key, value),
            )


def get_setting(key: str) -> str:
    with DBWrapper() as conn:
        conn.execute("SELECT value FROM settings WHERE key = ?", (key,))
        row = conn.fetchone()
        return row["value"] if row else DEFAULT_SETTINGS.get(key, "")


def set_setting(key: str, value: str) -> None:
    with DBWrapper() as conn:
        conn.execute(
            "INSERT INTO settings (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )


def upsert_operator(
    full_name: str,
    schedule: dict[str, str],
    cleaning_day: Optional[int] = None,
    username: str = "",
) -> None:
    clean_username = username.lstrip("@").strip().lower() if username else ""
    schedule_str = json.dumps(schedule, ensure_ascii=False)
    with DBWrapper() as conn:
        conn.execute(
            """
            INSERT INTO operators (full_name, username, cleaning_day, schedule_json)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(full_name) DO UPDATE SET
                username = CASE WHEN excluded.username != '' THEN excluded.username ELSE operators.username END,
                cleaning_day = excluded.cleaning_day,
                schedule_json = excluded.schedule_json
            """,
            (full_name.strip(), clean_username, cleaning_day, schedule_str),
        )


def link_username(op_id: int, username: str) -> Optional[str]:
    clean_username = username.lstrip("@").strip().lower()
    with DBWrapper() as conn:
        conn.execute("SELECT full_name FROM operators WHERE id = ?", (op_id,))
        row = conn.fetchone()
        if not row:
            return None
        conn.execute("UPDATE operators SET username = ? WHERE id = ?", (clean_username, op_id))
        return row["full_name"]


def update_operator_username_by_tg(tg_id: int, username: str) -> None:
    clean_username = username.lstrip("@").strip().lower()
    if not clean_username:
        return
    with DBWrapper() as conn:
        conn.execute(
            "UPDATE operators SET username = ? WHERE tg_id = ? AND (username = '' OR username IS NULL)",
            (clean_username, tg_id),
        )


def update_operator_day_off(op_id: int, day_idx: int) -> Optional[str]:
    with DBWrapper() as conn:
        conn.execute("SELECT full_name, schedule_json FROM operators WHERE id = ?", (op_id,))
        row = conn.fetchone()
        if not row:
            return None
        sched = json.loads(row["schedule_json"] or "{}")
        # Oldingi off kunni default smenaga qaytaramiz
        shifts = [v for v in sched.values() if v and v.lower() != "off"]
        default_shift = shifts[0] if shifts else "18:00-02:00"
        for k, v in list(sched.items()):
            if v.lower() == "off":
                sched[k] = default_shift
        for d in range(7):
            sched.setdefault(str(d), default_shift)
        sched[str(day_idx)] = "off"
        conn.execute(
            "UPDATE operators SET schedule_json = ? WHERE id = ?",
            (json.dumps(sched, ensure_ascii=False), op_id),
        )
        return row["full_name"]


def update_operator_shift(op_id: int, shift_str: str) -> Optional[str]:
    with DBWrapper() as conn:
        conn.execute("SELECT full_name, schedule_json FROM operators WHERE id = ?", (op_id,))
        row = conn.fetchone()
        if not row:
            return None
        sched = json.loads(row["schedule_json"] or "{}")
        for d in range(7):
            k = str(d)
            if sched.get(k, "").lower() != "off":
                sched[k] = shift_str
        conn.execute(
            "UPDATE operators SET schedule_json = ? WHERE id = ?",
            (json.dumps(sched, ensure_ascii=False), op_id),
        )
        return row["full_name"]


def update_operator_cleaning(op_id: int, day_idx: Optional[int]) -> Optional[str]:
    with DBWrapper() as conn:
        conn.execute("SELECT full_name FROM operators WHERE id = ?", (op_id,))
        row = conn.fetchone()
        if not row:
            return None
        conn.execute("UPDATE operators SET cleaning_day = ? WHERE id = ?", (day_idx, op_id))
        return row["full_name"]


def delete_operator_by_id(op_id: int) -> Optional[str]:
    with DBWrapper() as conn:
        conn.execute("SELECT full_name FROM operators WHERE id = ?", (op_id,))
        row = conn.fetchone()
        if not row:
            return None
        conn.execute("DELETE FROM operators WHERE id = ?", (op_id,))
        return row["full_name"]


def auto_link_tg_user(tg_id: int, username: str, first_name: str, last_name: str) -> Optional[int]:
    clean_u = (username or "").lstrip("@").strip().lower()
    tg_full = f"{first_name or ''} {last_name or ''}".strip().lower()
    ops = list_operators()
    with DBWrapper() as conn:
        for op in ops:
            if op["tg_id"] == tg_id:
                return op["id"]
            if clean_u and op["username"] == clean_u:
                conn.execute("UPDATE operators SET tg_id = ? WHERE id = ?", (tg_id, op["id"]))
                return op["id"]
            if op["tg_id"] is None and tg_full:
                parts = [p.lower() for p in op["full_name"].split() if len(p) >= 4]
                if any(p in tg_full for p in parts):
                    conn.execute(
                        "UPDATE operators SET tg_id = ?, username = CASE WHEN username = '' THEN ? ELSE username END WHERE id = ?",
                        (tg_id, clean_u, op["id"]),
                    )
                    return op["id"]
    return None


def list_operators() -> list[dict]:
    with DBWrapper() as conn:
        conn.execute(
            "SELECT id, full_name, username, tg_id, cleaning_day, schedule_json FROM operators ORDER BY id"
        )
        rows = conn.fetchall()
    return [
        {
            "id": r["id"],
            "full_name": r["full_name"],
            "username": r["username"] or "",
            "tg_id": r["tg_id"],
            "cleaning_day": r["cleaning_day"],
            "schedule": json.loads(r["schedule_json"] or "{}"),
        }
        for r in rows
    ]


def record_photo_reminder(shift_date: str, operator_id: int, shift_end: str, reminded_at_iso: str) -> None:
    with DBWrapper() as conn:
        conn.execute(
            """
            INSERT INTO photo_checks (shift_date, operator_id, shift_end, reminded_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(shift_date, operator_id, shift_end) DO NOTHING
            """,
            (shift_date, operator_id, shift_end, reminded_at_iso),
        )


def mark_photo_submitted(operator_id: int, submitted_at_iso: str) -> bool:
    with DBWrapper() as conn:
        conn.execute(
            """
            SELECT id FROM photo_checks
            WHERE operator_id = ? AND submitted_at = ''
            ORDER BY id DESC LIMIT 1
            """,
            (operator_id,),
        )
        row = conn.fetchone()
        if not row:
            return False
        conn.execute(
            "UPDATE photo_checks SET submitted_at = ? WHERE id = ?",
            (submitted_at_iso, row["id"]),
        )
        return True


def get_pending_photo_escalations() -> list[dict]:
    with DBWrapper() as conn:
        conn.execute(
            """
            SELECT pc.id, pc.shift_date, pc.operator_id, pc.shift_end, pc.reminded_at,
                   o.full_name, o.username, o.tg_id
            FROM photo_checks pc
            JOIN operators o ON o.id = pc.operator_id
            WHERE pc.submitted_at = '' AND pc.escalated = 0
            """
        )
        return conn.fetchall()


def mark_photo_escalated(check_id: int) -> None:
    with DBWrapper() as conn:
        conn.execute("UPDATE photo_checks SET escalated = 1 WHERE id = ?", (check_id,))


def get_photo_checks_for_date(shift_date: str) -> list[dict]:
    with DBWrapper() as conn:
        conn.execute(
            """
            SELECT pc.operator_id, pc.shift_end, pc.submitted_at, o.full_name, o.username, o.tg_id
            FROM photo_checks pc
            JOIN operators o ON o.id = pc.operator_id
            WHERE pc.shift_date = ?
            ORDER BY pc.shift_end, o.full_name
            """,
            (shift_date,),
        )
        return conn.fetchall()


def parse_weekday(text: str) -> Optional[int]:
    return WEEKDAY_ALIASES.get(text.strip().lower())
