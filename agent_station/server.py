"""Fixed OpenSSH command for a cross-machine multi-agent project journal.

Each workstation authenticates with a dedicated Ed25519 SSH key bound to a
restricted forced command, sharing an append-only SQLite event log and an
idempotent transactional patch-version ledger.
"""

import base64
import contextlib
import datetime as dt
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
import tempfile

HOME = Path(os.environ.get("STATION_HOME", "/var/lib/agent-station"))
APP = os.environ.get("STATION_APP", "/opt/agent-station/server.py")
DEVICES = tuple(os.environ.get("STATION_DEVICES", "WORKSTATION_A,WORKSTATION_B").split(","))
VERSION_LINE = os.environ.get("STATION_VERSION_LINE", "0.5")
POLICY_NONCE = os.environ.get("STATION_POLICY_NONCE", "owner-release-rules-policy")
FIX_PREFIX = "修复登记"


def key_line(device, public):
    fields = public.split()
    if len(fields) < 2 or fields[0] != "ssh-ed25519":
        raise ValueError("Expected an Ed25519 public key")
    raw = base64.b64decode(fields[1], validate=True)
    if len(raw) != 51 or raw[:19] != bytes.fromhex("0000000b") + b"ssh-ed25519" + bytes.fromhex("00000020"):
        raise ValueError("Invalid public key")
    return f'restrict,command="/usr/bin/python3 -I {APP} {device}" ssh-ed25519 {fields[1]} station-{device}'


