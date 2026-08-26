"""小説家になろう 公式APIクライアント（小説API・ランキングAPI）。"""

from __future__ import annotations

import datetime
import time
from typing import Any

import requests

NOVEL_API = "https://api.syosetu.com/novelapi/api/"
RANK_API = "https://api.syosetu.com/rank/rankget/"

UA = "narou-analaize/0.1 (local personal analytics tool)"

# ofパラメータ用: 取得する項目（短縮名）
NOVEL_FIELDS = (
    "t-n-uid-w-s-biggenre-g-k-gf-gl-nt-e-ga-l-i"
    "-gp-dp-wp-mp-qp-yp-fn-ir-ibl-igl-iz-it-ite-pk-r"
)


def _get(url: str, params: dict[str, Any], *, retries: int = 3) -> list | dict:
    last_exc: Exception | None = None
    for attempt in range(retries):
        try:
            res = requests.get(
                url,
                params=params,
                headers={"User-Agent": UA},
                timeout=30,
            )
            if res.status_code == 429:
                time.sleep(2 ** (attempt + 1))
                continue
            res.raise_for_status()
            text = res.text
            if text.startswith("ERROR"):
                raise RuntimeError(f"Narou API error: {text[:200]}")
            return res.json()
        except (requests.RequestException, ValueError) as exc:
            last_exc = exc
            time.sleep(1.5 * (attempt + 1))
    raise RuntimeError(f"Narou API request failed after {retries} retries: {last_exc}")


def _strip_allcount(data: list | dict) -> list[dict]:
    if isinstance(data, list) and data:
        rows = data[1:] if isinstance(data[0], dict) and "allcount" in data[0] else data
        return [r for r in rows if isinstance(r, dict)]
    return []


def fetch_novels(ncodes: list[str]) -> list[dict]:
    """Nコード群から作品情報を取得する（lim500上限のため分割）。

    存在しないncodeを渡すとAPI側が全件検索にフォールバックして
    無関係な作品を返すため、返却データを要求ncodeでフィルタする。
    """
    out: list[dict] = []
    for i in range(0, len(ncodes), 500):
        chunk = ncodes[i : i + 500]
        wanted = {n.lower() for n in chunk}
        data = _get(
            NOVEL_API,
            {
                "out": "json",
                "of": NOVEL_FIELDS,
                "ncode": "-".join(chunk),
                "lim": len(chunk),
                "opt": "weekly",
            },
        )
        out.extend(d for d in _strip_allcount(data) if d.get("ncode", "").lower() in wanted)
        time.sleep(1)
    return out


def search_novels(params: dict[str, Any], limit: int = 100) -> list[dict]:
    """条件指定検索。params は公式APIのGETパラメータをそのまま渡す。"""
    base = {"out": "json", "of": NOVEL_FIELDS, "lim": min(limit, 500), **params}
    return _strip_allcount(_get(NOVEL_API, base))


def fetch_rank(rtype: str) -> list[dict]:
    """ランキング取得。rtype 例: 20250822-d / 20260818-w / 20260801-m"""
    data = _get(RANK_API, {"out": "json", "rtype": rtype})
    return data if isinstance(data, list) else []


def latest_daily_rtype(today: str, now_hour: int = 12) -> str:
    """'YYYY-MM-DD' 形式の日付から、確定済みの日間ランキングrtypeを返す。

    ランキングは午前4-7時に作成されるため、当日分は朝7時以降に確定する。
    """
    d = datetime.date.fromisoformat(today)
    if now_hour < 7:
        d -= datetime.timedelta(days=1)
    return d.strftime("%Y%m%d") + "-d"
