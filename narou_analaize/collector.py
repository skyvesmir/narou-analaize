"""登録作品のデータ収集パイプライン。"""

from __future__ import annotations

import datetime
import sqlite3

from . import db, kasasagi, narou_api


class CollectReport:
    def __init__(self) -> None:
        self.ncodes: list[str] = []
        self.episodes_saved: dict[str, int] = {}
        self.daily_saved: dict[str, int] = {}
        self.hourly_saved: dict[str, int] = {}
        self.updates_detected: list[dict] = []
        self.errors: list[str] = []

    def to_dict(self) -> dict:
        return {
            "ncodes": self.ncodes,
            "episodes_saved": self.episodes_saved,
            "daily_saved": self.daily_saved,
            "updates_detected": self.updates_detected,
            "errors": self.errors,
        }


def collect_novel(conn: sqlite3.Connection, ncode: str, report: CollectReport) -> None:
    ncode = ncode.lower()
    report.ncodes.append(ncode)
    try:
        # 1) 公式APIでメタデータ取得（更新検知を兼ねる）
        novels = narou_api.fetch_novels([ncode])
        if not novels:
            report.errors.append(f"{ncode}: 小説APIに見つかりません（非公開/削除/R18の可能性）")
            return
        novel = novels[0]
        prev = db.get_novel(conn, ncode)
        prev_lastup = prev.get("general_lastup") if prev else None
        db.upsert_novel(conn, novel)

        # 2) KASASAGI からエピソード別（最新集計日）と日別（当月＋前月）を取得
        chapter = kasasagi.fetch_chapter(ncode)
        today = datetime.date.today()
        last_month = today.replace(day=1) - datetime.timedelta(days=1)
        daily_rows = []
        for ym in (today.replace(day=1), last_month):
            daily_rows.extend(
                r.__dict__ for r in kasasagi.fetch_daily_month(ncode, ym.year, ym.month)
            )

        db.save_episode_snapshot(
            conn,
            ncode,
            chapter.date or today.isoformat(),
            [(e.episode, e.pv, e.unique) for e in chapter.episodes],
        )
        report.episodes_saved[ncode] = len(chapter.episodes)
        report.daily_saved[ncode] = db.save_daily_access(conn, ncode, daily_rows)

        # 2.5) KASASAGI topページから時間別PV（本日/昨日）を保存
        #      毎日収集すれば曜日×時間帯の平均が溜まり投稿時間推奨が実用化される
        try:
            report.hourly_saved[ncode] = db.save_hourly_stats(
                conn, ncode, kasasagi.fetch_hourly(ncode)
            )
        except Exception as exc:
            report.errors.append(f"{ncode}: 時間別取得失敗 {exc}")

        # 3) 更新イベント検知（general_lastup 変化 or 話数増）
        new_eps = 0
        if prev and prev.get("general_all_no") is not None:
            new_eps = max(0, (novel.get("general_all_no") or 0) - prev["general_all_no"])
        changed = (
            prev is not None
            and (novel.get("general_lastup") != prev_lastup or new_eps > 0)
        )
        if changed:
            db.record_update_event(conn, ncode, novel.get("general_lastup"), prev_lastup, new_eps)
            report.updates_detected.append(
                {
                    "ncode": ncode,
                    "general_lastup": novel.get("general_lastup"),
                    "new_episodes": new_eps,
                }
            )
    except Exception as exc:  # 収集は1作品失敗でも続行したい
        report.errors.append(f"{ncode}: {exc}")


def collect_all(conn: sqlite3.Connection, ncodes: list[str] | None = None) -> CollectReport:
    report = CollectReport()
    targets = ncodes or db.list_registry(conn)
    for i, ncode in enumerate(targets):
        collect_novel(conn, ncode, report)
    return report


def backfill(
    conn: sqlite3.Connection,
    ncode: str,
    days: int = 30,
    *,
    until: datetime.date | None = None,
    progress=None,
) -> dict:
    """過去 N 日分のエピソード別PVを遡行取得して蓄積する。

    KASASAGIの章別ページは任意の過去日（2014-07-03以降）を取得できるため、
    これを日単位でループし episode_snapshots に追記する。
    1話あたり500話/ページなので長編は複数リクエストになる点に注意。
    戻り値: {"days_fetched": 取得できた日数, "episodes_total": 最終合算行数, "errors": [...]}
    """
    ncode = ncode.lower()
    if until is None:
        until = datetime.date.today() - datetime.timedelta(days=1)  # 当日は集計中の可能性が高い
    dates = [until - datetime.timedelta(days=i) for i in range(days)]
    dates.reverse()  # 古い順に保存

    # 公開日以前は確実にデータ無しのため、遡行開始日を公開日にクランプする
    try:
        info = narou_api.fetch_novels([ncode])
        firstup = info[0].get("general_firstup", "") if info else ""
        if firstup:
            first_date = datetime.date.fromisoformat(firstup[:10])
            if dates[0] < first_date:
                dates = [d for d in dates if d >= first_date]
    except Exception:
        pass  # 公式APIが使えなければ従来通り全日程試行

    errors: list[str] = []
    fetched_days = 0
    empty_streak = 0
    for d in dates:
        try:
            ch = kasasagi.fetch_chapter(ncode, date=d.isoformat())
        except Exception as exc:
            errors.append(f"{d.isoformat()}: {exc}")
            continue
        if not ch.episodes:
            empty_streak += 1
            # 連続7日空なら作品未公開とみなして打ち切り（新規投稿は古い日が空になる）
            if fetched_days == 0 and empty_streak >= 7:
                break
            continue
        db.save_episode_snapshot(
            conn,
            ncode,
            ch.date or d.isoformat(),
            [(e.episode, e.pv, e.unique) for e in ch.episodes],
        )
        fetched_days += 1
        if progress:
            progress(d, len(ch.episodes), sum(e.pv for e in ch.episodes))
    return {
        "ncode": ncode,
        "days_fetched": fetched_days,
        "dates_requested": len(dates),
        "errors": errors,
    }
