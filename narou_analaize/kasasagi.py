"""KASASAGI（アクセス解析）のHTMLを取得・パースするモジュール。

ページ構造（2026-08検証済み）:
- /access/chapter/ncode/{ncode}/ : エピソード別。date=YYYY-MM-DD, sort=0..3,
  pv=N（Nページ目、1ページ500話・上限なし）。PVテーブル(単位 PV)とユニークテーブル(単位 人)が同梱。
  ※sort=1(エピソード昇順)推奨。無指定/sort=0は降順。
  ※重要: pv=N を指定すると、PVテーブルは「Nページ目の担当範囲(ep500*(N-1)+1〜500*N)のみ実値」で
  それ以外の行は0埋めダミーになる。ユニークテーブルは常に1ページ目(ep1〜500)のみ実値。
  → 全話分取得するには pv=1,2,3... とループし、各応答から非ゼロ行だけをマージすること。
  JS埋め込みチャートデータは上位3000話打ち切りだが liリスト側は全行返る。
- /access/day/ncode/{ncode}/?month=YYYYMM : 日別。行は「合計/APP/SP/PC」。
  こちらも PV セクション(PV)とユニークセクション(人)が同梱。
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field

import requests

BASE = "https://kasasagi.hinaproject.com/access/{tab}/ncode/{ncode}/"

UA = "narou-analaize/0.1 (local personal analytics tool)"

_REQUEST_INTERVAL_SEC = 2.0
_last_request_at = 0.0


@dataclass
class EpisodePv:
    episode: int
    pv: int
    unique: int | None = None


@dataclass
class ChapterAccess:
    ncode: str
    date: str = ""  # YYYY-MM-DD（KASASAGI集計日）
    episodes: list[EpisodePv] = field(default_factory=list)


@dataclass
class DailyAccess:
    date: str  # YYYY-MM-DD
    pv: int = 0
    app_pv: int | None = None
    sp_pv: int | None = None
    pc_pv: int | None = None
    unique: int | None = None


def _get(url: str) -> str:
    global _last_request_at
    elapsed = time.monotonic() - _last_request_at
    if elapsed < _REQUEST_INTERVAL_SEC:
        time.sleep(_REQUEST_INTERVAL_SEC - elapsed)
    res = requests.get(url, headers={"User-Agent": UA}, timeout=30)
    res.raise_for_status()
    _last_request_at = time.monotonic()
    return res.text


def _normalize(html: str) -> str:
    html = re.sub(r"<script.*?</script>", "", html, flags=re.S)
    text = re.sub(r"<[^>]+>", " ", html)
    text = text.replace("&nbsp;", " ")
    return re.sub(r"\s+", " ", text)


def parse_title(html: str) -> str:
    m = re.search(r"<title>(.*?)アクセス解析", html, re.S)
    return m.group(1).strip() if m else ""


def parse_access_date(html: str) -> str | None:
    m = re.search(r"(\d{4})/(\d{2})/(\d{2})\([^)]+\) のページビュー", html)
    if not m:
        return None
    return "-".join(m.groups())


_EP_ROW = re.compile(r"ep\.(\d+) ([\d,]+) (PV|人)")


def parse_episodes(html: str) -> list[EpisodePv]:
    """chapter ページからエピソード別の PV／ユニークを抽出する。

    同一epがPVテーブルとユニークテーブルに現れるため、単位を見てマージする。
    """
    found: dict[int, EpisodePv] = {}
    for ep, val, unit in _EP_ROW.findall(_normalize(html)):
        ep_i, num = int(ep), int(val.replace(",", ""))
        row = found.setdefault(ep_i, EpisodePv(episode=ep_i, pv=0))
        if unit == "PV":
            row.pv = num
        else:
            row.unique = num
    return [found[k] for k in sorted(found)]


_DAY_ROW = re.compile(
    r"(\d{2})/(\d{2})\([月火水木金土日]\) "
    r"([\d,]+) (PV|人) "
    r"([\d,]+) ([\d,]+) ([\d,]+)"
)


@dataclass
class HourlyAccess:
    hour: int  # 0-23
    pv: int = 0


def parse_hourly(html: str) -> dict[str, list[HourlyAccess]]:
    """topページから「本日」「昨日」の時間別PVを抽出する。

    戻り値: {"YYYY-MM-DD": [HourlyAccess(hour=0..23), ...], ...}
    """
    out: dict[str, list[HourlyAccess]] = {}
    # 「本日 YYYY/MM/DD(曜) のページビュー」をセクション境界に使う
    text = _normalize(html)
    section_re = re.compile(
        r"(?:本日|昨日)\s+(\d{4})/(\d{2})/(\d{2})\([^)]+\) のページビュー"
    )
    matches = list(section_re.finditer(text))
    for idx, m in enumerate(matches):
        date = "-".join(m.groups())
        body_end = matches[idx + 1].start() if idx + 1 < len(matches) else len(text)
        body = text[m.end() : body_end]
        hours: dict[int, HourlyAccess] = {}
        # 「0時 6,428 PV 31 5,112 1,285」形式（合計PV/APP/SP/PC）。ユニーク行は「人」単位
        for h, val, unit in re.findall(r"(\d{1,2})時 ([\d,]+) (PV|人)", body):
            hi = int(h)
            if hi > 23:
                continue
            row = hours.setdefault(hi, HourlyAccess(hour=hi))
            if unit == "PV":
                row.pv = int(val.replace(",", ""))
        out[date] = [hours[k] for k in sorted(hours)]
    return out


def fetch_hourly(ncode: str) -> dict[str, list[HourlyAccess]]:
    """topページ（本日/昨日）の時間別PVを取得する。"""
    html = _get(BASE.format(tab="top", ncode=ncode))
    return parse_hourly(html)


def parse_daily(html: str, year: int, month: int) -> list[DailyAccess]:
    """day ページから月内の日別行を抽出する。

    各日は PV 行（合計/APP/SP/PC）とユニーク行（合計/APP/SP/PC）が1回ずつ現れる。
    """
    by_date: dict[str, DailyAccess] = {}
    for mm, dd, total, unit, dev1, dev2, dev3 in _DAY_ROW.findall(_normalize(html)):
        date = f"{year:04d}-{int(mm):02d}-{int(dd):02d}"
        row = by_date.setdefault(date, DailyAccess(date=date))
        nums = [int(x.replace(",", "")) for x in (total, dev1, dev2, dev3)]
        if unit == "PV":
            row.pv, row.app_pv, row.sp_pv, row.pc_pv = nums
        else:
            row.unique = nums[0]
    return [by_date[d] for d in sorted(by_date)]


def fetch_chapter(ncode: str, date: str | None = None, max_pages: int | None = None) -> ChapterAccess:
    """エピソード別アクセスを取得する。date は 'YYYY-MM-DD'。

    KASASAGIは1ページ500話で、pv=N パラメータ（N=2ページ目以降）でページングする。
    pv=N 応答では Nページ目の担当範囲のみ実値で、他行は0埋めダミーのため
    非ゼロ行だけをマージする（真の0は「行なし」として扱い、集計時に0補完する）。
    ユニークテーブルは常に1ページ目分しか実値が来ない。
    max_pages=None の場合は空ページまで自動的に全ページ取得する。
    """
    query = "?sort=1"  # エピソード昇順固定（無指定は降順のため）
    if date:
        query += f"&date={date}"
    merged: dict[int, EpisodePv] = {}
    seen_pv: set[int] = set()
    access_date: str | None = None
    page = 1
    while True:
        if max_pages is not None and page > max_pages:
            break
        url = BASE.format(tab="chapter", ncode=ncode) + query
        if page > 1:
            url += f"&pv={page}"
        html = _get(url)
        if access_date is None:
            access_date = parse_access_date(html)
        eps = parse_episodes(html)
        if not eps:
            break
        for ep in eps:
            prev = merged.get(ep.episode)
            if ep.pv > 0:
                # PVはこのページ担当範囲の実値。UQが未設定なら補完
                if prev is None:
                    merged[ep.episode] = ep
                else:
                    prev.pv = ep.pv
                    if ep.unique and not prev.unique:
                        prev.unique = ep.unique
            elif ep.unique and prev is None:
                # PV=0・UQのみの行（当日アクセスなし。1ページ目範囲内のみ実値）
                merged[ep.episode] = ep
        new_eps = [ep for ep in eps if ep.pv > 0 and ep.episode not in seen_pv]
        seen_pv.update(ep.episode for ep in eps if ep.pv > 0)
        if not new_eps:
            break  # 新規PV行がなければ最終ページ
        page += 1
    return ChapterAccess(
        ncode=ncode,
        date=access_date or date or "",
        episodes=[merged[k] for k in sorted(merged)],
    )


def fetch_daily_month(ncode: str, year: int, month: int) -> list[DailyAccess]:
    """指定月の日別アクセス（合計/APP/SP/PC＋ユニーク）を取得する。"""
    url = BASE.format(tab="day", ncode=ncode) + f"?month={year}{month:02d}"
    html = _get(url)
    return parse_daily(html, year, month)
