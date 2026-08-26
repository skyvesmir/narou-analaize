"""単一HTMLレポートエクスポーター。

DBに蓄積した全作品の分析結果を、サーバー不要の自己完結HTML 1枚に焼き出す。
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


_CSS = """
:root { --accent:#0a7d4f; --bg:#f6f8f7; --card:#fff; --line:#e3e8e5; }
* { box-sizing:border-box; }
body { margin:0; font-family:"Hiragino Sans","Noto Sans JP",sans-serif; background:var(--bg); color:#1c2420; }
header { background:var(--accent); color:#fff; padding:16px 28px; }
header h1 { margin:0; font-size:19px; }
header p { margin:4px 0 0; font-size:12px; opacity:.85; }
main { max-width:1200px; margin:20px auto; padding:0 16px; }
.card { background:var(--card); border:1px solid var(--line); border-radius:10px; padding:18px 20px; margin-bottom:16px; }
.card h2 { margin:0 0 10px; font-size:16px; }
.muted { color:#67756e; font-size:13px; }
table { border-collapse:collapse; width:100%; margin-top:6px; }
th, td { text-align:left; padding:5px 10px; border-bottom:1px solid var(--line); font-size:13px; }
th { background:#eef4f0; position:sticky; top:0; }
.num { text-align:right; font-variant-numeric:tabular-nums; }
.badge { display:inline-block; border-radius:5px; padding:2px 8px; font-size:12px; white-space:nowrap; }
.hot { background:#fdeeee; color:#b3423a; } .cool { background:#eaf3fd; color:#2a6db0; }
.ok { background:#e8f5ee; color:#0a7d4f; } .warm { background:#fdf3e7; color:#9c6f1f; }
.dead { background:#f1ecec; color:#6b5555; }
.charts { display:grid; grid-template-columns:1fr 1fr; gap:16px; }
@media (max-width:900px){ .charts{ grid-template-columns:1fr; } }
canvas { max-width:100%; }
details > summary { cursor:pointer; font-weight:700; padding:6px 0; list-style:none; }
details > summary::before { content:"▸ "; }
details[open] > summary::before { content:"▾ "; }
.novel-block { border-left:4px solid var(--accent); padding-left:14px; margin:14px 0; }
footer { text-align:center; color:#8a978f; font-size:12px; margin:30px 0; }
"""

_SUMMARY_TMPL = """
<div class="charts">
 <div class="card"><h2>誕生初速（初日PV × day3/day1倍率）</h2><canvas id="chart-launch" height="200"></canvas></div>
 <div class="card"><h2>GP × 直近日均PV</h2><canvas id="chart-gap" height="200"></canvas></div>
</div>
"""


def render_html(data: dict, embedded_chartjs: str) -> str:
    """report_data → 自己完結HTML文字列。"""
    e = _esc
    rows = data["rows"]

    def badge_launch(r) -> str:
        t = r["launch_type"]
        if not t or t == "データ不足":
            return '<span class="muted">—</span>'
        if t == "爆発型":
            return f'<span class="badge hot">🔥 爆発型 ({r["growth_ratio"]}倍)</span>'
        return f'<span class="badge cool">🌱 {e(t)}</span>'

    def badge_onehit(r) -> str:
        v = r["one_hit_verdict"]
        if not v:
            return '<span class="muted">—</span>'
        cls = "dead" if "一発屋" in v else ("ok" if "持続型" in v else ("warm" if "減衰" in v else ""))
        mark = "💀" if "一発屋" in v else ("✓" if "持続型" in v else ("📉" if "減衰" in v else ""))
        return f'<span class="badge {cls}">{mark} {e(v)}</span>'

    trs = []
    for i, r in enumerate(rows):
        gap_badge = (
            f'<span style="color:#b3423a;font-weight:700">{e(r["gap_type"])}</span>'
            if r["gap_type"] and "無言" in r["gap_type"]
            else e(r["gap_type"] or "—")
        )
        trs.append(
            f'<tr><td>{i + 1}</td>'
            f'<td><a href="#n{e(r["ncode"])}">{e(r["title"])}</a></td>'
            f'<td class="num">{r["global_point"]:,}</td><td class="num">{r["fav"]:,}</td>'
            f"<td>{badge_launch(r)}</td>"
            f'<td class="num">{r["day1"]:,}</td><td class="num">{r["growth_ratio"] if r["growth_ratio"] is not None else "—"}×</td>'
            f'<td class="num">{int(r["recent_pv_avg"]):,}</td>'
            f"<td>{gap_badge}</td>"
            f"<td>{badge_onehit(r)}</td></tr>"
        )

    novel_blocks = []
    for r in rows:
        has_daily = any(d["pv"] for d in r["daily"])
        charts = ""
        if has_daily:
            charts += '<div class="card"><h2>日別PV</h2><canvas id="daily-{nc}"></canvas></div>'.format(nc=e(r["ncode"]))
        if r["dropoff"]:
            charts += (
                '<div class="card"><h2>離脱カーブ（累積 {mode}・{days}日分）</h2>'
                '<canvas id="drop-{nc}"></canvas></div>'
            ).format(nc=e(r["ncode"]), mode=e(r["dropoff"]["mode"]), days=r["dropoff"]["days"])
        meta = []
        if r["general_firstup"]:
            meta.append(f'公開 {e(r["general_firstup"])}')
        if r["general_lastup"]:
            meta.append(f'最終掲載 {e(r["general_lastup"])}')
        if r["fan_rate"] is not None:
            meta.append(f'ファン化率 {r["fan_rate"]}%')
        if r["keyword"]:
            meta.append(e(r["keyword"]))
        novel_blocks.append(
            f'<div class="novel-block" id="n{e(r["ncode"])}">'
            f"<h2>{e(r['title'])} <span class='muted'>{e(r['ncode'].upper())}</span></h2>"
            f'<p class="muted">{" ／ ".join(meta)}</p>'
            f"{charts}</div>"
        )

    payload = json.dumps(rows, ensure_ascii=False).replace("</", "<\\/")

    return f"""<!DOCTYPE html>
<html lang="ja">
<head>
<meta charset="utf-8">
<title>なろうアクセス解析レポート</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>{_CSS}</style>
</head>
<body>
<header>
  <h1>📊 なろうアクセス解析レポート（単一HTML版）</h1>
  <p>生成日時 {e(data["generated_at"])} ／ 対象 {len(rows)} 作品 — サーバー不要・このファイル1枚で完結</p>
</header>
<main>

<div class="card">
  <h2>全作品サマリー（成長倍率降順）</h2>
  <table>
    <tr><th>#</th><th>タイトル</th><th class="num">総合Pt</th><th class="num">BM</th><th>誕生タイプ</th><th class="num">初日PV</th><th class="num">成長倍率</th><th class="num">直近日均PV</th><th>GP-PV乖離</th><th>推移判定</th></tr>
    {''.join(trs)}
  </table>
</div>

{_SUMMARY_TMPL}

<h2 style="margin-left:4px">作品別詳細</h2>
{''.join(novel_blocks)}

<footer>narou-analaize 単一HTMLレポート — データは生成日時時点のスナップショット</footer>

{embedded_chartjs}
<script>
const ROWS = {payload};
const byId = id => document.getElementById(id);
if (!byId('chart-launch')) {{
  // Chart.jsが読み込めない環境向けの最低限フォールバック
}}

function mkScatter(canvasId, mapFn, xLog, yLog, xLabel, yLabel, tipFn) {{
  const el = byId(canvasId);
  if (!el || typeof Chart === 'undefined') return;
  new Chart(el, {{
    type: 'scatter',
    data: {{ datasets: [{{ label: '作品',
      data: ROWS.map(mapFn),
      backgroundColor: ROWS.map(mapFn).map(d => d.c || '#0a7d4f'),
      pointRadius: 7 }}] }},
    options: {{
      plugins: {{ legend: {{ display: false }}, tooltip: {{ callbacks: {{ label: tipFn }} }} }},
      scales: {{
        x: Object.assign({{ type: 'logarithmic', title: {{ display: true, text: xLabel }} }}, xLog ? {{}} : {{ type: 'linear' }}),
        y: Object.assign({{ title: {{ display: true, text: yLabel }}, beginAtZero: !yLog }}, yLog ? {{ type: 'logarithmic' }} : {{}})
      }}
    }}
  }});
}}

// ツールチップ用にタイトルラベルを持たせる
function withLabel(fn) {{
  return r => {{
    const d = fn(r);
    d.label = r.title;
    return d;
  }};
}}

mkScatter('chart-launch',
  withLabel(r => ({{ x: Math.max(r.day1, 1), y: Math.max(r.growth_ratio || 0.01, 0.01), c: r.launch_type === '爆発型' ? '#b3423a' : '#4c86c6' }})),
  true, false, '公開初日PV（対数）', 'day3/day1 倍率',
  c => `${{c.raw.label}}: 初日${{c.raw.x.toLocaleString()}}PV → ${{c.raw.y}}倍`);

mkScatter('chart-gap',
  withLabel(r => ({{ x: Math.max(r.recent_pv_avg, 1), y: Math.max(r.global_point, 1), c: (r.gap_type||'').includes('無言') ? '#d9822b' : '#0a7d4f' }})),
  true, true, '直近日均PV（対数）', '総合評価GP（対数）',
  c => `${{c.raw.label}}: 日均${{Math.round(c.raw.x).toLocaleString()}} / GP ${{Math.round(c.raw.y).toLocaleString()}}`);

ROWS.forEach(r => {{
  const nc = r.ncode;
  if ((r.daily||[]).some(d => d.pv) && byId('daily-' + nc)) {{
    new Chart(byId('daily-' + nc), {{
      type: 'line',
      data: {{
        labels: r.daily.map(d => d.date.slice(5)),
        datasets: [
          {{ label: 'PV', data: r.daily.map(d => d.pv), borderColor:'#0a7d4f', tension:.25, pointRadius:0 }},
          {{ label: 'ユニーク', data: r.daily.map(d => d.uq), borderColor:'#4c86c6', tension:.25, pointRadius:0, borderDash:[5,3] }},
        ]
      }},
      options: {{ plugins:{{ legend:{{position:'bottom'}} }}, scales:{{ y:{{ beginAtZero:true }} }}, interaction:{{ mode:'index', intersect:false }} }}
    }});
  }}
  const dr = r.dropoff;
  if (dr && dr.episodes && dr.episodes.length && byId('drop-' + nc)) {{
    new Chart(byId('drop-' + nc), {{
      type: 'line',
      data: {{
        labels: dr.episodes.map(x => x),
        datasets: [{{ label: '残存率%', data: dr.retention, borderColor:'#0a7d4f',
                      backgroundColor:'rgba(10,125,79,.12)', fill:true, pointRadius:0, borderWidth:2, tension:.25 }}]
      }},
      options: {{
        plugins:{{ legend:{{display:false}}, tooltip:{{ callbacks:{{ title: items => 'ep' + items[0].label }} }} }},
        scales:{{ y:{{ beginAtZero:true }}, x:{{ ticks:{{ maxTicksLimit:20 }} }} }}
      }}
    }});
  }}
}});
</script>
</body>
</html>
"""


def export_report(conn: sqlite3.Connection, out_path: str | Path) -> Path:
    """DB全体から単一HTMLレポートを生成してパスを返す。"""
    data = build_report_data(conn)
    chartjs_tag, _ = _load_chartjs()
    out = Path(out_path)
    out.write_text(render_html(data, chartjs_tag), encoding="utf-8")
    return out


def main() -> None:
    import argparse

    parser = argparse.ArgumentParser(description="単一HTMLレポートを生成する")
    parser.add_argument("out", nargs="?", default="narou_report.html", help="出力先（デフォルト: ./narou_report.html）")
    args = parser.parse_args()

    conn = db.connect(os.environ.get("NAROU_ANALAIZE_DB"))
    try:
        path = export_report(conn, args.out)
    finally:
        conn.close()
    size_kb = path.stat().st_size / 1024
    print(f"レポート生成: {path.resolve()}（{size_kb:,.0f} KB）")


if __name__ == "__main__":
    main()
