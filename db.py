import json
import sqlite3
from pathlib import Path
from typing import Optional

DB_PATH = Path(__file__).parent / "bot.db"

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
    "auto_photo_enabled": "1",
}


def get_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db() -> None:
    with get_conn() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS operators (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                full_name TEXT UNIQUE NOT NULL,
                username TEXT DEFAULT '',
                tg_id INTEGER,
                cleaning_day INTEGER,
                schedule_json TEXT NOT NULL DEFAULT '{}'
            )
            """
        )
        # Eski bazada tg_id ustuni bo'lmasa qo'shib qo'yamiz
        cols = [r["name"] for r in conn.execute("PRAGMA table_info(operators)").fetchall()]
        if "tg_id" not in cols:
            conn.execute("ALTER TABLE operators ADD COLUMN tg_id INTEGER")
        for key, value in DEFAULT_SETTINGS.items():
            conn.execute(
                "INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)",
                (key, value),
            )
        conn.commit()


def get_setting(key: str) -> str:
    with get_conn() as conn:
        row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
        if row:
            return row["value"]
        return DEFAULT_SETTINGS.get(key, "")


def set_setting(key: str, value: str) -> None:
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO settings (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )
        conn.commit()


def upsert_operator(
    full_name: str,
    schedule: dict[str, str],
    cleaning_day: Optional[int] = None,
    username: str = "",
) -> None:
    clean_username = username.lstrip("@").strip().lower() if username else ""
    schedule_str = json.dumps(schedule, ensure_ascii=False)
    with get_conn() as conn:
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
        conn.commit()


def link_username(op_id: int, username: str) -> Optional[str]:
    clean_username = username.lstrip("@").strip().lower()
    with get_conn() as conn:
        row = conn.execute("SELECT full_name FROM operators WHERE id = ?", (op_id,)).fetchone()
        if not row:
            return None
        conn.execute("UPDATE operators SET username = ? WHERE id = ?", (clean_username, op_id))
        conn.commit()
        return row["full_name"]


def delete_operator_by_id(op_id: int) -> Optional[str]:
    with get_conn() as conn:
        row = conn.execute("SELECT full_name FROM operators WHERE id = ?", (op_id,)).fetchone()
        if not row:
            return None
        conn.execute("DELETE FROM operators WHERE id = ?", (op_id,))
        conn.commit()
        return row["full_name"]


def auto_link_tg_user(tg_id: int, username: str, first_name: str, last_name: str) -> None:
    clean_u = (username or "").lstrip("@").strip().lower()
    tg_full = f"{first_name or ''} {last_name or ''}".strip().lower()
    if not tg_full and not clean_u:
        return

    ops = list_operators()
    with get_conn() as conn:
        for op in ops:
            # Agar username allaqachon mos kelsa -> tg_id ni saqlaymiz
            if clean_u and op["username"] == clean_u:
                if op["tg_id"] != tg_id:
                    conn.execute("UPDATE operators SET tg_id = ? WHERE id = ?", (tg_id, op["id"]))
                    conn.commit()
                return
            # Aks holda ism/familiya bo'yicha mos kelishini tekshiramiz
            if op["tg_id"] is None and tg_full:
                parts = [p.lower() for p in op["full_name"].split() if len(p) >= 4]
                if any(p in tg_full for p in parts):
                    conn.execute(
                        "UPDATE operators SET tg_id = ?, username = CASE WHEN username = '' THEN ? ELSE username END WHERE id = ?",
                        (tg_id, clean_u, op["id"]),
                    )
                    conn.commit()
                    return


def list_operators() -> list[dict]:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT id, full_name, username, tg_id, cleaning_day, schedule_json FROM operators ORDER BY id"
        ).fetchall()
    result = []
    for r in rows:
        result.append(
            {
                "id": r["id"],
                "full_name": r["full_name"],
                "username": r["username"] or "",
                "tg_id": r["tg_id"],
                "cleaning_day": r["cleaning_day"],
                "schedule": json.loads(r["schedule_json"] or "{}"),
            }
        )
    return result


def parse_weekday(text: str) -> Optional[int]:
    return WEEKDAY_ALIASES.get(text.strip().lower())