def pair(public, device=None, home=None):
    import fcntl

    target_device = device or (DEVICES[1] if len(DEVICES) > 1 else DEVICES[0])
    line = key_line(target_device, public)
    directory = Path(home or HOME) / ".ssh"
    keys = directory / "authorized_keys"
    with (directory / "pair.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        lines = keys.read_text().splitlines()
        if not any(item.endswith(" station-invite") for item in lines):
            raise ValueError("Invitation already redeemed")
        keep = [item for item in lines if not item.endswith(" station-invite")]
        with tempfile.NamedTemporaryFile("w", dir=directory, delete=False) as tmp:
            tmp.write("\n".join(keep + [line]) + "\n")
            tmp.flush()
            os.fsync(tmp.fileno())
        os.replace(tmp.name, keys)
    return {"paired": target_device}


def request():
    raw = sys.stdin.buffer.read(12001)
    if len(raw) > 12000:
        raise ValueError("Message too long")
    obj = json.loads(raw)
    if not isinstance(obj, dict):
        raise ValueError("Expected a JSON object")
    return obj


def register_fix(db, device, body, version_line=None):
    series = version_line or VERSION_LINE
    fields = [field.strip() for field in body[len(FIX_PREFIX):].split("|")]
    if len(fields) != 5 or not all(fields):
        raise ValueError("Expected format: 修复登记 ID | component | change | verification | deployment")
    fix_id, component, change, verification, deployment = fields
    if not re.fullmatch(r"[a-z0-9][a-z0-9._-]{2,79}", fix_id):
        raise ValueError("Invalid fix ID")
    brief = f"{component}\n修复：{change}\n验证：{verification}\n部署：{deployment}\n修复 ID：{fix_id}"
    with db:
        db.execute("BEGIN IMMEDIATE")
        db.execute(
            """CREATE TABLE IF NOT EXISTS releases(
            fix_id TEXT PRIMARY KEY, series TEXT NOT NULL, patch INTEGER NOT NULL,
            event_id INTEGER NOT NULL UNIQUE REFERENCES events(id), UNIQUE(series,patch))"""
        )
        existing = db.execute(
            """SELECT r.series,r.patch,e.id,e.device,e.body
            FROM releases r JOIN events e ON e.id=r.event_id WHERE r.fix_id=?""",
            (fix_id,),
        ).fetchone()
        if existing:
            version = f"{existing['series']}.{existing['patch']}"
            if existing["body"] != f"{version} · {brief}":
                raise ValueError(f"Fix ID already registered as {version} with different details")
            return {"id": existing["id"], "device": existing["device"], "version": version}
        patch = db.execute(
            "SELECT COALESCE(MAX(patch),0)+1 FROM releases WHERE series=?",
            (series,),
        ).fetchone()[0]
        version = f"{series}.{patch}"
        stamp = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
        event_id = db.execute(
            "INSERT INTO events(device,kind,body,time,nonce) VALUES(?,?,?,?,?)",
            (device, "update", f"{version} · {brief}", stamp, "fix:" + fix_id),
        ).lastrowid
        db.execute(
            "INSERT INTO releases(fix_id,series,patch,event_id) VALUES(?,?,?,?)",
            (fix_id, series, patch, event_id),
        )
    return {"id": event_id, "device": device, "version": version}


def handle(device, command, payload=None, *, home=None, devices=None, version_line=None):
    allowed = tuple(devices) if devices is not None else DEVICES
    base_home = Path(home) if home is not None else HOME
    if device == "invite" and command == "pair":
        data = request() if payload is None else payload
        return pair(data["public"], home=base_home)
    if device not in allowed:
        raise ValueError("Unauthorized device")
    if command == "who":
        return {"device": device}
    db_path = base_home / "data" / "journal.sqlite"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with contextlib.closing(sqlite3.connect(db_path, timeout=15)) as db:
        db.row_factory = sqlite3.Row
        db.execute(
            """CREATE TABLE IF NOT EXISTS events(
            id INTEGER PRIMARY KEY, device TEXT NOT NULL, kind TEXT NOT NULL,
            body TEXT NOT NULL, time TEXT NOT NULL, nonce TEXT NOT NULL,
            UNIQUE(device, nonce))"""
        )
        if command == "read":
            data = request() if payload is None else payload
            after = data.get("after")
            if after is not None and (type(after) is not int or after < 0):
                raise ValueError("Invalid cursor")
            if after is None:
                rows = list(reversed(db.execute("SELECT * FROM events ORDER BY id DESC LIMIT 60").fetchall()))
                policy = db.execute(
                    "SELECT * FROM events WHERE device=? AND nonce=?",
                    (allowed[0], POLICY_NONCE),
                ).fetchone()
                if policy and all(row["id"] != policy["id"] for row in rows):
                    rows.insert(0, policy)
            else:
                rows = db.execute("SELECT * FROM events WHERE id>? ORDER BY id LIMIT 100", (after,)).fetchall()
            perms = db.execute(
                """SELECT e.device,e.body,e.time FROM events e JOIN
                (SELECT device, MAX(id) AS id FROM events WHERE kind='permissions' GROUP BY device) p
                ON e.id=p.id"""
            ).fetchall()
            return {
                "device": device,
                "permissions": [dict(p) for p in perms],
                "events": [{k: r[k] for k in ("id", "device", "kind", "body", "time")} for r in rows],
            }
        if command != "post":
            raise ValueError("Unknown operation")
        data = request() if payload is None else payload
        kind, body, nonce = data["kind"], data["body"], data["nonce"]
        if kind not in ("update", "permissions", "changes") or not isinstance(body, str):
            raise ValueError("Invalid entry")
        if not 0 < len(body.strip()) <= 2400 or not re.fullmatch(r"[a-zA-Z0-9-]{12,80}", nonce):
            raise ValueError("Invalid entry length or ID")
        if any(ord(c) < 32 and c != "\n" for c in body):
            raise ValueError("Invalid control character")
        if kind == "update" and (body.strip() == FIX_PREFIX or body.strip().startswith(FIX_PREFIX + " ")):
            return register_fix(db, device, body.strip(), version_line=version_line)
        with db:
            db.execute(
                "INSERT OR IGNORE INTO events(device,kind,body,time,nonce) VALUES(?,?,?,?,?)",
                (device, kind, body.strip(), dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"), nonce),
            )
            saved = db.execute(
                "SELECT id,kind,body FROM events WHERE device=? AND nonce=?",
                (device, nonce),
            ).fetchone()
            if saved["kind"] != kind or saved["body"] != body.strip():
                raise ValueError("Entry ID already used")
        return {"id": saved["id"], "device": device}


if __name__ == "__main__":
    os.umask(0o077)
    try:
        command = os.environ.get("SSH_ORIGINAL_COMMAND", "")
        print(json.dumps(handle(sys.argv[1], command), ensure_ascii=True))
    except (ValueError, KeyError, TypeError, sqlite3.Error, OSError) as error:
        sys.exit(f"Station: {error}")
