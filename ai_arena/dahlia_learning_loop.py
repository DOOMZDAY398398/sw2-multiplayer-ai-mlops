"""Champion/Challenger model promotion gate, stratified A/B allocation & auto-rollback."""

from collections import defaultdict
from contextlib import closing
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import math
from pathlib import Path
import sqlite3
from statistics import mean, stdev
import threading
import time
from uuid import uuid4

from ai_arena.dahlia_learn import (
    BASELINE,
    BOT_ROLES,
    atomic,
    key_for,
    learn_report,
    make_model,
    notes_for,
    publish_model,
    read_json,
    save,
    save_report,
    trace_count,
)

MIN_NEW = 15
MIN_PAIRS = 12
MAX_PAIRS = 30
DEADLINE_DAYS = 14
MIN_KILLS = 3
MIN_SHOTS = 8
MIN_IN_SHOTS = 10
FAIL_STREAK = 3
KILL_DELTA = 0.08
HIT_TOLERANCE = 0.03
UTC_PLUS_8 = timezone(timedelta(hours=8))


def initial_state():
    return {
        "current": BASELINE,
        "previous": None,
        "candidate": None,
        "queued": None,
        "last_training_rounds": 0,
        "night": None,
        "promoted_at": None,
        "promotion": None,
        "health_epoch": "initial",
        "evaluation": None,
    }


def pointer(path):
    return initial_state() | read_json(Path(path) / "current.json", {})


def wire_for(path, version, candidate=None):
    if version == BASELINE:
        return "P3B1|baseline\n"
    raw = (Path(path) / f"wire-{version}.txt").read_bytes()
    if not raw.startswith(f"P3B1|{version}\n".encode()) or (
        candidate and sha256(raw).hexdigest() != candidate["sha256"]
    ):
        raise ValueError("Model wire integrity check failed")
    return raw.decode("utf-8")


def stage(path, slot, output, *, trial=True, target=0, map_id=None, practice_sha256=None):
    """Pin an immutable A/B arm assignment & SHA-256 verified wire file before match start."""
    path, output = Path(path), Path(output)
    state = pointer(path)
    candidate = state["candidate"] if trial else None
    if candidate:
        sequence = candidate["version"]
        if practice_sha256:
            sequence += f"|practice={practice_sha256}"
        if map_id in range(1, 6):
            sequence += f"|map={map_id}|target={target}"
        with closing(sqlite3.connect(path / "allocation.sqlite3", timeout=5)) as db, db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS slot_sequence (trial TEXT, slot INTEGER, n INTEGER, PRIMARY KEY(trial,slot))"
            )
            db.execute(
                """INSERT INTO slot_sequence VALUES (?,?,1)
                   ON CONFLICT(trial,slot) DO UPDATE SET n=n+1""",
                (sequence, slot),
            )
            n = db.execute(
                "SELECT n FROM slot_sequence WHERE trial=? AND slot=?",
                (sequence, slot),
            ).fetchone()[0]
        use_candidate = (n + slot) % 2 == 0
    else:
        use_candidate = False
    version = candidate["version"] if use_candidate else state["current"]
    assignment = {
        "version": version,
        "arm": "candidate" if use_candidate else "current",
        "trial": candidate["version"] if candidate else None,
        "health_epoch": state["health_epoch"],
        "assigned_at": time.time(),
    }
    if practice_sha256:
        assignment["practice_sha256"] = practice_sha256
    if candidate:
        assignment["policy"] = "base"
    wire = None
    if version == BASELINE:
        wire = None if not candidate and not state["previous"] else "P3B1|baseline\n"
    else:
        try:
            raw = (path / f"wire-{version}.txt").read_bytes()
            wire = raw.decode("utf-8")
            if not wire.startswith(f"P3B1|{version}\n") or (
                use_candidate and sha256(raw).hexdigest() != candidate["sha256"]
            ):
                wire = None
        except (OSError, ValueError):
            pass
        if wire is None:
            wire = f"ERROR|{version}\n"
        else:
            assignment["wire_sha256"] = sha256(raw).hexdigest()
    if wire is not None:
        atomic(output / "learning.txt", wire)
        save(output / "learning-assignment.json", assignment)
    return assignment


def publish_current(path, version):
    path = Path(path)
    wire = "P3B1|baseline\n" if version == BASELINE else (path / f"wire-{version}.txt").read_text("utf-8")
    atomic(path / "current-wire.txt", wire)


