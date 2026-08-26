"""単一HTMLアプリエクスポーター。

DBに蓄積した全作品の分析結果を、サーバー不要のSPA風単一HTMLアプリに焼き出す。
Chart.jsはローカルキャッシュ(~/.cache/chartjs/chart.umd.min.js)を内蔵し、
オフラインでも開ける。キャッシュが無い環境ではCDN参照にフォールバックする。

使い方:
    python -m narou_analaize.export_html            # ./narou_report.html
    python -m narou_analaize.export_html report.html
"""

from __future__ import annotations

import datetime
import html as html_mod
import json
import os
import sqlite3
from pathlib import Path

from . import analytics, db

CHARTJS_CACHE = Path(
    os.environ.get("CHARTJS_CACHE", Path.home() / ".cache/chartjs/chart.umd.min.js")
)
CHARTJS_CDN = "https://cdn.jsdelivr.net/npm/chart.js@4.4.1/dist/chart.umd.min.js"
APP_TEMPLATE = Path(__file__).resolve().parent.parent / "web" / "app_template.html"


def _esc(s) -> str:
    return html_mod.escape(str(s if s is not None else ""), quote=True)


def _load_chartjs() -> tuple[str, bool]:
    """(scriptタグ or CDNタグ, 内蔵できたか) を返す。"""
    try:
        js = CHARTJS_CACHE.read_text(encoding="utf-8")
        if "</script" in js.lower():
            # script終端を含む配信物は埋め込めないためCDN参照にする
            return f'<script src="{CHARTJS_CDN}"></script>', False
        return "<script>" + js + "</script>", True
    except OSError:
        return f'<script src="{CHARTJS_CDN}"></script>', False


def build_report_data(conn: sqlite3.Connection) -> dict:
    """全登録作品のサマリー＋各種分析結果をまとめる。"""
    rows = []
    for ncode in db.list_registry(conn):
        novel = db.get_novel(conn, ncode) or {}
        launch = analytics.analyze_launch_profile(conn, ncode)
        gap = analytics.analyze_gp_pv_gap(conn, ncode)
        one_hit = analytics.analyze_one_hit(conn, ncode)
        daily = db.get_daily_series(conn, ncode)
        dropoff = analytics.analyze_dropoff(conn, ncode)
        hour_rec = analytics.recommend_post_hour(conn, ncode)
        fan = analytics.analyze_fan_rate(conn, ncode)

        rows.append(
            {
                "ncode": ncode,
                "title": novel.get("title") or ncode,
                "global_point": novel.get("global_point") or 0,
                "fav": novel.get("fav_novel_cnt") or 0,
                "general_all_no": novel.get("general_all_no"),
                "general_firstup": (novel.get("general_firstup") or "")[:10],
                "general_lastup": (novel.get("general_lastup") or "")[:10],
                "keyword": novel.get("keyword") or "",
                "launch_type": launch.launch_type if launch else None,
                "day1": launch.day1_total_pv if launch else 0,
                "day3": launch.day3_total_pv if launch else 0,
                "growth_ratio": launch.growth_ratio_d3_d1 if launch else None,
                "recent_pv_avg": gap.recent_daily_pv_avg if gap else 0,
                "gap_type": gap.gap_type if gap else None,
                "gp_per_pv": gap.gp_per_pv if gap else None,
                "one_hit_verdict": one_hit.verdict if one_hit else None,
                "decay_ratio": one_hit.decay_ratio if one_hit else None,
                "fan_rate": fan.fan_rate if fan else None,
                "pv_total_estimate": fan.pv_total_estimate if fan else 0,
                "daily": [
                    {"date": r["date"], "pv": r["pv"] or 0, "uq": r["unique_count"] or 0}
                    for r in daily
                ],
                "dropoff": (
                    {
                        "episodes": dropoff.episodes,
                        "retention": dropoff.retention,
                        "mode": dropoff.mode,
                        "days": dropoff.days_aggregated,
                    }
                    if dropoff
                    else None
                ),
                "hour_rec": (
                    {"hours": hour_rec.hours, "avg": hour_rec.avg_pv_by_hour, "best": hour_rec.best_hours}
                    if hour_rec
                    else None
                ),
            }
        )
    rows.sort(key=lambda r: r["growth_ratio"] or 0, reverse=True)
    return {
        "generated_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M"),
        "rows": rows,
    }


def render_html(data: dict, embedded_chartjs: str) -> str:
    """report_data → SPA風単一HTMLアプリ文字列。"""
    template = APP_TEMPLATE.read_text(encoding="utf-8")
    payload = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    return template.replace("__CHARTJS__", embedded_chartjs).replace("__DATA__", payload)


def export_report(conn: sqlite3.Connection, out_path: str | Path) -> Path:
    """DB全体から単一HTMLアプリを生成してパスを返す。"""
    data = build_report_data(conn)
    chartjs_tag, _ = _load_chartjs()
    out = Path(out_path)
    out.write_text(render_html(data, chartjs_tag), encoding="utf-8")
    return out


def main() -> None:
    import argparse

    parser = argparse.ArgumentParser(description="単一HTMLアプリを生成する")
    parser.add_argument("out", nargs="?", default="narou_report.html", help="出力先（デフォルト: ./narou_report.html）")
    args = parser.parse_args()

    conn = db.connect(os.environ.get("NAROU_ANALAIZE_DB"))
    try:
        path = export_report(conn, args.out)
    finally:
        conn.close()
    size_kb = path.stat().st_size / 1024
    print(f"単一HTMLアプリ生成: {path.resolve()}（{size_kb:,.0f} KB）")


if __name__ == "__main__":
    main()
