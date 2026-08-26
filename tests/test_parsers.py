"""KASASAGIパーサーと分析ロジックのテスト（実HTMLフィクスチャベース）。"""

from __future__ import annotations

import datetime
import os
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from narou_analaize import analytics, db, kasasagi, collector, export_html  # noqa: E402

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

    def test_save_hourly_stats(self, conn):
        self._seed(conn)
        data = {
            "2026-08-26": [kasasagi.HourlyAccess(hour=0, pv=100), kasasagi.HourlyAccess(hour=1, pv=50)],
            "2026-08-25": [kasasagi.HourlyAccess(hour=23, pv=80)],
        }
        n = db.save_hourly_stats(conn, "n0000AA", data)  # 大文字でも小文字化される
        assert n == 3
        rows = conn.execute(
            "SELECT date, hour, pv FROM hourly_stats WHERE ncode='n0000aa' ORDER BY date, hour"
        ).fetchall()
        assert [(r["date"], r["hour"], r["pv"]) for r in rows] == [
            ("2026-08-25", 23, 80),
            ("2026-08-26", 0, 100),
            ("2026-08-26", 1, 50),
        ]

    def test_parse_hourly(self):
        html = (
            "<html><body>"
            "本日 2026/08/26(水) のページビュー"
            " 合計 150 PV APP 10 PV SP 90 PV PC 50 PV"
            " 日時 アクセス数 0時 100 PV 5 60 40 1時 50 PV 5 30 20"
            " 23時 0 PV 0 0 0"
            " 昨日 2026/08/25(火) のページビュー"
            " 合計 80 PV 日時 アクセス数 0時 80 PV 4 48 32"
            "</body></html>"
        )
        out = kasasagi.parse_hourly(html)
        assert set(out.keys()) == {"2026-08-26", "2026-08-25"}
        today = out["2026-08-26"]
        assert [h.hour for h in today] == [0, 1, 23]
        assert today[0].pv == 100
        assert today[1].pv == 50
        assert out["2026-08-25"][0].pv == 80

    def test_dropoff_curve(self, conn):
        self._seed(conn)

        snaps = [(i + 1, max(0, 1000 - i * 80), i) for i in range(10)]
        db.save_episode_snapshot(conn, "n0000aa", "2026-08-23", snaps)
        curve = analytics.analyze_dropoff(conn, "n0000aa")
        assert curve is not None
        assert curve.episodes[0] == 1
        assert curve.retention[0] == 100.0
        assert len(curve.biggest_drops) > 0
        assert curve.mode == "daily"      # 単日のみ
        assert curve.days_aggregated == 1

    def test_dropoff_cumulative_multi_day(self, conn):
        self._seed(conn)
        # 2日分のスナップショットを保存 → 合算モードになる
        day1 = [(i + 1, 100 - i * 5, i) for i in range(10)]   # ep1=100 ... ep10=55
        day2 = [(i + 1, 50 - i * 2, i) for i in range(10)]    # ep1=50  ... ep10=32
        db.save_episode_snapshot(conn, "n0000aa", "2026-08-22", day1)
        db.save_episode_snapshot(conn, "n0000aa", "2026-08-23", day2)
        curve = analytics.analyze_dropoff(conn, "n0000aa")
        assert curve.mode == "cumulative"
        assert curve.days_aggregated == 2
        # ep1: 100+50=150 / ep10: 55+32=87
        assert curve.pv[0] == 150
        assert curve.pv[9] == 87
        assert curve.retention[0] == 100.0
        assert curve.retention[9] == pytest.approx(58.0, abs=0.1)

    def test_dropoff_zero_base_falls_back_to_unique(self, conn):
        self._seed(conn)
        # PV全ゼロでもユニークがあればカーブを作る
        rows = [(i + 1, 0, 10 - i) for i in range(5)]
        db.save_episode_snapshot(conn, "n0000aa", "2026-08-23", rows)
        curve = analytics.analyze_dropoff(conn, "n0000aa")
        assert curve is not None
        assert curve.retention[0] == 100.0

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


    def test_launch_profile(self, conn):
        # firstup=2026-08-01、day1=100 / day2=110 / day3=90 → 地味スタート型
        self._seed(conn)
        db.upsert_novel(conn, {"ncode": "n0000aa", "general_firstup": "2026-08-01 00:00:00"})
        snaps = [
            ("2026-08-01", [(1, 100, 10)]),
            ("2026-08-02", [(1, 110, 11)]),
            ("2026-08-03", [(1, 90, 9)]),
            ("2026-08-07", [(1, 60, 6)]),
        ]
        for date, eps in snaps:
            db.save_episode_snapshot(conn, "n0000aa", date, eps)

        lp = analytics.analyze_launch_profile(conn, "n0000aa")
        assert lp is not None
        assert lp.day1_total_pv == 100
        assert lp.day3_total_pv == 90
        assert lp.day7_total_pv == 60
        assert lp.growth_ratio_d3_d1 == 0.9
        assert lp.launch_type == "地味スタート型"

    def test_launch_profile_explosive(self, conn):
        self._seed(conn)
        db.upsert_novel(conn, {"ncode": "n0000aa", "general_firstup": "2026-08-01 00:00:00"})
        snaps = [
            ("2026-08-01", [(1, 50, 5)]),
            ("2026-08-03", [(1, 5000, 500)]),  # 3日で100倍
        ]
        for date, eps in snaps:
            db.save_episode_snapshot(conn, "n0000aa", date, eps)

        lp = analytics.analyze_launch_profile(conn, "n0000aa")
        assert lp.launch_type == "爆発型"
        assert lp.growth_ratio_d3_d1 == 100.0

    def test_gp_pv_gap(self, conn):
        self._seed(conn)  # global_point=100
        # 直近（今日から14日以内）の日次PVを高めに設定 → 「読まれてるのに低GP」
        today = datetime.date.today()
        dates = [(today - datetime.timedelta(days=i)).isoformat() for i in range(1, 4)]
        for d in dates:
            db.save_episode_snapshot(conn, "n0000aa", d, [(1, 20000, 200)])

        gap = analytics.analyze_gp_pv_gap(conn, "n0000aa")
        assert gap is not None
        assert gap.recent_daily_pv_avg == 20000.0
        assert gap.gap_type == "読まれてるのに低GP（無言読者層）"

    def test_one_hit(self, conn):
        self._seed(conn)
        # ピーク500 → 最新20（4%）→ 一発屋。latest_pv>0なので「データ不足」ではない
        snaps = [
            ("2026-08-01", [(1, 100, 5)]),
            ("2026-08-02", [(1, 500, 5)]),   # ピーク
            ("2026-08-03", [(1, 100, 5)]),
            ("2026-08-04", [(1, 20, 5)]),    # latest = 20/500 = 4%
        ]
        for date, eps in snaps:
            db.save_episode_snapshot(conn, "n0000aa", date, eps)

        oh = analytics.analyze_one_hit(conn, "n0000aa")
        assert oh is not None
        assert oh.peak_day == "2026-08-02"
        assert oh.peak_pv == 500
        assert oh.latest_day == "2026-08-04"
        assert oh.decay_ratio == 0.04
        assert "一発屋" in oh.verdict



