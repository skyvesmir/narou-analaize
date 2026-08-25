"""PoC: KASASAGI のエピソード別アクセス解析が取得できるか検証する。

使い方:
    python poc/kasasagi_poc.py <ncode> [YYYY-MM-DD]

例:
    python poc/kasasagi_poc.py n2267be
"""

import json
import re
import sys
import time
import urllib.request

BASE = "https://kasasagi.hinaproject.com/access/{tab}/ncode/{ncode}/"
UA = "narou-analaize-poc/0.1 (personal analytics research)"


def fetch(url: str) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=30) as res:
        return res.read().decode("utf-8")


def strip_tags(html: str) -> str:
    html = re.sub(r"<script.*?</script>", "", html, flags=re.S)
    return re.sub(r"<[^>]+>", "", html)


def parse_title(html: str) -> str:
    m = re.search(r"<title>(.*?)</title>", html, re.S)
    return m.group(1).strip() if m else ""


def parse_episodes(html: str) -> dict:
    """chapter ページから ep番号 -> PV の対応を抽出する。"""
    text = strip_tags(html)
    pairs = re.findall(r"ep\.(\d+)\s*([\d,]+)\s*(?:PV|&nbsp;PV)", text)
    return {int(ep): int(pv.replace(",", "")) for ep, pv in pairs}


def parse_monthly_days(html: str, year: int, month: int) -> list[dict]:
    """day ページから 月内の日別 合計PV を抽出する。

    行形式（タグ除去後）: "08/01(土)\\n37,365&nbsp;人\\n400\\n25,542\\n11,423"
    → 合計/APP/SP/PC の順。最初の数値が合計PV。
    """
    text = strip_tags(html)
    rows = re.findall(
        r"(\d{2})/(\d{2})\([月火水木金土日]\)\s*([\d,]+)\s*(?:&nbsp;)?人",
        text,
    )
    out = []
    for m, d, pv in rows:
        date = f"{year:04d}-{month:02d}-{int(d):02d}"
        out.append({"date": date, "pv": int(pv.replace(",", ""))})
    return out


def main() -> None:
    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(1)
    ncode = sys.argv[1]
    result = {"ncode": ncode}

    top_html = fetch(BASE.format(tab="top", ncode=ncode))
    result["title"] = parse_title(top_html)
    time.sleep(2)

    chapter_html = fetch(BASE.format(tab="chapter", ncode=ncode))
    episodes = parse_episodes(chapter_html)
    result["episode_count_parsed"] = len(episodes)
    eps = sorted(episodes.items(), reverse=True)[:10] if episodes else []
    result["episodes_head_desc"] = [{"episode": ep, "pv": pv} for ep, pv in eps]
    time.sleep(2)

    day_html = fetch(BASE.format(tab="day", ncode=ncode))
    days = parse_monthly_days(day_html, 2026, 8)
    result["daily_rows_parsed"] = len(days)
    result["daily_head"] = days[:5]

    ok = bool(episodes) and bool(days)
    result["verdict"] = (
        "OK: エピソード別PV・日別PVともにHTMLから構造化取得可能"
        if ok
        else "NG: パース失敗。HTML構造の再調査が必要"
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
