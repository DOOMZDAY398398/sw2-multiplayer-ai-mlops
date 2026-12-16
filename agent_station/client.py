"""Cross-machine project journal client using system OpenSSH and Python stdlib.

Configure connection targets via environment variables:
  STATION_HOST      Remote SSH host (e.g. station.example.com)
  STATION_USER      Remote SSH user (default: station)
  STATION_HOST_KEY  Pinned Ed25519 host public key line
"""

import argparse
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import uuid

BASE = Path(os.environ.get("STATION_CLIENT_HOME", Path.home() / ".agent-station"))
CONFIG = BASE / "config.json"
HOST = os.environ.get("STATION_HOST", "station.example.com")
USER = os.environ.get("STATION_USER", "station")
HOST_KEY = os.environ.get("STATION_HOST_KEY", "ssh-ed25519 <PINNED_SERVER_HOST_PUBLIC_KEY>")
REPORT = "STATION_FEED.md"
TITLES = {"update": "Progress", "changes": "File Changes", "permissions": "Permissions"}
SOURCE_TYPES = {".py", ".cs", ".ps1", ".sh", ".html", ".css", ".js", ".md"}
GROUPS = {
    "server_analytics": "Server Analytics",
    "ai_arena": "AI Arena & MLOps",
    "agent_station": "Coordination Hub",
    "docs": "Documentation",
}


def write_file(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", dir=path.parent, encoding="utf-8", delete=False) as tmp:
        tmp.write(content)
    os.replace(tmp.name, path)


def remote(key, verb, data=None):
    win_ssh = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "OpenSSH", "ssh.exe")
    ssh = win_ssh if os.name == "nt" and os.path.exists(win_ssh) else "ssh"
    known_hosts = (BASE / "known_hosts").as_posix()
    known_hosts_arg = f'"{known_hosts}"' if " " in known_hosts else known_hosts
    cmd = [
        ssh, "-F", "NUL" if os.name == "nt" else "/dev/null", "-T",
        "-o", "BatchMode=yes", "-o", "IdentitiesOnly=yes", "-o", "ConnectTimeout=8",
        "-o", "StrictHostKeyChecking=yes", "-o", "HostKeyAlgorithms=ssh-ed25519",
        "-o", "UserKnownHostsFile=" + known_hosts_arg,
        "-i", str(key), f"{USER}@{HOST}", verb,
    ]
    quiet = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
    proc = subprocess.run(cmd, input=json.dumps(data or {}).encode(), capture_output=True, timeout=25, **quiet)
    if proc.returncode:
        raise RuntimeError(proc.stderr.decode("utf-8", "replace").strip() or "SSH connection failed")
    return json.loads(proc.stdout)


def configure(project, key, device):
    project, key = Path(project).resolve(), Path(key).expanduser().resolve()
    if not project.is_dir() or not key.is_file():
        raise ValueError("Project directory or device private key not found")
    BASE.mkdir(mode=0o700, parents=True, exist_ok=True)
    write_file(BASE / "known_hosts", f"{HOST} {HOST_KEY}\n")
    if remote(key, "who")["device"] != device:
        raise ValueError("Server returned a mismatched device identity")
    write_file(CONFIG, json.dumps({"device": device, "root": str(project), "key": str(key)}, ensure_ascii=False))


def fingerprint(root, groups=None):
    watch = groups if groups is not None else GROUPS
    snapshot = {}
    for rel, group in watch.items():
        directory = Path(root) / rel
        if not directory.is_dir():
            continue
        # Only track immediate source files; excludes saves, keys, logs and archives.
        for f in directory.iterdir():
            if f.name.startswith(".") or f.suffix.lower() not in SOURCE_TYPES or not f.is_file() or f.is_symlink():
                continue
            try:
                digest = hashlib.sha256(f.read_bytes()).hexdigest()
            except FileNotFoundError:
                continue
            snapshot[f.relative_to(root).as_posix()] = [group, digest]
    return snapshot