class TestExportHtml:
    """単一HTMLレポートの生成テスト。"""

    @pytest.fixture()
    def conn(self, tmp_path):
        return db.connect(tmp_path / "test.db")

    def _seed(self, conn):
        db.add_to_registry(conn, "n0000aa")
        db.upsert_novel(
            conn,
            {
                "ncode": "n0000aa",
                "title": "テスト<&作品>\"</script>",
                "global_point": 100,
                "general_firstup": "2026-08-01 00:00:00",
            },
        )
        db.save_daily_access(conn, "n0000aa", [{"date": "2026-08-01", "pv": 10}])
        db.save_episode_snapshot(conn, "n0000aa", "2026-08-01", [(1, 10, 2)])
        db.save_episode_snapshot(conn, "n0000aa", "2026-08-03", [(1, 200, 20)])

    def test_build_report_data(self, conn):
        self._seed(conn)
        data = export_html.build_report_data(conn)
        assert data["generated_at"]
        assert len(data["rows"]) == 1
        r = data["rows"][0]
        assert r["ncode"] == "n0000aa"
        assert r["launch_type"] == "爆発型"
        assert r["daily"]
        assert r["dropoff"] is not None

    def test_render_html_structure(self, conn):
        self._seed(conn)
        data = export_html.build_report_data(conn)
        html = export_html.render_html(data, '<script src="cdn"></script>')
        assert html.startswith("<!DOCTYPE html>")
        assert "全作品サマリー" in html
        assert "const ROWS = [" in html
        assert '<script src="cdn"></script>' in html

    def test_render_html_escapes_special_chars(self, conn):
        self._seed(conn)
        data = export_html.build_report_data(conn)
        html = export_html.render_html(data, "")
        # タイトルの < > " はエスケープされる
        assert "テスト&lt;&amp;作品&gt;&quot;" in html
        # ROWSのデータ内 "</" は "<\/" に置換されて壊れない
        idx = html.find("const ROWS = ")
        assert idx > 0
        import json, re

        m = re.search(re.escape("const ROWS = ") + r"(\[.*\]);", html[idx:], re.S)
        payload = json.loads(m.group(1).replace("<\\/", "</"))
        assert isinstance(payload, list)

    def test_export_report_writes_file(self, conn, tmp_path):
        self._seed(conn)
        out = export_html.export_report(conn, tmp_path / "r.html")
        assert out.exists()
        assert out.stat().st_size > 1000

    def test_load_chartjs_falls_back_to_cdn(self):
        tag, embedded = export_html._load_chartjs()
        # キャッシュ不在ならCDNタグ、あれば内蔵タグ。どちらでも script を含む
        assert "script" in tag

    def test_html_without_breaking_script(self, conn):
        """キャシェしを埋め込む場合でも </script があるならCDNにフォールバックする。"""
        import tempfile

        with tempfile.TemporaryDirectory() as d:
            cache = Path(d) / "x.js"
            cache.write_text("ok </script >", encoding="utf-8")
            with patch.object(export_html, "CHARTJS_CACHE", cache):
                tag, embedded = export_html._load_chartjs()
            assert embedded is False
            assert "script src" in tag


