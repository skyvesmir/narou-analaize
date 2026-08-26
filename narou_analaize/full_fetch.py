"""なろう小説APIの全件取得（lastupタイムスタンプ×時間バケット分割方式）。

公式制約:
- lim最大500、st（検索開始位置）最大2000
→ 素直なページングでは1条件2000件まで。
→ lastup（UNIXタイムスタンプ範囲）で検索窓を絞り、各バケットが2000件未満に
   なるよう自動で細分化して全件を取得する。

使い方（単体実行はスモークテスト）:
    python -m narou_analaize.full_fetch [開始日 YYYY-MM-DD]
"""

from __future__ import annotations

import datetime
import time

from .narou_api import _get, NOVEL_API, NOVEL_FIELDS

UA = "narou-analaize/0.1 (local personal analytics tool)"

MAX_ST = 2000
PAGE_SIZE = 500
REQUEST_INTERVAL = 0.5  # 公式は制限なしだが負荷配慮


def _bucket_count(start_ts: int, end_ts: int) -> int:
    data = _get(
        NOVEL_API,
        {"out": "json", "of": "n", "lim": 1, "lastup": f"{start_ts}-{end_ts}"},
    )
    if isinstance(data, list) and data and "allcount" in data[0]:
        return int(data[0]["allcount"])
    return 0


def fetch_bucket(start_ts: int, end_ts: int, of: str = NOVEL_FIELDS) -> list[dict]:
    """1つの lastup 時間範囲の全作品を取得する（2000件超ならエラー）。"""
    count = _bucket_count(start_ts, end_ts)
    if count > MAX_ST + PAGE_SIZE:
        raise ValueError(
            f"bucket [{start_ts},{end_ts}] has {count} rows > {MAX_ST}: split further"
        )
    out: list[dict] = []
    st = 1
    while st <= min(count, MAX_ST):
        data = _get(
            NOVEL_API,
            {
                "out": "json",
                "of": of,
                "lim": PAGE_SIZE,
                "st": st,
                "lastup": f"{start_ts}-{end_ts}",
                "order": "lastupdesc",
                "opt": "weekly",
            },
        )
        rows = data[1:] if isinstance(data, list) and data and "allcount" in data[0] else data
        out.extend(rows)
        if len(rows) < PAGE_SIZE:
            break
        st += PAGE_SIZE
        time.sleep(REQUEST_INTERVAL)
    return out


def _split_range(start_ts: int, end_ts: int) -> list[tuple[int, int]]:
    """範囲を半分ずつ再帰的に分けて、2000件以下のバケット列にする。"""
    count = _bucket_count(start_ts, end_ts)
    if count <= MAX_ST:
        return [(start_ts, end_ts)]
    if end_ts - start_ts <= 60:  # 1分刻みでも超える場合は力技で返す
        return [(start_ts, end_ts)]
    mid = (start_ts + end_ts) // 2
    return _split_range(start_ts, mid) + _split_range(mid + 1, end_ts)


def fetch_all_since(
    since: datetime.date | str,
    until: datetime.date | str | None = None,
    *,
    progress=None,
) -> list[dict]:
    """指定日の00:00から現在までに更新された全作品を取得する。

    progress: optional callable(done_rows:int, total_buckets:int, bucket_index:int)
    """
    if isinstance(since, str):
        since = datetime.date.fromisoformat(since)
    if until is None:
        start_ts = int(datetime.datetime(since.year, since.month, since.day).timestamp())
        end_ts = int(time.time())
    else:
        if isinstance(until, str):
            until = datetime.date.fromisoformat(until)
        start_ts = int(datetime.datetime(since.year, since.month, since.day).timestamp())
        end_ts = int(datetime.datetime(until.year, until.month, until.day) + datetime.timedelta(days=1)) - 1

    buckets = _split_range(start_ts, end_ts)
    all_rows: dict[str, dict] = {}
    for i, (s, e) in enumerate(buckets):
        for row in fetch_bucket(s, e):
            all_rows[row["ncode"]] = row
        time.sleep(REQUEST_INTERVAL)
        if progress:
            progress(len(all_rows), len(buckets), i + 1)
    return list(all_rows.values())


if __name__ == "__main__":
    import sys

    since = sys.argv[1] if len(sys.argv) > 1 else (
        datetime.date.today() - datetime.timedelta(days=3)
    ).isoformat()
    rows = fetch_all_since(since, progress=lambda d, t, i: print(f"bucket {i}/{t} rows={d}"))
    print(f"fetched {len(rows)} novels since {since}")
