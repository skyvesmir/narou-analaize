"""SQLiteによるデータ蓄積層。"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

DEFAULT_DB = Path.home() / ".narou-analaize" / "data.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS novels (
    ncode TEXT PRIMARY KEY,
    title TEXT,
    writer TEXT,
    story TEXT,
    biggenre INTEGER,
    genre INTEGER,
    keyword TEXT,
    novel_type INTEGER,
    end_flag INTEGER,
    general_all_no INTEGER,
    length INTEGER,
    global_point INTEGER,
    daily_point INTEGER,
    weekly_point INTEGER,
    monthly_point INTEGER,
    fav_novel_cnt INTEGER,
    impression_cnt INTEGER,
    review_cnt INTEGER,
    weekly_unique INTEGER,
    general_firstup TEXT,
    general_lastup TEXT,
    fetched_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS registry (
    ncode TEXT PRIMARY KEY,
    added_at TEXT NOT NULL,
    memo TEXT
);

-- エピソード別PVのスナップショット（日ごとに全話分を保存）
CREATE TABLE IF NOT EXISTS episode_snapshots (
    ncode TEXT NOT NULL,
    snapshot_date TEXT NOT NULL,
    episode INTEGER NOT NULL,
    pv INTEGER NOT NULL,
    unique_count INTEGER,
    PRIMARY KEY (ncode, snapshot_date, episode)
);

-- 日別アクセス（KASASAGI day ページ由来）
CREATE TABLE IF NOT EXISTS daily_access (
    ncode TEXT NOT NULL,
    date TEXT NOT NULL,
    pv INTEGER NOT NULL,
    unique_count INTEGER,
    app_pv INTEGER,
    sp_pv INTEGER,
    pc_pv INTEGER,
    collected_at TEXT NOT NULL,
    PRIMARY KEY (ncode, date)
);

-- 時間別PVサンプル（投稿時間推奨用。日次バッチで top ページを保存）
CREATE TABLE IF NOT EXISTS hourly_stats (
    ncode TEXT NOT NULL,
    date TEXT NOT NULL,
    hour INTEGER NOT NULL,
    pv INTEGER NOT NULL,
    PRIMARY KEY (ncode, date, hour)
);

-- 更新イベント（general_lastup の変化を検知）
CREATE TABLE IF NOT EXISTS update_events (
    ncode TEXT NOT NULL,
    detected_at TEXT NOT NULL,
    general_lastup TEXT,
    prev_general_lastup TEXT,
    new_episodes INTEGER,
    PRIMARY KEY (ncode, detected_at)
);
"""


def connect(db_path: str | Path | None = None) -> sqlite3.Connection:
    path = Path(db_path) if db_path else DEFAULT_DB
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    return conn


def add_to_registry(conn: sqlite3.Connection, ncode: str, memo: str = "") -> bool:
    from datetime import datetime

    cur = conn.execute(
        "INSERT OR IGNORE INTO registry (ncode, added_at, memo) VALUES (?, ?, ?)",
        (ncode.lower(), datetime.now().isoformat(timespec="seconds"), memo),
    )
    conn.commit()
    return cur.rowcount > 0


def remove_from_registry(conn: sqlite3.Connection, ncode: str) -> bool:
    cur = conn.execute("DELETE FROM registry WHERE ncode = ?", (ncode.lower(),))
    conn.commit()
    return cur.rowcount > 0


def list_registry(conn: sqlite3.Connection) -> list[str]:
    return [r["ncode"] for r in conn.execute("SELECT ncode FROM registry ORDER BY added_at")]


def upsert_novel(conn: sqlite3.Connection, novel: dict[str, Any]) -> None:
    from datetime import datetime

    fields = {
        "title": "title",
        "writer": "writer",
        "story": "story",
        "biggenre": "biggenre",
        "genre": "genre",
        "keyword": "keyword",
        "novel_type": "novel_type",
        "end": "end_flag",
        "general_all_no": "general_all_no",
        "length": "length",
        "global_point": "global_point",
        "daily_point": "daily_point",
        "weekly_point": "weekly_point",
        "monthly_point": "monthly_point",
        "fav_novel_cnt": "fav_novel_cnt",
        "impression_cnt": "impression_cnt",
        "review_cnt": "review_cnt",
        "weekly_unique": "weekly_unique",
        "general_firstup": "general_firstup",
        "general_lastup": "general_lastup",
    }
    cols = ["ncode"] + list(fields.values()) + ["fetched_at"]
    values: list[Any] = [
        novel["ncode"].lower(),
        *[novel.get(src) for src in fields],
        datetime.now().isoformat(timespec="seconds"),
    ]
    placeholders = ", ".join("?" for _ in cols)
    updates = ", ".join(f"{c} = excluded.{c}" for c in cols[1:])
    conn.execute(
        f"INSERT INTO novels ({', '.join(cols)}) VALUES ({placeholders}) "
        f"ON CONFLICT(ncode) DO UPDATE SET {updates}",
        values,
    )


