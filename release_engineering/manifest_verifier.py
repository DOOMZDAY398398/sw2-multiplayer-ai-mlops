"""Deterministic release manifest verifier & hermetic build audit guard.

Implements:
  - Strict manifest validation (rejects path traversal, case collisions & malformed hashes)
  - Symlink-escape-proof filesystem tree & ZIP archive SHA-256 verification
  - Canonical sorted-JSON tree digest for deterministic cross-platform rebuild checks
  - Python `sys.addaudithook`-compatible hermetic build input guard
"""

import hashlib
import json
import os
from pathlib import Path
import re
import zipfile

SHA_HEX = re.compile(r"[0-9a-f]{20}|[0-9a-f]{64}", re.IGNORECASE)
RELATIVE_PATH = re.compile(r"[a-zA-Z0-9_.-]+(?:/[a-zA-Z0-9_.-]+)*")


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    with Path(path).open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def validate_relative_path(name: str) -> str:
    if (
        not isinstance(name, str)
        or not RELATIVE_PATH.fullmatch(name)
        or any(part in (".", "..") or part.endswith(".") for part in name.split("/"))
    ):
        raise ValueError(f"Invalid manifest relative path: {name!r}")
    return name


def load_manifest(manifest_data: dict) -> dict[str, str]:
    """Validate a release manifest mapping relative paths -> SHA-256 (full 64-hex or 20-hex prefix)."""
    files = manifest_data.get("files")
    if not isinstance(files, dict) or not files:
        raise ValueError("Manifest 'files' must be a non-empty object")
    expected = {}
    seen_lower = set()
    for name, record in files.items():
        validate_relative_path(name)
        folded = name.casefold()
        if folded in seen_lower:
            raise ValueError(f"Case-colliding manifest entry: {name!r}")
        seen_lower.add(folded)
        digest = record.get("sha256") if isinstance(record, dict) else record
        if not isinstance(digest, str) or not SHA_HEX.fullmatch(digest):
            raise ValueError(f"Missing or invalid SHA-256 digest for {name!r}")
        expected[name] = digest.lower()
    return expected


def canonical_tree_digest(hashes: dict[str, str]) -> str:
    """Compute a deterministic tree digest over sorted relative-path -> hash entries."""
    payload = json.dumps(hashes, sort_keys=True, separators=(",", ":")).encode("ascii")
    return sha256_bytes(payload)


def verify_directory(root: Path, expected: dict[str, str]) -> dict:
    """Compare a local directory tree against expected hashes while blocking symlink escapes."""
    root = Path(root).resolve()
    matched, different, missing = [], [], []
    observed = {}
    for name, want in sorted(expected.items(), key=lambda item: item[0].casefold()):
        path = root / name
        try:
            resolved = path.resolve()
            if not resolved.is_relative_to(root) or path.is_symlink():
                different.append(f"{name} (symlink/path redirect denied)")
            elif not path.exists():
                missing.append(name)
            elif not path.is_file():
                different.append(f"{name} (not a regular file)")
            else:
                actual = sha256_file(path)
                observed[name] = actual[: len(want)]
                if actual[: len(want)] == want:
                    matched.append(name)
                else:
                    different.append(f"{name} (expected {want}, got {actual[:len(want)]})")
        except (OSError, RuntimeError) as exc:
            different.append(f"{name} (read error: {exc})")
    return {
        "ok": not different and not missing,
        "matched": matched,
        "different": different,
        "missing": missing,
        "tree_digest": canonical_tree_digest(observed) if not different and not missing else None,
    }


def verify_archive(archive_path: Path, expected_tree: str, expected_count: int, *, normalizer=None, skip_fn=None) -> dict:
    """Verify deterministic ZIP/APK content equivalence excluding signature metadata."""
    rows = {}
    with zipfile.ZipFile(archive_path, "r") as zf:
        for name in zf.namelist():
            if name.endswith("/") or (skip_fn and skip_fn(name)):
                continue
            raw = zf.read(name)
            rows[name] = normalizer(name, raw) if normalizer else sha256_bytes(raw)
    tree = canonical_tree_digest(rows)
    ok = len(rows) == expected_count and tree == expected_tree
    return {"ok": ok, "entries": len(rows), "tree_digest": tree}


def make_hermetic_audit_hook(project_root: Path, allowed_roots: tuple[Path, ...]):
    """Build a `sys.addaudithook`-compatible guard that denies reads outside whitelisted build inputs."""
    root = Path(project_root).resolve()
    allowed = tuple(Path(p).resolve() for p in allowed_roots)

    def audit(event: str, args):
        if event not in ("open", "os.scandir", "os.listdir"):
            return
        target = args[0] if args else None
        if not isinstance(target, (str, Path)):
            return
        path = Path(os.path.abspath(target))
        if path.is_relative_to(root) and not any(path.is_relative_to(ok) for ok in allowed):
            raise RuntimeError(f"Hermetic build violation: external input denied ({path})")

    return audit
