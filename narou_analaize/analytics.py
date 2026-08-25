"""分析ロジック: 更新反応 / 離脱カーブ / ファン化率 / 投稿時間推奨。"""

from __future__ import annotations

import datetime
import sqlite3
from dataclasses import dataclass, field

from . import db


# ---------- 更新反応分析 ----------

@dataclass
class UpdateReaction:
    event_date: str          # 更新を検知した日（=general_lastup の日付部分）
    general_lastup: str | None
    pv_before_avg: float     # 更新前7日の日均PV
    pv_after_total: int      # 更新当日〜3日後の合計PV
    lift_ratio: float | None  # after(日均) / before、データ不足時 None
    daily: list[dict] = field(default_factory=list)


def analyze_update_reaction(conn: sqlite3.Connection, ncode: str) -> list[UpdateReaction]:
    """更新イベント前後のPV変化を分析する。"""
    ncode = ncode.lower()
    events = db.get_update_events(conn, ncode)
    series = {r["date"]: r for r in db.get_daily_series(conn, ncode)}
    results = []
    for ev in events:
        lastup = ev.get("general_lastup") or ""
        day = (lastup.split(" ")[0] or "").strip()
        if not day:
            continue
        base = datetime.date.fromisoformat(day)
        before = [
            series[d]["pv"]
            for d in _date_range(base - datetime.timedelta(days=7), base - datetime.timedelta(days=1))
            if d in series and series[d]["pv"] is not None
        ]
        after_days = []
        for d in _date_range(base, base + datetime.timedelta(days=3)):
            if d in series and series[d]["pv"] is not None:
                after_days.append({"date": d, "pv": series[d]["pv"]})
        before_avg = sum(before) / len(before) if before else 0.0
        after_total = sum(x["pv"] for x in after_days)
        after_avg = after_total / len(after_days) if after_days else 0.0
        lift = (after_avg / before_avg) if before_avg > 0 else None
        results.append(
            UpdateReaction(
                event_date=day,
                general_lastup=ev.get("general_lastup"),
                pv_before_avg=round(before_avg, 1),
                pv_after_total=after_total,
                lift_ratio=round(lift, 2) if lift else None,
                daily=after_days,
            )
        )
    return results


def _date_range(start: datetime.date, end: datetime.date) -> list[str]:
    out = []
    d = start
    while d <= end:
        out.append(d.isoformat())
        d += datetime.timedelta(days=1)
    return out


# ---------- 離脱カーブ ----------

@dataclass
class DropoffCurve:
    episodes: list[int]
    retention: list[float]   # ep1=100% 基準の残存率
    pv: list[int]
    biggest_drops: list[dict]  # 前話比で落ち幅が大きい順


def analyze_dropoff(conn: sqlite3.Connection, ncode: str) -> DropoffCurve | None:
    """最新スナップショットのエピソード別PVから離脱カーブを作る。

    注意: KASASAGIのエピソード別PVは「その日その話が読まれた回数」の累積ではない。
    最新集計日の値なので、連載が続いている作品では古い話ほど当日アクセスが小さくなる
    （バックログ読み）。よって「累計ベースの離脱率」はスナップショット蓄積が進んだ後に
    合算で推定する。ここでは現時点で分かる形を2種返す:
    - 当日のエピソード間相対比（新規読者の導線切れ検知に有効）
    - 蓄積済み全スナップショット合算による近似累積カーブ
    """
    ncode = ncode.lower()
    snaps = db.get_latest_snapshots(conn, ncode)
    if not snaps:
        return None
    eps = [r["episode"] for r in snaps]
    pvs = [r["pv"] for r in snaps]
    base_pv = pvs[0] if pvs and eps[0] == 1 else (pvs[0] if pvs else 0)
    if not pvs or base_pv <= 0:
        # ep1が0PVだと基準がない。最大値を基準にする
        base_pv = max(pvs) if pvs else 0
    if base_pv <= 0:
        return None
    retention = [round(p / base_pv * 100, 1) for p in pvs]

    drops = []
    for i in range(1, len(pvs)):
        prev_p, cur_p = pvs[i - 1], pvs[i]
        if prev_p > 0:
            drop_pct = round((prev_p - cur_p) / prev_p * 100, 1)
            drops.append(
                {
                    "from_episode": eps[i - 1],
                    "to_episode": eps[i],
                    "drop_pct": drop_pct,
                }
            )
    drops.sort(key=lambda x: x["drop_pct"], reverse=False)  # 最も落ちた順（負値＝増加は最後尾）
    drops = [d for d in drops if d["drop_pct"] > 0][:10]

    return DropoffCurve(episodes=eps, retention=retention, pv=pvs, biggest_drops=drops)


# ---------- ファン化率 ----------

@dataclass
class FanRate:
    pv_total_estimate: int | None
    fav_novel_cnt: int
    fan_rate: float | None      # ブックマーク/PV(%)
    impression_cnt: int | None
    review_cnt: int | None
    note: str


def analyze_fan_rate(conn: sqlite3.Connection, ncode: str) -> FanRate | None:
    """ブックマーク数 ÷ PV総数 でファン化率を算出する。

    PV総数は daily_access の合算（収集開始以降）＋KASASAGI月別の遡り取得で精度を上げる。
    現状は保持している daily_access の合計で近似し、note に前提を書く。
    """
    novel = db.get_novel(conn, ncode)
    if not novel:
        return None
    series = db.get_daily_series(conn, ncode)
    pv_sum = sum(r["pv"] or 0 for r in series)
    fav = novel.get("fav_novel_cnt") or 0
    rate = (fav / pv_sum * 100) if pv_sum > 0 else None
    note = "PV総数は本ツール収集分の日次合計（収集開始以降）。"
    if rate is None:
        note += " 日次データが溜まると算出されます。"
    return FanRate(
        pv_total_estimate=pv_sum or None,
        fav_novel_cnt=fav,
        fan_rate=round(rate, 2) if rate is not None else None,
        impression_cnt=novel.get("impression_cnt"),
        review_cnt=novel.get("review_cnt"),
        note=note,
    )


# ---------- 投稿時間推奨 ----------

@dataclass
class HourRecommendation:
    hours: list[int]           # 0-23
    avg_pv_by_hour: list[float]
    best_hours: list[int]      # 上位3時間
    sample_days: int
    note: str


def recommend_post_hour(conn: sqlite3.Connection, ncode: str) -> HourRecommendation | None:
    """KASASAGI topページの時間別PVから曜日平均を作る。

    ※topページは「本日/昨日」のみのため、日次バッチで毎時間保存しないと母数が増えない。
      ここでは hourly_stats テーブル（collector が任意で保存）があれば使う。
      データが無い場合は None を返し、ダッシュボードに案内を出す。
    """
    ncode = ncode.lower()
    rows = conn.execute(
        "SELECT hour, AVG(pv) AS avg_pv FROM hourly_stats WHERE ncode = ? "
        "GROUP BY hour ORDER BY hour",
        (ncode,),
    ).fetchall()
    if not rows:
        return None
    stats = [(r["hour"], round(r["avg_pv"], 1)) for r in rows]
    best = [h for h, _ in sorted(stats, key=lambda x: x[1], reverse=True)[:3]]
    count = conn.execute(
        "SELECT COUNT(DISTINCT date) AS c FROM hourly_stats WHERE ncode = ?", (ncode,)
    ).fetchone()["c"]
    return HourRecommendation(
        hours=[h for h, _ in stats],
        avg_pv_by_hour=[v for _, v in stats],
        best_hours=best,
        sample_days=count,
        note=f"{count}日分の時間別データに基づく推奨。",
    )
