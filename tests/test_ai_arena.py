"""Unit tests for spatial-temporal modeling, A/B promotion gate, rollback & diagnostics."""

from contextlib import closing
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from ai_arena import dahlia_learn, dahlia_learning_loop, selfplay_diagnostics


class AiArenaTests(unittest.TestCase):
    def test_voxel_route_modeling_and_wire_projection(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db_path = root / "evidence" / "players" / dahlia_learn.TRACE_DB
            db_path.parent.mkdir(parents=True, exist_ok=True)
            with closing(sqlite3.connect(db_path)) as db, db:
                db.execute(
                    "CREATE TABLE training (round_key TEXT, map INTEGER, mode INTEGER, created REAL, role INTEGER, peers TEXT, decoded TEXT)"
                )
                # Build 4 rounds of straight-line movement along +X across voxel boundaries
                frames = []
                for step in range(40):
                    tick = step * 10  # 0.2s per frame -> 8 seconds total
                    x_units = int(round((1.0 + step * 0.5) * 4))
                    frames.append(
                        {
                            "tick": tick,
                            "x": x_units,
                            "y": 0,
                            "z": 0,
                            "dx": 40,
                            "dy": 0,
                            "dz": 0,
                            "slot": 1,
                            "hp": 100,
                            "peer_hp": 100,
                            "weapon": 27,
                            "shots": 1 if step % 5 == 0 else 0,
                        }
                    )
                payload = json.dumps({"protocol": 2, "frames": frames, "events": []})
                for r in range(4):
                    db.execute(
                        "INSERT INTO training VALUES (?, 1, 4, ?, 16, '20', ?)",
                        (f"round-{r}", 1765700000 + r * 60, payload),
                    )
            model = dahlia_learn.make_model(root, notes={"16": "PlayerA"})
            self.assertEqual(model["meta"]["rounds"], 4)
            self.assertEqual(model["meta"]["frames"], 160)
            self.assertGreater(len(model["maps"]["1"]["routes"]), 0)

            out_dir = root / "out"
            artifact = dahlia_learn.publish_model(out_dir, model, min_cell=3, min_map_rounds=3)
            self.assertTrue(artifact["usable"])
            wire = dahlia_learning_loop.wire_for(out_dir, artifact["version"], artifact)
            self.assertTrue(wire.startswith(f"P3B1|{artifact['version']}\n"))
            self.assertIn("\nR|1|", wire)

    def _duel_row(self, trial, version, arm, kills_a, kills_b, *, loaded=True, health_epoch="initial", closed_at=1000.0):
        return {
            "role": 16,
            "opponent_identity": {"role": 16},
            "map": "Multiplayer_map01",
            "policy": "base",
            "paired": True,
            "started": True,
            "reason": "end",
            "captureFailed": False,
            "netLost": False,
            "startingStock": [5, 5],
            "score": [kills_a, kills_b],
            "shots": 10,
            "direct": 8,
            "learning_inbound": {"shots": 10, "hits": 5},
            "closed_at": closed_at,
            "learning": {
                "loaded": loaded,
                "trial": trial,
                "version": version,
                "arm": arm,
                "health_epoch": health_epoch,
            },
        }

    def test_champion_challenger_promotion_and_auto_rollback(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            out_dir = root / "learning"
            out_dir.mkdir(parents=True, exist_ok=True)
            cand_ver = "20261216t010000000000"
            wire_text = f"P3B1|{cand_ver}\nR|1|0,0,0|0.5|0.700|4.0,0.0,0.0\n"
            dahlia_learn.atomic(out_dir / f"wire-{cand_ver}.txt", wire_text)
            from hashlib import sha256
            cand_sha = sha256(wire_text.encode()).hexdigest()

            dahlia_learn.save(
                out_dir / "current.json",
                dahlia_learning_loop.initial_state()
                | {
                    "candidate": {
                        "version": cand_ver,
                        "sha256": cand_sha,
                        "usable": True,
                        "base": dahlia_learn.BASELINE,
                        "started_at": 100.0,
                    }
                },
            )
            loop = dahlia_learning_loop.Learning(root, out_dir)

            # 12 matched pairs where candidate consistently beats baseline (+20pp kill share)
            rows = []
            for i in range(12):
                rows.append(self._duel_row(cand_ver, dahlia_learn.BASELINE, "current", 5, 5, closed_at=200 + i))
                rows.append(self._duel_row(cand_ver, cand_ver, "candidate", 7, 3, closed_at=200 + i))

            state = loop.evaluate(rows, now=500.0)
            self.assertEqual(state["current"], cand_ver)
            self.assertEqual(state["previous"], dahlia_learn.BASELINE)
            self.assertEqual(state["evaluation"]["result"], "promoted")

            # Simulate post-promotion severe degradation (6 consecutive matches dropping > 20pp) -> auto rollback
            epoch = state["health_epoch"]
            bad_rows = [
                self._duel_row(None, cand_ver, "current", 2, 8, health_epoch=epoch, closed_at=600 + i)
                for i in range(6)
            ]
            rolled = loop.evaluate(bad_rows, now=700.0)
            self.assertEqual(rolled["current"], dahlia_learn.BASELINE)
            self.assertIsNone(rolled["previous"])

    def test_selfplay_death_failure_attribution(self):
        samples = [
            (9.0, {"cureReady": "1", "below": "1", "cover": "0", "beam": "1", "wall": "9", "shieldReady": "1", "pos": "1|0|2"}),
            (9.9, {"cureReady": "1", "below": "1", "cover": "0", "beam": "1", "wall": "9", "shieldReady": "1", "pos": "1|0|2"}),
        ]
        actions = [(9.5, "dash", {"ghost": "1"})]
        result = selfplay_diagnostics.classify_death(samples, actions, "你阵亡了", at=10.0, hit_received=True)
        causes = result["causes"]
        self.assertIn("治愈可用但未用", causes)
        self.assertIn("低于治愈血线未撤向掩体", causes)
        self.assertIn("站在或穿过对方光束", causes)
        self.assertTrue(any(c.startswith("隔墙受击") for c in causes))
        self.assertIn("对方幽灵未破时用暮光冲刺", causes)
        self.assertIn("护盾可用但未开", causes)

        sanitized = selfplay_diagnostics.sanitize_recap("被 SecretPlayer 击杀（EGT-76 黑曜石） | 本条命共受到 900 伤害")
        self.assertNotIn("SecretPlayer", sanitized)
        self.assertEqual(sanitized, "被对方击杀（黑狙） | 本条命共受到 900 伤害")


if __name__ == "__main__":
    unittest.main()