def save_episode_snapshot(
    conn: sqlite3.Connection,
    ncode: str,
    snapshot_date: str,
    episodes: list[tuple[int, int, int | None]],
) -> int:
    """episodes: [(episode, pv, unique)]"""
    rows = [
        (ncode.lower(), snapshot_date, ep, pv, uni) for ep, pv, uni in episodes
    ]
    conn.executemany(
        "INSERT OR REPLACE INTO episode_snapshots "
        "(ncode, snapshot_date, episode, pv, unique_count) VALUES (?, ?, ?, ?, ?)",
        rows,
    )
    conn.commit()
    return len(rows)


def save_daily_access(
    conn: sqlite3.Connection,
    ncode: str,
    rows: list[dict[str, Any]],
) -> int:
    from datetime import datetime

    now = datetime.now().isoformat(timespec="seconds")
    data = [
        (
            ncode.lower(),
            r["date"],
            r["pv"],
            r.get("unique"),
            r.get("app_pv"),
            r.get("sp_pv"),
            r.get("pc_pv"),
            now,
        )
        for r in rows
    ]
    conn.executemany(
        "INSERT OR REPLACE INTO daily_access "
        "(ncode, date, pv, unique_count, app_pv, sp_pv, pc_pv, collected_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        data,
    )
    conn.commit()
    return len(data)


def save_hourly_stats(conn: sqlite3.Connection, ncode: str, hourly_by_date: dict) -> int:
    """kasasagi.parse_hourly の結果 {date: [HourlyAccess, ...]} を保存する。"""
    rows = [
        (ncode.lower(), date, h.hour, h.pv)
        for date, hours in hourly_by_date.items()
        for h in hours
    ]
    conn.executemany(
        "INSERT OR REPLACE INTO hourly_stats (ncode, date, hour, pv) VALUES (?, ?, ?, ?)",
        rows,
    )
    conn.commit()
    return len(rows)


def record_update_event(
    conn: sqlite3.Connection,
    ncode: str,
    general_lastup: str | None,
    prev_general_lastup: str | None,
    new_episodes: int,
) -> bool:
    """更新を検知した場合のみ記録する。"""
    from datetime import datetime

    if prev_general_lastup is not None and general_lastup == prev_general_lastup:
        return False

    conn.execute(
        "INSERT OR REPLACE INTO update_events "
        "(ncode, detected_at, general_lastup, prev_general_lastup, new_episodes) "
        "VALUES (?, ?, ?, ?, ?)",
        (
            ncode.lower(),
            datetime.now().isoformat(timespec="seconds"),
            general_lastup,
            prev_general_lastup,
            new_episodes,
        ),
    )
    conn.commit()
    return True


def get_novel(conn: sqlite3.Connection, ncode: str) -> dict | None:
    row = conn.execute(
        "SELECT * FROM novels WHERE ncode = ?", (ncode.lower(),)
    ).fetchone()
    return dict(row) if row else None


def get_latest_snapshots(conn: sqlite3.Connection, ncode: str) -> list[dict]:
    """最新スナップショット日の全エピソード行を返す。"""
    row = conn.execute(
        "SELECT MAX(snapshot_date) AS d FROM episode_snapshots WHERE ncode = ?",
        (ncode.lower(),),
    ).fetchone()
    if not row or not row["d"]:
        return []
    return [
        dict(r)
        for r in conn.execute(
            "SELECT * FROM episode_snapshots WHERE ncode = ? AND snapshot_date = ? "
            "ORDER BY episode",
            (ncode.lower(), row["d"]),
        )
    ]


def get_episode_history(conn: sqlite3.Connection, ncode: str) -> list[dict]:
    """エピソード×スナップショット日の履歴（離脱カーブ比較用）。"""
    return [
        dict(r)
        for r in conn.execute(
            "SELECT * FROM episode_snapshots WHERE ncode = ? ORDER BY snapshot_date, episode",
            (ncode.lower(),),
        )
    ]


def get_daily_series(conn: sqlite3.Connection, ncode: str) -> list[dict]:
    return [
        dict(r)
        for r in conn.execute(
            "SELECT * FROM daily_access WHERE ncode = ? ORDER BY date",
            (ncode.lower(),),
        )
    ]


def get_update_events(conn: sqlite3.Connection, ncode: str) -> list[dict]:
    return [
        dict(r)
        for r in conn.execute(
            "SELECT * FROM update_events WHERE ncode = ? ORDER BY detected_at DESC",
            (ncode.lower(),),
        )
    ]
