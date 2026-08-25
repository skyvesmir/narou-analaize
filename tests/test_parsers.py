"""KASASAGIパーサーと分析ロジックのテスト（実HTMLフィクスチャベース）。"""

from __future__ import annotations

import datetime
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from narou_analaize import analytics, db, kasasagi  # noqa: E402

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture(scope="module")
def chapter_html() -> str:
    return (FIXTURES / "chapter.html").read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def day_html() -> str:
    return (FIXTURES / "day.html").read_text(encoding="utf-8")


class TestChapterParser:
    def test_parses_500_episodes(self, chapter_html):
        eps = kasasagi.parse_episodes(chapter_html)
        assert len(eps) == 500

    def test_sorted_ascending(self, chapter_html):
        eps = kasasagi.parse_episodes(chapter_html)
        nums = [e.episode for e in eps]
        assert nums == sorted(nums)
        assert nums[0] < nums[-1]

    def test_unique_merged(self, chapter_html):
        # PVテーブルとユニークテーブルのマージで全epにユニークが入る
        eps = kasasagi.parse_episodes(chapter_html)
        with_uni = [e for e in eps if e.unique is not None]
        assert len(with_uni) == len(eps)

    def test_values_are_ints(self, chapter_html):
        for e in kasasagi.parse_episodes(chapter_html)[:20]:
            assert isinstance(e.pv, int) and e.pv >= 0
            assert e.unique is None or e.unique >= 0

    def test_access_date(self, chapter_html):
        date = kasasagi.parse_access_date(chapter_html)
        assert date is not None
        datetime.date.fromisoformat(date)  # パース可能


class TestDailyParser:
    def test_parses_full_month(self, day_html):
        rows = kasasagi.parse_daily(day_html, 2026, 7)
        assert len(rows) == 31

    def test_device_breakdown_consistent(self, day_html):
        rows = kasasagi.parse_daily(day_html, 2026, 7)
        for r in rows:
            if r.pv > 0 and None not in (r.app_pv, r.sp_pv, r.pc_pv):
                # 合計 ≈ APP+SP+PC（誤差は丸め程度）
                assert abs(r.pv - (r.app_pv + r.sp_pv + r.pc_pv)) <= max(3, r.pv * 0.001)

    def test_unique_present(self, day_html):
        rows = kasasagi.parse_daily(day_html, 2026, 7)
        unis = [r.unique for r in rows if r.unique is not None]
        assert len(unis) >= 25

    def test_dates_ordered(self, day_html):
        rows = kasasagi.parse_daily(day_html, 2026, 7)
        dates = [r.date for r in rows]
        assert dates == sorted(dates)
        assert dates[0].startswith("2026-07-")


class TestDbAndAnalytics:
    @pytest.fixture()
    def conn(self, tmp_path):
        return db.connect(tmp_path / "test.db")

    def _seed(self, conn):
        db.add_to_registry(conn, "n0000aa")
        db.upsert_novel(
            conn,
            {
                "ncode": "n0000aa",
                "title": "テスト作品",
                "fav_novel_cnt": 50,
                "global_point": 100,
                "general_all_no": 10,
                "general_lastup": "2026-08-01 18:00:00",
            },
        )
        # 更新イベント: 8/1に更新 → 前週は低PV、更新後に急増
        daily = []
        pv_map = {
            "2026-07-25": 100, "2026-07-26": 110, "2026-07-27": 90,
            "2026-07-28": 105, "2026-07-29": 95, "2026-07-30": 100,
            "2026-07-31": 100,
            "2026-08-01": 500, "2026-08-02": 400, "2026-08-03": 300,
            "2026-08-04": 200,
        }
        for d, pv in pv_map.items():
            daily.append({"date": d, "pv": pv})
        db.save_daily_access(conn, "n0000aa", daily)
        db.record_update_event(conn, "n0000aa", "2026-08-01 18:00:00", None, 1)

    def test_update_reaction(self, conn):
        self._seed(conn)
        results = analytics.analyze_update_reaction(conn, "n0000aa")
        assert len(results) == 1
        r = results[0]
        assert r.event_date == "2026-08-01"
        assert r.pv_before_avg == pytest.approx(100.0, abs=1)
        assert r.pv_after_total == 1400
        assert r.lift_ratio == pytest.approx(3.5, rel=0.05)

    def test_update_reaction_no_false_positive(self, conn):
        self._seed(conn)
        # 同じ general_lastup では記録されない
        assert not db.record_update_event(conn, "n0000aa", "2026-08-01 18:00:00", "2026-08-01 18:00:00", 0)

    def test_dropoff_curve(self, conn):
        self._seed(conn)
        snaps = [(i + 1, max(0, 1000 - i * 80), i) for i in range(10)]
        db.save_episode_snapshot(conn, "n0000aa", "2026-08-23", snaps)
        curve = analytics.analyze_dropoff(conn, "n0000aa")
        assert curve is not None
        assert curve.episodes[0] == 1
        assert curve.retention[0] == 100.0
        assert len(curve.biggest_drops) > 0

    def test_fan_rate(self, conn):
        self._seed(conn)
        fan = analytics.analyze_fan_rate(conn, "n0000aa")
        assert fan is not None
        assert fan.fav_novel_cnt == 50
        # PV合計 2100 → 50/2100*100 ≒ 2.38%
        assert fan.fan_rate == pytest.approx(50 / 2100 * 100, rel=0.01)

    def test_registry_roundtrip(self, conn):
        assert db.add_to_registry(conn, "N0000BB")
        assert not db.add_to_registry(conn, "n0000bb")  # 正規化済みで重複
        assert db.list_registry(conn) == ["n0000bb"]
        assert db.remove_from_registry(conn, "N0000BB")