def eligible(row):
    if row.get("selfplay"):
        return None
    ls = row.get("learning") or {}
    ident = row.get("opponent_identity") or {}
    role = row.get("role")
    if not (
        ls.get("loaded")
        and role
        and ident.get("role") == role
        and role not in BOT_ROLES
        and row.get("paired")
        and row.get("started")
        and row.get("reason") in ("leave", "end")
        and row.get("captureFailed") is False
        and not row.get("netLost")
        and row.get("startingStock")
        and min(row["startingStock"]) > 0
        and row.get("map", "") in {f"Multiplayer_map{x:02}" for x in range(1, 6)}
    ):
        return None
    rules = row.get("combat_rules") or []
    if any(event.get("rules", {}).get("focus") or event.get("rules", {}).get("blocked") for event in rules):
        return None
    a, b = row.get("score", (0, 0))
    shots, hits = row.get("shots", 0), row.get("direct", 0)
    if a + b < MIN_KILLS or shots < MIN_SHOTS or hits > shots:
        return None
    inbound = row.get("learning_inbound") or {}
    ishots, ihits = inbound.get("shots", 0), inbound.get("hits", 0)
    incoming = ihits / ishots if ishots >= MIN_IN_SHOTS and ihits <= ishots else None
    return (a / (a + b), hits / shots, incoming)


def human_win(row):
    if row.get("selfplay"):
        return None
    ls = row["learning"]
    role = row.get("role")
    if not (
        ls.get("loaded")
        and role
        and role not in BOT_ROLES
        and (row.get("opponent_identity") or {}).get("role") == role
        and row.get("started")
        and row.get("paired")
        and not row.get("netLost")
        and row.get("reason") in ("leave", "end")
        and row.get("captureFailed") is False
        and row.get("startingStock")
        and min(row["startingStock"]) > 0
    ):
        return None
    a, b = row.get("score", (0, 0))
    return a / (a + b) if a + b >= MIN_KILLS else None


def compare(rows, trial, notes):
    groups = defaultdict(lambda: {"current": [], "candidate": []})
    for row in rows:
        tag = row["learning"]
        if tag.get("trial") != trial["version"] or tag.get("arm") not in ("current", "candidate"):
            continue
        arm = tag["arm"]
        if tag.get("version") != (trial["version"] if arm == "candidate" else trial["base"]):
            continue
        values = eligible(row)
        if values is not None:
            k = (key_for(row["role"], notes), row["map"], row.get("policy", "base"), tag.get("practice_sha256"))
            groups[k][arm].append(values)
    totals = [sum(len(x[arm]) for x in groups.values()) for arm in ("current", "candidate")]
    pairs = [(a, b) for x in groups.values() for a, b in zip(x["current"], x["candidate"])]
    data = {"pairs": len(pairs), "current_n": totals[0], "candidate_n": totals[1]}
    if not pairs:
        return data
    both = [x for x in pairs if x[0][2] is not None and x[1][2] is not None]
    for i, label in enumerate(("current", "candidate")):
        data[label] = [mean(x[i][j] for x in pairs) for j in range(2)] + [
            mean(x[i][2] for x in both) if both else None
        ]
    ds = [b[0] - a[0] for a, b in pairs]
    delta = mean(ds)
    se = stdev(ds) / math.sqrt(len(ds)) if len(ds) > 1 else None
    data["kill_delta"] = delta
    data["kill_ci"] = [delta - 2.3 * se, delta + 2.3 * se] if se is not None else None
    return data


def metrics_text(data):
    text = f"current={data['current_n']}, candidate={data['candidate_n']}, matched_pairs={data['pairs']}. "
    if data["pairs"]:
        for arm in ("current", "candidate"):
            kill, hit, incoming = data[arm]
            text += f"{arm}(kill={kill:.1%}, hit={hit:.1%}" + (
                f", incoming={incoming:.1%}) " if incoming is not None else ") "
            )
        if data["kill_ci"]:
            lo, hi = data["kill_ci"]
            text += f"delta={100 * data['kill_delta']:+.1f}pp, CI=[{100 * lo:+.1f}, {100 * hi:+.1f}]pp."
    return text


def night_due(local, cfg, state):
    return cfg["enabled"] and local.hour >= cfg["night_hour"] and state["night"] != local.date().isoformat()


