"""Unit tests for cross-machine SSH journal & transactional release version ledger."""

import base64
import tempfile
import unittest
from pathlib import Path

from agent_station import client, server


class AgentStationTests(unittest.TestCase):
    def test_ed25519_key_validation(self):
        valid_blob = bytes.fromhex("0000000b") + b"ssh-ed25519" + bytes.fromhex("00000020") + (b"\x42" * 32)
        pub = "ssh-ed25519 " + base64.b64encode(valid_blob).decode("ascii") + " test@host"
        line = server.key_line("WORKSTATION_A", pub)
        self.assertIn('restrict,command="', line)
        self.assertIn("WORKSTATION_A", line)

        with self.assertRaises(ValueError):
            server.key_line("WORKSTATION_A", "ssh-rsa AAAAinvalid")

    def test_idempotent_fix_registration_and_cursor_pagination(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            devices = ("WORKSTATION_A", "WORKSTATION_B")

            brief = "修复登记 pvp-hit-dedup-01 | PvP Stats | Add 200ms sniper hit dedup | unittest 100% pass | staged"
            r1 = server.handle(
                "WORKSTATION_A",
                "post",
                {"kind": "update", "body": brief, "nonce": "nonce-1234567890"},
                home=home,
                devices=devices,
                version_line="0.5",
            )
            self.assertEqual(r1["version"], "0.5.1")

            # Retrying the exact same fix_id + brief must return the original version idempotently
            r1_retry = server.handle(
                "WORKSTATION_A",
                "post",
                {"kind": "update", "body": brief, "nonce": "nonce-9999999999"},
                home=home,
                devices=devices,
                version_line="0.5",
            )
            self.assertEqual(r1_retry["version"], "0.5.1")
            self.assertEqual(r1_retry["id"], r1["id"])

            # Conflicting payload for the same fix_id must fail
            with self.assertRaises(ValueError):
                server.handle(
                    "WORKSTATION_A",
                    "post",
                    {"kind": "update", "body": brief + " modified", "nonce": "nonce-8888888888"},
                    home=home,
                    devices=devices,
                    version_line="0.5",
                )

            # Second distinct fix increments patch cleanly to 0.5.2
            brief2 = "修复登记 arena-gate-02 | AI Arena | Add rollback threshold | 12-pair CI verified | live"
            r2 = server.handle(
                "WORKSTATION_B",
                "post",
                {"kind": "update", "body": brief2, "nonce": "nonce-2222222222"},
                home=home,
                devices=devices,
                version_line="0.5",
            )
            self.assertEqual(r2["version"], "0.5.2")

            page = server.handle("WORKSTATION_A", "read", {"after": r1["id"]}, home=home, devices=devices)
            self.assertEqual(len(page["events"]), 1)
            self.assertEqual(page["events"][0]["id"], r2["id"])

    def test_workspace_change_fingerprinting(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "ai_arena").mkdir()
            (root / "ai_arena" / "model.py").write_text("v = 1\n", "utf-8")
            snap1 = client.fingerprint(root, groups={"ai_arena": "AI Arena"})
            (root / "ai_arena" / "model.py").write_text("v = 2\n", "utf-8")
            (root / "ai_arena" / "eval.py").write_text("ok = True\n", "utf-8")
            snap2 = client.fingerprint(root, groups={"ai_arena": "AI Arena"})
            summary = client.describe(snap1, snap2)
            self.assertIn("AI Arena: 2 file(s) changed", summary)
            self.assertIn("modified model.py", summary)
            self.assertIn("added eval.py", summary)


if __name__ == "__main__":
    unittest.main()
