"""Unit tests for deterministic release manifest verification & hermetic build guards."""

import tempfile
import unittest
import zipfile
from pathlib import Path

from release_engineering import manifest_verifier as mv


class ReleaseEngineeringTests(unittest.TestCase):
    def test_manifest_validation_rejects_traversal_and_case_collisions(self):
        with self.assertRaises(ValueError):
            mv.load_manifest({"files": {"../escape.py": "a" * 64}})
        with self.assertRaises(ValueError):
            mv.load_manifest({"files": {"App.dll": "a" * 64, "app.dll": "b" * 64}})
        with self.assertRaises(ValueError):
            mv.load_manifest({"files": {"ok.py": "not-a-hex-digest"}})

    def test_directory_verification_detects_tampering_and_missing_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "core").mkdir()
            f1 = root / "core" / "server.py"
            f2 = root / "core" / "launcher.dll"
            f1.write_bytes(b"print('ok')\n")
            f2.write_bytes(b"MZ-signed-payload")

            expected = mv.load_manifest(
                {
                    "files": {
                        "core/server.py": {"sha256": mv.sha256_file(f1)},
                        "core/launcher.dll": {"sha256": mv.sha256_file(f2)[:20]},
                    }
                }
            )
            res = mv.verify_directory(root, expected)
            self.assertTrue(res["ok"])
            self.assertEqual(len(res["matched"]), 2)
            self.assertIsNotNone(res["tree_digest"])

            # Tamper with launcher.dll and remove server.py
            f2.write_bytes(b"MZ-tampered")
            f1.unlink()
            bad = mv.verify_directory(root, expected)
            self.assertFalse(bad["ok"])
            self.assertEqual(bad["missing"], ["core/server.py"])
            self.assertEqual(len(bad["different"]), 1)

    def test_deterministic_archive_verification_skips_signatures(self):
        with tempfile.TemporaryDirectory() as tmp:
            z1 = Path(tmp) / "build1.zip"
            z2 = Path(tmp) / "build2.zip"
            with zipfile.ZipFile(z1, "w") as zf:
                zf.writestr("classes.dex", b"dex-payload")
                zf.writestr("META-INF/CERT.RSA", b"sig-v1")
            with zipfile.ZipFile(z2, "w") as zf:
                zf.writestr("classes.dex", b"dex-payload")
                zf.writestr("META-INF/CERT.RSA", b"sig-v2-resigned")

            skip_sig = lambda name: name.startswith("META-INF/")
            expected_tree = mv.canonical_tree_digest({"classes.dex": mv.sha256_bytes(b"dex-payload")})
            r1 = mv.verify_archive(z1, expected_tree, 1, skip_fn=skip_sig)
            r2 = mv.verify_archive(z2, expected_tree, 1, skip_fn=skip_sig)
            self.assertTrue(r1["ok"])
            self.assertTrue(r2["ok"])
            self.assertEqual(r1["tree_digest"], r2["tree_digest"])

    def test_hermetic_audit_hook_blocks_external_inputs(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            allowed = root / "stage"
            forbidden = root / "other_task"
            allowed.mkdir()
            forbidden.mkdir()
            hook = mv.make_hermetic_audit_hook(root, (allowed,))
            # Allowed path passes
            hook("open", (str(allowed / "input.json"), "r"))
            # External path inside project root raises
            with self.assertRaises(RuntimeError):
                hook("open", (str(forbidden / "secret.json"), "r"))


if __name__ == "__main__":
    unittest.main()