def describe(old, new):
    groups = {}
    for name in sorted(old.keys() | new.keys()):
        if old.get(name) == new.get(name):
            continue
        group = (new.get(name) or old[name])[0]
        action = "added" if name not in old else "removed" if name not in new else "modified"
        groups.setdefault(group, []).append((action, Path(name).name))
    chunks = []
    for group, changes in groups.items():
        examples = ", ".join(f"{a} {n[:65]}" for a, n in changes[:4])
        chunks.append(f"{group}: {len(changes)} file(s) changed ({examples})")
    return "; ".join(chunks)


def local_time(stamp):
    return dt.datetime.fromisoformat(stamp).astimezone(dt.timezone(dt.timedelta(hours=8))).strftime("%m-%d %H:%M")


def report(data, devices=("WORKSTATION_A", "WORKSTATION_B")):
    now = dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).strftime("%Y-%m-%d %H:%M")
    lines = [
        f"# {' ↔ '.join(devices)} · Project Station",
        "",
        f"Last synced at {now} (UTC+8).",
        "",
        "## Device Scope",
        "",
    ]
    perms = {p["device"]: p for p in data["permissions"]}
    for device in devices:
        p = perms.get(device)
        lines.append(f"- **{device}** — " + (f"{p['body']} ({local_time(p['time'])})" if p else "Not declared."))
    lines += ["", "## Recent Events", ""]
    for e in reversed(data["events"]):
        lines += [f"### #{e['id']} · {e['device']} · {TITLES[e['kind']]} · {local_time(e['time'])}", ""]
        lines.extend("> " + line for line in e["body"].splitlines())
        lines.append("")
    if not data["events"]:
        lines.append("No events yet.")
    return "\n".join(lines) + "\n"


def sync(cfg):
    root, key = Path(cfg["root"]), cfg["key"]
    with sqlite3.connect(BASE / "local.sqlite", timeout=35) as db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("CREATE TABLE IF NOT EXISTS state (id INTEGER PRIMARY KEY, snapshot TEXT, generation INTEGER)")
        old = db.execute("SELECT snapshot,generation FROM state WHERE id=1").fetchone()
        new = fingerprint(root)
        if old:
            change = describe(json.loads(old[0]), new)
            if change:
                nonce = str(uuid.uuid5(uuid.NAMESPACE_URL, cfg["root"] + str(old[1]) + json.dumps(new, sort_keys=True)))
                remote(key, "post", {"kind": "changes", "body": change[:2300], "nonce": nonce})
        generation = (old[1] + 1) if old and json.loads(old[0]) != new else (old[1] if old else 0)
        db.execute("INSERT OR REPLACE INTO state VALUES(1,?,?)", (json.dumps(new, sort_keys=True), generation))
        data = remote(key, "read")
        if data["device"] != cfg["device"]:
            raise ValueError("Device identity changed unexpectedly")
        write_file(root / REPORT, report(data))
    return data


def main():
    p = argparse.ArgumentParser(description="Cross-machine multi-agent project journal client")
    sub = p.add_subparsers(dest="action", required=True)
    setup = sub.add_parser("configure")
    setup.add_argument("device")
    setup.add_argument("project")
    setup.add_argument("key")
    for name in ("post", "permissions"):
        sub.add_parser(name).add_argument("text")
    sub.add_parser("sync")
    history = sub.add_parser("history")
    history.add_argument("--after", type=int, default=0)
    args = p.parse_args()
    if args.action == "configure":
        configure(args.project, args.key, args.device)
        return
    cfg = json.loads(CONFIG.read_text(encoding="utf-8"))
    if args.action == "history":
        for e in remote(cfg["key"], "read", {"after": args.after})["events"]:
            print(f"#{e['id']} {local_time(e['time'])} {e['device']} {e['body']}")
        return
    if args.action in ("post", "permissions"):
        receipt = remote(
            cfg["key"],
            "post",
            {
                "kind": "update" if args.action == "post" else "permissions",
                "body": args.text,
                "nonce": str(uuid.uuid4()),
            },
        )
        label = "Registered " + receipt["version"] if "version" in receipt else "Posted"
        print(f"{label} · #{receipt['id']} · {receipt['device']}", flush=True)
    data = sync(cfg)
    print(f"{data['device']} · {len(data['events'])} recent events · {Path(cfg['root']) / REPORT}")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError, sqlite3.Error) as error:
        print(f"Station error: {error}", file=sys.stderr)
        sys.exit(1)
