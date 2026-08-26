"""ローカルダッシュボードサーバー。

起動:
    uvicorn narou_analaize.server:app --port 8310
または:
    python -m narou_analaize.server
"""

from __future__ import annotations

import datetime
import os
from dataclasses import asdict, is_dataclass
from pathlib import Path

from fastapi import FastAPI, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from . import analytics, collector, db, export_html, narou_api


def _jsonable(obj):
    """dataclassをテンプレートのtojsonフィルタに渡せる形へ変換する。"""
    if is_dataclass(obj) and not isinstance(obj, type):
        return asdict(obj)
    return obj

TEMPLATES_DIR = Path(__file__).resolve().parent.parent / "web" / "templates"
templates = Jinja2Templates(directory=str(TEMPLATES_DIR))

app = FastAPI(title="narou-analaize", docs_url=None, redoc_url=None)


def get_conn():
    return db.connect(os.environ.get("NAROU_ANALAIZE_DB"))


@app.get("/", response_class=HTMLResponse)
def index(request: Request):
    conn = get_conn()
    try:
        ncodes = db.list_registry(conn)
        cards = []
        for ncode in ncodes:
            novel = db.get_novel(conn, ncode) or {}
            series = db.get_daily_series(conn, ncode)
            pv_total = sum(r["pv"] or 0 for r in series)
            launch = analytics.analyze_launch_profile(conn, ncode)
            one_hit = analytics.analyze_one_hit(conn, ncode)
            cards.append(
                {
                    "ncode": ncode,
                    "title": novel.get("title") or ncode,
                    "fav_novel_cnt": novel.get("fav_novel_cnt"),
                    "global_point": novel.get("global_point"),
                    "general_lastup": novel.get("general_lastup"),
                    "pv_total_collected": pv_total,
                    "launch_type": launch.launch_type if launch else None,
                    "growth_ratio": launch.growth_ratio_d3_d1 if launch else None,
                    "one_hit_verdict": one_hit.verdict if one_hit else None,
                }
            )
        return templates.TemplateResponse(
            request,
            "index.html",
            {"cards": cards},
        )
    finally:
        conn.close()


@app.post("/register")
def register(ncode: str = Form(...), memo: str = Form("")):
    ncode = ncode.strip().lower()
    if not ncode.startswith("n"):
        ncode = "n" + ncode
    conn = get_conn()
    try:
        if db.add_to_registry(conn, ncode, memo):
            # 登録直後に初回収集（メタデータだけでも入れる）
            report = collector.CollectReport()
            collector.collect_novel(conn, ncode, report)
    finally:
        conn.close()
    return RedirectResponse(f"/novel/{ncode}", status_code=303)


@app.post("/unregister/{ncode}")
def unregister(ncode: str):
    conn = get_conn()
    try:
        db.remove_from_registry(conn, ncode)
    finally:
        conn.close()
    return RedirectResponse("/", status_code=303)


@app.get("/novel/{ncode}", response_class=HTMLResponse)
def novel_page(request: Request, ncode: str):
    conn = get_conn()
    try:
        novel = db.get_novel(conn, ncode) or {}
        daily = db.get_daily_series(conn, ncode)
        snaps = db.get_latest_snapshots(conn, ncode)

        dropoff = analytics.analyze_dropoff(conn, ncode)
        reactions = analytics.analyze_update_reaction(conn, ncode)
        fan = analytics.analyze_fan_rate(conn, ncode)
        hour_rec = analytics.recommend_post_hour(conn, ncode)
        launch = analytics.analyze_launch_profile(conn, ncode)
        gap = analytics.analyze_gp_pv_gap(conn, ncode)
        one_hit = analytics.analyze_one_hit(conn, ncode)

        ctx = {
            "ncode": ncode.lower(),
            "novel": novel,
            "daily": daily,
            "snap_date": snaps[0]["snapshot_date"] if snaps else None,
            "dropoff": _jsonable(dropoff),
            "reactions": [_jsonable(r) for r in reactions],
            "fan": _jsonable(fan),
            "hour_rec": _jsonable(hour_rec),
            "launch": _jsonable(launch),
            "gap": _jsonable(gap),
            "one_hit": _jsonable(one_hit),
            "update_events": db.get_update_events(conn, ncode),
        }
        return templates.TemplateResponse(request, "novel.html", ctx)
    finally:
        conn.close()