class Learning:
    def __init__(self, source, output, live_notes=lambda: {}, stats_files=lambda: None, trainer=make_model):
        self.source, self.path = Path(source), Path(output)
        self.live_notes, self.stats_files, self.trainer = live_notes, stats_files, trainer
        self.path.mkdir(parents=True, exist_ok=True)
        self.guard = threading.RLock()
        self.training = threading.Lock()
        self.error = None

    def config(self):
        return {"enabled": True, "new_rounds": MIN_NEW, "night_hour": 3} | read_json(self.path / "config.json", {})

    def record(self, kind, reply):
        save_report(self.path, kind, reply)

    def status(self, report_limit=None):
        with self.guard:
            state = pointer(self.path)
            paths = sorted((self.path / "reports").glob("*.json"), reverse=True)
            return {
                **state,
                "training": self.training.locked(),
                "error": self.error,
                "reports": [read_json(p, {}) for p in paths[:report_limit]],
            }

    def rollback(self, reason="manual_rollback"):
        with self.guard:
            state = pointer(self.path)
            if not state["previous"]:
                if not state["candidate"]:
                    raise ValueError("No previous model available for rollback.")
                self.record("rollback", f"{reason}: stopped candidate {state['candidate']['version']}.")
            else:
                old, new = state["current"], state["previous"]
                publish_current(self.path, new)
                state.update(current=new, previous=None, promotion=None, promoted_at=None)
                self.record("rollback", f"{reason}: rolled back from {old} to {new}.")
            state.update(candidate=None, queued=None, evaluation=None, health_epoch=uuid4().hex)
            save(self.path / "current.json", state)
            return self.status()

    def evaluate(self, rows, now=None):
        now = time.time() if now is None else now
        with self.guard:
            rows = [r for r in rows if not r.get("selfplay")]
            state = pointer(self.path)
            trial = state["candidate"]
            current_rows = [
                r
                for r in rows
                if r["learning"]["version"] == state["current"]
                and r["learning"].get("health_epoch") == state["health_epoch"]
                and r["learning"]["arm"] == "current"
            ]
            if (
                state["current"] != BASELINE
                and state["previous"]
                and len(current_rows) >= FAIL_STREAK
                and not any(r["learning"]["loaded"] for r in current_rows[-FAIL_STREAK:])
            ):
                return self.rollback("3 consecutive load failures on promoted model")
            values = [
                (r, v)
                for r in current_rows
                if state.get("promoted_at") and r["closed_at"] >= state["promoted_at"] and (v := human_win(r)) is not None
            ]
            if state["previous"] and len(values) >= 6 and state["promotion"]:
                base = state["promotion"]["candidate"][0]
                a, b = (mean(v for _, v in window) for window in (values[-6:-3], values[-3:]))
                if max(a, b) <= base - 0.20:
                    return self.rollback(f"post-promotion kill share dropped to {a:.1%}, {b:.1%} vs {base:.1%}")
            if not trial:
                return state
            notes, _ = notes_for(self.source, self.live_notes())
            comparison = compare(rows, trial, notes)
            failed = [
                r["learning"]["loaded"]
                for r in rows
                if r["learning"].get("trial") == trial["version"] and r["learning"]["arm"] == "candidate"
            ][-FAIL_STREAK:]
            result = None
            if len(failed) == FAIL_STREAK and not any(failed):
                result = "rejected_load_failure"
            elif comparison["pairs"] >= MIN_PAIRS:
                kill, hit, incoming = (
                    0 if a is None or b is None else b - a
                    for a, b in zip(comparison["current"], comparison["candidate"])
                )
                lo, hi = comparison["kill_ci"]
                if kill >= KILL_DELTA and lo > 0 and hit >= -HIT_TOLERANCE and incoming <= HIT_TOLERANCE:
                    result = "promoted"
                elif hi < 0 or hit < -0.08 or incoming > 0.08:
                    result = "rejected_regression"
            if not result and (comparison["pairs"] >= MAX_PAIRS or now - trial["started_at"] >= DEADLINE_DAYS * 86400):
                result = "rejected_inconclusive"
            snapshot = {"version": trial["version"], **comparison, "result": result or "continuing"}
            if snapshot != state["evaluation"]:
                state["evaluation"] = snapshot
                if result == "promoted":
                    publish_current(self.path, trial["version"])
                    state.update(
                        current=trial["version"],
                        previous=state["current"],
                        promoted_at=now,
                        promotion=comparison,
                        health_epoch=uuid4().hex,
                    )
                if result:
                    queued = state.pop("queued", None)
                    state["queued"] = None
                    state["candidate"] = (queued | {"base": state["current"], "started_at": now}) if queued else None
                save(self.path / "current.json", state)
                self.record("evaluation", f"candidate={trial['version']} | {metrics_text(comparison)} | {result or 'continuing'}")
            return state

    def tick(self, *, now=None, train=False, count=None, rows=()):
        now = time.time() if now is None else now
        state = self.evaluate(rows, now)
        cfg = self.config()
        if not cfg["enabled"]:
            return state
        local = datetime.fromtimestamp(now, UTC_PLUS_8)
        nightly = night_due(local, cfg, state)
        count = trace_count(self.source) if count is None else count
        if not (train or nightly or count - state["last_training_rounds"] >= cfg["new_rounds"]):
            return state
        if not self.training.acquire(blocking=False):
            return state
        try:
            model = self.trainer(self.source, self.live_notes(), self.stats_files())
            with self.guard:
                new = pointer(self.path)
                if (
                    new["health_epoch"] != state["health_epoch"]
                    or new["current"] != state["current"]
                    or new["last_training_rounds"] > state["last_training_rounds"]
                    or new["night"] != state["night"]
                ):
                    return new
                artifact = publish_model(self.path, model)
                new["last_training_rounds"] = count
                if nightly:
                    new["night"] = local.date().isoformat()
                pending = bool(new["candidate"])
                if artifact["usable"]:
                    if pending:
                        new["queued"] = artifact
                    else:
                        new["candidate"] = artifact | {"base": new["current"], "started_at": now}
                        new["evaluation"] = None
                save(self.path / "current.json", new)
                self.record("learn", learn_report(model))
                self.error = None
                return new
        finally:
            self.training.release()
