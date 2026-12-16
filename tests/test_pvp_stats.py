"""Unit tests for server-authoritative PvP statistics split by human vs AI opponents."""

from contextlib import closing
from dataclasses import dataclass, field
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from server_analytics import pvp_stats


@dataclass
class MockPlayer:
    user_id: int
    seat_id: int
    name: str
    team_id: int = 0
    room_id: int = 0
    is_dead: bool = False


@dataclass
class MockRoom:
    room_id: int
    mode: int = 4
    started_at: float = 1000.0
    players: dict = field(default_factory=dict)


class PvpStatsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "players.sqlite3"
        with closing(sqlite3.connect(self.db_path)) as db, db:
            db.execute("CREATE TABLE players (id INTEGER PRIMARY KEY, name TEXT)")
            db.executemany(
                "INSERT INTO players (id, name) VALUES (?, ?)",
                [(16, "Alpha"), (17, "AlphaPC"), (20, "Beta"), (104, "Dahlia")],
            )
        self.notes_path = self.db_path.with_name("account_notes.json")
        self.notes_path.write_text(
            json.dumps({"16": "PlayerA", "17": "PlayerA PC", "20": "PlayerB", "104": "Dahlia"}, ensure_ascii=False),
            "utf-8",
        )
        pvp_stats.TRACKER.reset_for_tests()
        pvp_stats.TRACKER.configure(self.db_path, start_flusher=False)

    def tearDown(self):
        pvp_stats.TRACKER.reset_for_tests()
        self.tmp.cleanup()

    def test_human_and_ai_split_persistence_and_cross_device_merge(self):
        p1 = MockPlayer(16, 0, "Alpha", team_id=0)
        p1_alt = MockPlayer(17, 0, "AlphaPC", team_id=0)
        p2 = MockPlayer(20, 1, "Beta", team_id=1)
        ai = MockPlayer(104, 1, "Dahlia", team_id=1)

        # 1. Human vs Human match
        h_room = MockRoom(room_id=1, mode=4, started_at=1001.0, players={0: p1, 1: p2})
        pvp_stats.TRACKER.on_spawn(h_room, p1, 27, now_mono=100.0, now_ts=1765700000)
        pvp_stats.TRACKER.on_spawn(h_room, p2, 26, now_mono=100.0, now_ts=1765700000)
        pvp_stats.TRACKER.on_weapon_switch(h_room, p1, 27, 26, now_mono=130.0, now_ts=1765700030)
        for i in range(5):
            pvp_stats.TRACKER.on_shot(h_room, p1, 27, now_mono=101.0 + i * 2.0, now_ts=1765700010)
        for i in range(4):
            pvp_stats.TRACKER.on_hit(h_room, p1, p2, 0, 27, 300, now_mono=101.1 + i * 2.0, now_ts=1765700010)
            pvp_stats.TRACKER.on_damage(h_room, p2, p1, "EGT-76 黑曜石", 300, now_ts=1765700010)
        pvp_stats.TRACKER.on_damage(h_room, p2, p1, "虚空冲刺", 200, now_ts=1765700035)
        pvp_stats.TRACKER.on_kill(h_room, p1, p2, "EGT-76 黑曜石", now_mono=140.0, now_ts=1765700040)
        pvp_stats.TRACKER.on_room_end(h_room, now_mono=140.0, now_ts=1765700040)

        # 2. Human vs AI match on alternate device account
        a_room = MockRoom(room_id=2, mode=4, started_at=1002.0, players={0: p1_alt, 1: ai})
        pvp_stats.TRACKER.on_spawn(a_room, p1_alt, 25, now_mono=200.0, now_ts=1765700100)
        pvp_stats.TRACKER.on_spawn(a_room, ai, 27, now_mono=200.0, now_ts=1765700100)
        for i in range(6):
            pvp_stats.TRACKER.on_shot(a_room, ai, 27, now_mono=201.0 + i * 2.0, now_ts=1765700110)
        for i in range(5):
            pvp_stats.TRACKER.on_hit(a_room, ai, p1_alt, 0, 27, 280, now_mono=201.1 + i * 2.0, now_ts=1765700110)
        pvp_stats.TRACKER.on_damage(a_room, ai, p1_alt, "UNCC-822 灵魂猎手", 500, now_ts=1765700115)
        pvp_stats.TRACKER.on_kill(a_room, ai, p1_alt, "EGT-76 黑曜石", now_mono=230.0, now_ts=1765700130)
        pvp_stats.TRACKER.on_room_end(a_room, now_mono=230.0, now_ts=1765700130)

        snap = pvp_stats.export_snapshot(self.db_path, self.notes_path)
        self.assertTrue(snap["ready"])

        h_alpha = {r["name"]: r for r in snap["rows"]["human"]}["PlayerA"]
        self.assertEqual(h_alpha["kills"], 1)
        self.assertEqual(h_alpha["deaths"], 0)
        self.assertEqual(h_alpha["opHitRate"], 80.0)
        self.assertEqual(dict(h_alpha["held"]), {"黑狙": 75, "刀": 25})
        self.assertIn("暮光", dict(h_alpha["damage"]))

        a_alpha = {r["name"]: r for r in snap["rows"]["ai"]}["PlayerA"]
        self.assertEqual(a_alpha["deaths"], 1)
        self.assertEqual(a_alpha["dHitRate"], 83.3)

        combined = {r["name"]: r for r in snap["rows"]["all"]}["PlayerA"]
        self.assertEqual(combined["accounts"], ["16", "17"])
        self.assertEqual(combined["games"], 2)
        self.assertEqual(combined["kills"], 1)
        self.assertEqual(combined["deaths"], 1)


if __name__ == "__main__":
    unittest.main()
