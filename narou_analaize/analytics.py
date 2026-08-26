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
    retention: list[float]   # 先頭話=100% 基準の残存率
    pv: list[int]            # 合算PV（mode=cumulative）または当日PV（mode=daily）
    biggest_drops: list[dict]  # 前話比で落ち幅が大きい順
    mode: str                # "cumulative"(複数日合算) or "daily"(単日)
    days_aggregated: int     # 合算したアクセス日数


def analyze_dropoff(conn: sqlite3.Connection, ncode: str) -> DropoffCurve | None:
    """エピソード別PVから離脱カーブを作る。

    蓄積された複数日分のスナップショットがあれば全日分を合算した
    累積ベースのカーブ（backfill併用で真の離脱率に近づく）を返す。
    データが1日分のみなら当日アクセスの相対比（daily モード）になる。
    """
    ncode = ncode.lower()
    history = db.get_episode_history(conn, ncode)
    if not history:
        return None

    # エピソードごとに全アクセス日分を合算
    cum: dict[int, int] = {}
    uni: dict[int, int] = {}
    dates: set[str] = set()
    latest_date_rows: dict[int, dict] = {}  # dailyフォールバック用
    for r in history:
        dates.add(r["snapshot_date"])
        ep = r["episode"]
        cum[ep] = cum.get(ep, 0) + (r["pv"] or 0)
        uni[ep] = uni.get(ep, 0) + (r["unique_count"] or 0)

    eps = sorted(cum)
    if not eps:
        return None
    values = [cum[ep] for ep in eps]

    # 基準値: ep1（なければ最大値）。両方ゼロならユニーク合算で代用
    base_idx = eps.index(1) if 1 in eps else 0
    base_pv = values[base_idx] if values else 0
    if base_pv <= 0:
        base_pv = max(values) if values else 0
    if base_pv <= 0:
        base_pv = max(uni.values()) if uni else 0
        values = [uni[ep] for ep in eps]
    if base_pv <= 0:
        return None

    retention = [round(v / base_pv * 100, 1) for v in values]

    drops = []
    for i in range(1, len(values)):
        prev_p, cur_p = values[i - 1], values[i]
        if prev_p > 0:
            drop_pct = round((prev_p - cur_p) / prev_p * 100, 1)
            if drop_pct > 0:
                drops.append({"from_episode": eps[i - 1], "to_episode": eps[i], "drop_pct": drop_pct})
    drops.sort(key=lambda x: x["drop_pct"], reverse=True)
    drops = drops[:10]

    return DropoffCurve(
        episodes=eps,
        retention=retention,
        pv=values,
        biggest_drops=drops,
        mode="cumulative" if len(dates) > 1 else "daily",
        days_aggregated=len(dates),
    )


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

# ---------- 誕生初速タイプ判定 ----------

@dataclass
class LaunchProfile:
    ncode: str
    title: str | None
    firstup: str | None
    day1_total_pv: int          # 公開初日の全話合算PV
    day3_total_pv: int          # 3日目の合算PV
    day7_total_pv: int          # 7日目の合算PV（欠損時 None）
    growth_ratio_d3_d1: float   # day3/day1（爆発型の判定指標）
    launch_type: str            # "爆発型" / "地味スタート型" / "データ不足"
    note: str


def analyze_launch_profile(conn: sqlite3.Connection, ncode: str) -> LaunchProfile | None:
    """公開直後の日次PVから誕生初速を判定する。

    backfillで蓄積した episode_snapshots を日別に合算し、
    day1→day3 の伸び率で「爆発型 / 地味スタート型」に分類する。
    """
    ncode = ncode.lower()
    novel = db.get_novel(conn, ncode)
    if not novel or not novel.get("general_firstup"):
        return None
    first_date = datetime.date.fromisoformat(novel["general_firstup"][:10])

    rows = conn.execute(
        "SELECT snapshot_date, SUM(pv) AS total FROM episode_snapshots "
        "WHERE ncode = ? GROUP BY snapshot_date ORDER BY snapshot_date",
        (ncode,),
    ).fetchall()
    daily = {r["snapshot_date"]: r["total"] or 0 for r in rows}

    def at(offset: int) -> int | None:
        d = (first_date + datetime.timedelta(days=offset)).isoformat()
        return daily.get(d)

    day1, day3 = at(0), at(2)
    day7 = at(6)
    if day1 is None or day3 is None:
        return LaunchProfile(
            ncode=ncode, title=novel.get("title"), firstup=novel.get("general_firstup"),
            day1_total_pv=day1 or 0, day3_total_pv=day3 or 0, day7_total_pv=day7,
            growth_ratio_d3_d1=0.0, launch_type="データ不足",
            note="公開直後のスナップショットが足りません（backfill併用推奨）。",
        )

    ratio = day3 / day1 if day1 > 0 else 0.0
    if ratio >= 10:
        ltype, note = "爆発型", f"3日で{ratio:.0f}倍。ランキング流入か一括投稿の波に乗った形。"
    else:
        ltype, note = "地味スタート型", f"3日で{ratio:.1f}倍。初期は静かでも継続投稿で成長するタイプ。"

    return LaunchProfile(
        ncode=ncode, title=novel.get("title"), firstup=novel.get("general_firstup"),
        day1_total_pv=day1, day3_total_pv=day3, day7_total_pv=day7,
        growth_ratio_d3_d1=round(ratio, 2), launch_type=ltype, note=note,
    )