@app.get("/compare", response_class=HTMLResponse)
def compare_page(request: Request):
    """登録作品を横断比較するダッシュボード。"""
    conn = get_conn()
    try:
        rows = []
        for ncode in db.list_registry(conn):
            novel = db.get_novel(conn, ncode) or {}
            launch = analytics.analyze_launch_profile(conn, ncode)
            gap = analytics.analyze_gp_pv_gap(conn, ncode)
            one_hit = analytics.analyze_one_hit(conn, ncode)
            if not (launch or gap or one_hit):
                continue
            rows.append(
                {
                    "ncode": ncode,
                    "title": novel.get("title") or ncode,
                    "global_point": novel.get("global_point") or 0,
                    "fav": novel.get("fav_novel_cnt") or 0,
                    "launch_type": launch.launch_type if launch else "—",
                    "day1": launch.day1_total_pv if launch else 0,
                    "day3": launch.day3_total_pv if launch else 0,
                    "growth_ratio": launch.growth_ratio_d3_d1 if launch else None,
                    "recent_pv_avg": gap.recent_daily_pv_avg if gap else 0,
                    "gap_type": gap.gap_type if gap else "—",
                    "one_hit_verdict": one_hit.verdict if one_hit else "—",
                    "decay_ratio": one_hit.decay_ratio if one_hit else None,
                }
            )
        # 爆発型を先頭に（成長倍率降順）
        rows.sort(key=lambda r: r["growth_ratio"] or 0, reverse=True)
        return templates.TemplateResponse(request, "compare.html", {"rows": rows})
    finally:
        conn.close()


@app.post("/collect")
def collect():
    conn = get_conn()
    try:
        report = collector.collect_all(conn)
    finally:
        conn.close()
    # 結果表示は簡易にトップへ戻す
    return RedirectResponse("/", status_code=303)


@app.post("/novel/{ncode}/backfill")
def backfill_route(request: Request, ncode: str, days: int = Form(30)):
    days = max(1, min(days, 400))  # 上限400日（KASASAGI集計開始2014-07まで遡行可）
    conn = get_conn()
    try:
        result = collector.backfill(conn, ncode, days)
    finally:
        conn.close()
    # 簡易のため詳細はログへ。ユーザーには作品ページで結果を見てもらう
    return RedirectResponse(f"/novel/{ncode}", status_code=303)


@app.get("/export")
def export_report_page():
    """単一HTMLレポートを生成してダウンロードさせる。"""
    conn = get_conn()
    try:
        data = export_html.build_report_data(conn)
        chartjs_tag, _ = export_html._load_chartjs()
        html = export_html.render_html(data, chartjs_tag)
    finally:
        conn.close()
    filename = f"narou_report_{datetime.date.today().isoformat()}.html"
    return HTMLResponse(
        content=html,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@app.get("/api/novel/{ncode}")
def api_novel(ncode: str):
    conn = get_conn()
    try:
        return {
            "novel": db.get_novel(conn, ncode),
            "daily": db.get_daily_series(conn, ncode),
            "episodes": db.get_latest_snapshots(conn, ncode),
            "update_events": db.get_update_events(conn, ncode),
            "launch": _jsonable(analytics.analyze_launch_profile(conn, ncode)),
            "gp_pv_gap": _jsonable(analytics.analyze_gp_pv_gap(conn, ncode)),
            "one_hit": _jsonable(analytics.analyze_one_hit(conn, ncode)),
        }
    finally:
        conn.close()


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="127.0.0.1", port=int(os.environ.get("PORT", "8310")))