class TestBackfill:
    @pytest.fixture()
    def conn(self, tmp_path):
        return db.connect(tmp_path / "test.db")

    def _fake_chapter(self, episodes, date):
        ch = kasasagi.ChapterAccess(ncode="n0000aa", date=date, episodes=episodes)
        return ch

    def test_backfill_saves_multiple_days(self, conn):
        # 3日分のfetch_chapterをモック（日付ごとに異なるPV）
        pv_by_day = {
            "2026-08-20": 100,
            "2026-08-21": 200,
            "2026-08-22": 300,
        }
        def fake_fetch(ncode, date=None):
            d = (date or "")[:10]
            if d in pv_by_day:
                eps = [kasasagi.EpisodePv(episode=1, pv=pv_by_day[d], unique=pv_by_day[d] // 10)]
                return self._fake_chapter(eps, d)
            return self._fake_chapter([], d)

        with patch.object(kasasagi, "fetch_chapter", side_effect=fake_fetch):
            result = collector.backfill(conn, "n0000aa", days=3, until=datetime.date(2026, 8, 22))

        assert result["days_fetched"] == 3
        history = db.get_episode_history(conn, "n0000aa")
        assert len(history) == 3
        # 合算で ep1 = 600
        curve = analytics.analyze_dropoff(conn, "n0000aa")
        assert curve.mode == "cumulative"
        assert curve.pv[0] == 600

    def test_backfill_stops_on_empty_start(self, conn):
        # 最初から全滅なら早期打ち切り
        with patch.object(kasasagi, "fetch_chapter", return_value=self._fake_chapter([], "2026-08-22")):
            result = collector.backfill(conn, "n0000aa", days=30, until=datetime.date(2026, 8, 22))
        assert result["days_fetched"] == 0

    def test_backfill_skips_empty_days_but_continues(self, conn):
        # 一部の日だけデータ無しでも続行する
        def fake_fetch(ncode, date=None):
            d = (date or "")[:10]
            if d == "2026-08-21":
                return self._fake_chapter([], d)   # 空の日
            eps = [kasasagi.EpisodePv(episode=1, pv=50, unique=5)]
            return self._fake_chapter(eps, d)

        with patch.object(kasasagi, "fetch_chapter", side_effect=fake_fetch):
            result = collector.backfill(
                conn, "n0000aa", days=3,
                until=datetime.date(2026, 8, 22),
            )
        assert result["days_fetched"] == 2