# ---------- GP-PV乖離分析 ----------

@dataclass
class GpPvGap:
    ncode: str
    title: str | None
    global_point: int | None
    recent_daily_pv_avg: float   # 直近N日の日均PV（episode_snapshots合算）
    gp_per_pv: float             # GP÷日均PV（小さいほど「読まれてるのに評価されない」）
    gap_type: str                # "読まれてるのに低GP" / "高GPだが停滞" / "均衡" / "データ不足"
    sample_days: int


def analyze_gp_pv_gap(conn: sqlite3.Connection, ncode: str, recent_days: int = 5) -> GpPvGap | None:
    """GPと直近日次PVの乖離を測定する。

    稀代の悪女型（大量PVなのにGP低い＝無言読者層）と、
    交換日記型（ブクマだけ残ってPV死んだ＝一発屋）を検出するための指標。
    """
    ncode = ncode.lower()
    novel = db.get_novel(conn, ncode)
    if not novel:
        return None

    rows = conn.execute(
        "SELECT snapshot_date, SUM(pv) AS total FROM episode_snapshots "
        "WHERE ncode = ? AND snapshot_date >= ? GROUP BY snapshot_date ORDER BY snapshot_date DESC LIMIT ?",
        (ncode, (datetime.date.today() - datetime.timedelta(days=14)).isoformat(), recent_days),
    ).fetchall()
    if not rows:
        return None
    totals = [r["total"] or 0 for r in rows]
    avg_pv = sum(totals) / len(totals) if totals else 0.0

    gp = novel.get("global_point") or 0
    gp_per_pv = gp / avg_pv if avg_pv > 0 else 0.0

    if avg_pv <= 0:
        gap_type = "データ不足"
    elif avg_pv >= 10000 and gp < 100000:
        gap_type = "読まれてるのに低GP（無言読者層）"
    elif gp >= 100000 and avg_pv < 1000:
        gap_type = "高GPだが現在は停滞"
    else:
        gap_type = "均衡"

    return GpPvGap(
        ncode=ncode, title=novel.get("title"),
        global_point=gp, recent_daily_pv_avg=round(avg_pv, 1),
        gp_per_pv=round(gp_per_pv, 2), gap_type=gap_type,
        sample_days=len(totals),
    )


# ---------- 一発屋判定 ----------

@dataclass
class OneHitProfile:
    ncode: str
    title: str | None
    peak_day: str           # 最大PV日
    peak_pv: int
    latest_day: str
    latest_pv: int
    decay_ratio: float      # 最新/ピーク（0.05以下なら一発屋）
    verdict: str            # "一発屋" / "持続型" / "データ不足"


def analyze_one_hit(conn: sqlite3.Connection, ncode: str) -> OneHitProfile | None:
    """日次PVの時系列から「バズった後に失速したか」を判定する。

    交換日記型の検出用：ピーク日から最新日の減衰率で分類する。
    """
    ncode = ncode.lower()
    rows = conn.execute(
        "SELECT snapshot_date, SUM(pv) AS total FROM episode_snapshots "
        "WHERE ncode = ? GROUP BY snapshot_date ORDER BY snapshot_date",
        (ncode,),
    ).fetchall()
    if len(rows) < 4:
        return None
    peak_row = max(rows, key=lambda r: r["total"] or 0)
    latest_row = rows[-1]
    peak_pv = peak_row["total"] or 0
    latest_pv = latest_row["total"] or 0
    decay = latest_pv / peak_pv if peak_pv > 0 else 0.0

    if latest_pv <= 0:
        verdict = "データ不足"
    elif decay <= 0.05:
        verdict = "一発屋（ピークの5%以下まで失速）"
    elif decay <= 0.3:
        verdict = "減衰気味"
    else:
        verdict = "持続型"
    return OneHitProfile(
        ncode=ncode, title=db.get_novel(conn, ncode).get("title") if db.get_novel(conn, ncode) else None,
        peak_day=peak_row["snapshot_date"], peak_pv=peak_pv,
        latest_day=latest_row["snapshot_date"], latest_pv=latest_pv,
        decay_ratio=round(decay, 4), verdict=verdict,
    )

