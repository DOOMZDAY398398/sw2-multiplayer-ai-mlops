"""Offline spatial-temporal count-based transition & movement prediction models.

Discretizes player combat trajectories into (4, 3, 4) 3D voxel cells, learns
empirical movement transition distributions across 0.5s / 1.0s / 1.5s horizons,
identifies dwell-time hotspots and choke points, and compiles compact runtime
wire projections verified by SHA-256.
"""

import argparse
from bisect import bisect_left
from collections import Counter, defaultdict
from contextlib import closing
from datetime import datetime, timezone
from hashlib import sha256
import json
import math
from pathlib import Path
import re
import sqlite3
import time
from uuid import uuid4

UTC = timezone.utc
HERE = Path(__file__).resolve().parent
TRACE_DB = "battle-traces.sqlite3"
MAPS = dict(enumerate(("血染黄沙", "丛林风光", "冰封山谷", "热浪滚滚", "废弃空间站"), 1))
BOT_ROLES = {30, 31, 104}
GRID = (4, 3, 4)
HORIZONS = (0.5, 1.0, 1.5)
MIN_CELL = 12
MIN_PROFILE = 20
WEAPONS = {25: "毒枪", 26: "刀", 27: "黑狙", 31: "流星", 33: "碎地者"}
DAMAGE_IDS = {"灵魂猎手": 25, "觅血刃": 26, "黑曜石": 27, "流星": 31, "碎地者": 33}
BASELINE = "baseline"
SUFFIX_RE = re.compile(r"\s*(?:ipad|pc|手机|mobile)$", re.I)


def read_json(path, default=None):
    try:
        return json.loads(Path(path).read_text("utf-8"))
    except (OSError, ValueError):
        return {} if default is None else default


def note_title(note):
    text = str(note or "").strip()
    return SUFFIX_RE.sub("", text).strip() or text


def atomic(path, text):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + "." + uuid4().hex + ".tmp")
    tmp.write_text(text, "utf-8", newline="\n")
    for attempt in range(5):
        try:
            tmp.replace(path)
            return
        except PermissionError:
            if attempt == 4:
                raise
            time.sleep(0.02)


def save(path, data):
    atomic(path, json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n")


def save_report(output, kind, text):
    now = datetime.now(UTC)
    rid = now.strftime("%Y%m%dt%H%M%S%f") + "-" + uuid4().hex[:6]
    report = {"id": rid, "kind": kind, "at": now.isoformat(timespec="seconds"), "text": text}
    save(Path(output) / "reports" / (rid + ".json"), report)
    return report


def stamp(t):
    return datetime.fromtimestamp(t, UTC).isoformat(timespec="seconds") if t else None


def grid(p):
    return ",".join(str(math.floor(v / w)) for v, w in zip(p, GRID))


def center(key):
    return [(int(k) + 0.5) * w for k, w in zip(key.split(","), GRID)]


def movement(p, q, dt):
    x, z = q[0] - p[0], q[2] - p[2]
    if math.hypot(x, z) < dt * 1.5:
        return None
    return ("x+" if x > 0 else "x-") if abs(x) >= abs(z) else ("z+" if z > 0 else "z-")


def key_for(role, notes):
    note = note_title(notes.get(str(role), ""))
    return ("n:" + note.casefold()) if note else f"i:{role}"


def notes_for(source, notes=None):
    if isinstance(notes, dict):
        return notes, "injected"
    paths = sorted((Path(source) / "evidence/players").glob("account-notes-*.json"))
    return (read_json(paths[-1], {}).get("notes", {}), "local_snapshot") if paths else ({}, "none")


def db_open(source, db_name=TRACE_DB):
    path = Path(source) / "evidence/players" / db_name
    return closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=10))


def trace_count(source):
    with db_open(source) as db:
        return db.execute(
            "SELECT COUNT(DISTINCT round_key) FROM training WHERE map BETWEEN 1 AND 5 AND mode=4"
        ).fetchone()[0]


class MapCounts:
    def __init__(self):
        self.rounds = set()
        self.frames = 0
        self.routes = defaultdict(Counter)
        self.sums = defaultdict(lambda: [0.0, 0.0, 0.0])
        self.traffic = defaultdict(Counter)
        self.camps = defaultdict(list)
        self.fights = Counter()
        self.retreats = defaultdict(Counter)
        self.spawns = defaultdict(Counter)


class Profile:
    def __init__(self):
        self.series = Counter()
        self.damage = Counter()
        self.held = Counter()
        self.shots = Counter()
        self.switches = Counter()
        self.distances = Counter()
        self.knife_distance = Counter()
        self.strafe = Counter()
        self.retreat_hp = Counter()
        self.charge_hp = Counter()
        self.skills = defaultdict(Counter)
        self.camps = defaultdict(Counter)

    def merge(self, other):
        for name in (
            "series", "damage", "held", "shots", "switches",
            "distances", "knife_distance", "strafe", "retreat_hp", "charge_hp",
        ):
            getattr(self, name).update(getattr(other, name))
        for name in ("skills", "camps"):
            for key, counts in getattr(other, name).items():
                getattr(self, name)[key].update(counts)

    @property
    def style(self):
        n = sum(self.damage.values())
        if not n:
            return None
        for weapon, style in ((26, "刀型"), (27, "黑狙型")):
            if self.damage[weapon] >= 0.60 * n:
                return style
        return "混合"


def histogram(c):
    return {str(k): v for k, v in c.most_common()}


def median(c):
    halfway = sum(c.values()) / 2
    for v, n in sorted(c.items()):
        halfway -= n
        if halfway < 0:
            return v
    return None


def mean(c):
    return round(sum(k * v for k, v in c.items()) / sum(c.values()), 2) if c else None


def profile_json(p):
    def dist(h):
        return {"n": sum(h.values()), "median": median(h), "mean": mean(h), "histogram": histogram(h)}

    return dict(
        type=p.style,
        samples=histogram(p.series),
        damage=histogram(p.damage),
        held=histogram(p.held),
        shots=histogram(p.shots),
        switch=histogram(p.switches),
        range=dist(p.distances),
        knifeRange=dist(p.knife_distance),
        strafeSeconds=dist(p.strafe),
        retreatHp=dist(p.retreat_hp),
        chargeHp=dist(p.charge_hp),
        skills={str(k): histogram(c) for k, c in p.skills.items()},
        camps={str(k): histogram(c) for k, c in p.camps.items()},
    )


def frame(tick, xyz, hp=100, weapon=-1, shots=0, distance=None, peer=None):
    return (tick * 0.02, xyz, hp, weapon, shots, distance, peer)


def decode_frames(decoded, sole_peer):
    v2 = decoded["protocol"] == 2
    for row in decoded["frames"]:
        pos = tuple(row[k] / 4 for k in "xyz")
        peer = tuple(p + row["d" + k] / 4 for p, k in zip(pos, "xyz")) if v2 and sole_peer and row["slot"] == 1 else None
        distance = math.dist(pos, peer) if peer is not None and row["peer_hp"] > 0 else (
            row["distance"] / 2 if not v2 and row["visible"] and row["distance"] != 255 else None
        )
        yield frame(row["tick"], pos, row["hp"], row["weapon"], row["shots"], distance, peer)


def sample_route(frames, counts, profile, map_id, events=()):
    times = [r[0] for r in frames]
    cells = [grid(r[1]) for r in frames]
    counts.frames += len(frames)
    if profile is not None:
        profile.series["trace_frames"] += len(frames)
    previous = None
    last_anchor = -10.0
    last_turn = None
    side_prev = 0
    start_cell = None
    camp = None
    respawns = set()
    firing = [t for t, _, _, _, shots, _, _ in frames if shots]
    for event in events:
        t = event["tick"] * 0.02
        i = bisect_left(times, t)
        k = event["kind"]
        if k == 9 and i < len(frames) and times[i] - t <= 0.45 and frames[i][2] > 0:
            respawns.add(i)
        elif profile is not None and k in (3, 4, 6):
            j = bisect_left(firing, t)
            near = any(abs(firing[n] - t) <= 2 for n in (j - 1, j) if 0 <= n < len(firing))
            key = f"{k}:{event['value']}"
            profile.skills[key]["upload_near_shot" if near else "upload_no_near_shot"] += 1
            if i < len(frames) and times[i] - t <= 0.45:
                profile.skills[key][f"upload_hp_{min(90, frames[i][2] // 10 * 10)}"] += 1
    for i, (t, p, hp, w, shots, dist, peer) in enumerate(frames):
        cell = cells[i]
        dt = t - times[i - 1] if i else 99
        previous_alive = i > 0 and 0 < dt <= 0.45 and frames[i - 1][2] > 0
        if hp <= 0 or not previous_alive:
            previous = None
            last_turn = None
            side_prev = 0
            start_cell = None
        if hp > 0:
            if dist is not None and shots:
                if profile is not None:
                    profile.distances[round(dist, 1)] += shots
                    if w == 26:
                        profile.knife_distance[round(dist, 1)] += shots
                counts.fights[cell] += shots
            if profile is not None:
                if w >= 0:
                    profile.held[w] += 1
                    profile.shots[w] += shots
                if previous_alive and 0 <= frames[i - 1][3] != w and w >= 0:
                    profile.switches[f"{frames[i - 1][3]}>{w}"] += 1
            if i in respawns or (i and frames[i - 1][2] <= 0 and dt <= 0.45):
                start_cell = cell
            if start_cell is not None and cell != start_cell:
                counts.spawns[start_cell][cell] += 1
                start_cell = None
            if previous is not None and previous != cell and abs(p[1] - frames[i - 1][1][1]) < 4:
                counts.traffic[previous][cell] += 1
            previous = cell
            if t - last_anchor >= 0.49:
                last_anchor = t
                for horizon in HORIZONS:
                    j = bisect_left(times, t + horizon - 0.051, i + 1)
                    if j == len(frames) or abs(times[j] - t - horizon) > 0.15:
                        continue
                    if any(frames[k][2] <= 0 or times[k] - times[k - 1] > 0.45 for k in range(i + 1, j + 1)):
                        continue
                    q = frames[j][1]
                    if math.dist(p, q) > 19 * horizon or abs(p[1] - q[1]) > 5:
                        continue
                    dest = cells[j]
                    keys = [cell]
                    if previous_alive and (direction := movement(frames[i - 1][1], p, dt)):
                        keys.append(cell + "@" + direction)
                    for origin in keys:
                        counts.routes[origin, horizon][dest] += 1
                        acc = counts.sums[origin, horizon, dest]
                        for axis in range(3):
                            acc[axis] += q[axis]
            if previous_alive:
                prior = frames[i - 1]
                loss = prior[2] - hp
                if peer is not None and dist is not None and prior[5] is not None:
                    px, pz = peer[0] - p[0], peer[2] - p[2]
                    vx, vz = p[0] - prior[1][0], p[2] - prior[1][2]
                    cross = px * vz - pz * vx
                    side = (1 if cross > 0 else -1) if abs(cross) > max(0.4, dist) * 0.28 and dist <= 40 else 0
                    if side and side_prev and side != side_prev:
                        if last_turn is not None and 0.2 <= t - last_turn <= 5 and profile is not None:
                            profile.strafe[round(t - last_turn, 1)] += 1
                        last_turn = t
                    if side:
                        side_prev = side
                if loss >= 3:
                    j = bisect_left(times, t + 0.8, i + 1)
                    if (
                        j < len(frames)
                        and 0.8 <= times[j] - t <= 1.05
                        and all(frames[k][2] > 0 and times[k] - times[k - 1] <= 0.45 for k in range(i + 1, j + 1))
                    ):
                        end = frames[j]
                        if dist is not None and end[5] is not None:
                            away = math.dist(end[1], peer) - dist if peer is not None else 0
                            if abs(away) >= 2 and math.dist(p, end[1]) <= 17:
                                if away > 0:
                                    dx, dz = end[1][0] - p[0], end[1][2] - p[2]
                                    sector = int((math.atan2(dz, dx) + math.pi / 8) / (math.pi / 4) // 1) % 8
                                    counts.retreats[cell][f"{cells[j]}|{sector}"] += 1
                                if profile is not None:
                                    (profile.retreat_hp if away > 0 else profile.charge_hp)[hp] += 1
        if camp is not None and (hp <= 0 or not previous_alive or math.dist(p, camp[1]) > 1.4):
            seconds = camp[3] - camp[0]
            if seconds >= 2:
                counts.camps[camp[2]].append(seconds)
                if profile is not None:
                    profile.camps[map_id][camp[2]] += 1
            camp = None
        if hp > 0:
            camp = (camp[0], camp[1], camp[2], t) if camp is not None else (t, p, cell, t)
    if camp and camp[3] - camp[0] >= 2:
        counts.camps[camp[2]].append(camp[3] - camp[0])
        if profile is not None:
            profile.camps[map_id][camp[2]] += 1


def map_json(m):
    routes = defaultdict(dict)
    for (cell, h), c in m.routes.items():
        n = sum(c.values())
        if n < 3:
            continue
        routes[cell][str(h)] = {
            "n": n,
            "to": [
                {"cell": k, "n": v, "p": round(v / n, 5), "mean": [round(s / v, 3) for s in m.sums[cell, h, k]]}
                for k, v in c.most_common()
            ],
        }
    inbound = defaultdict(Counter)
    for cell, c in m.traffic.items():
        for endpoint, n in c.items():
            inbound[endpoint][cell] += n
    gates = {}
    for cell, exits in m.traffic.items():
        entries = inbound[cell]
        entering, leaving = sum(entries.values()), sum(exits.values())
        if min(entering, leaving) >= 10 and 2 <= len(entries.keys() | exits.keys()) <= 4:
            gates[cell] = {"in": histogram(entries), "out": histogram(exits), "entries": entering, "exits": leaving}
    return {
        "rounds": len(m.rounds),
        "frames": m.frames,
        "routes": routes,
        "camps": {
            k: {"n": len(v), "seconds": round(sum(v), 2), "mean": round(sum(v) / len(v), 2)}
            for k, v in m.camps.items()
        },
        "fights": histogram(m.fights),
        "withdraw": {k: histogram(v) for k, v in m.retreats.items()},
        "spawn_first": {k: histogram(v) for k, v in m.spawns.items()},
        "crossings": {k: histogram(v) for k, v in m.traffic.items() if sum(v.values()) >= 5},
        "gate_candidates": gates,
    }


def make_model(source, notes=None, stats_files=None):
    notes, notes_source = notes_for(source, notes)
    profiles = defaultdict(Profile)
    maps = {i: MapCounts() for i in MAPS}
    trace_dates = []
    roles, rounds, protocols, frames = {}, set(), Counter(), 0
    first_row, last_row = None, None

    def role_key(role):
        return roles.setdefault(str(role), key_for(role, notes))

    with db_open(source) as db:
        records = db.execute(
            """SELECT rowid,round_key,map,created,role,peers,decoded FROM training
               WHERE map BETWEEN 1 AND 5 AND mode=4 ORDER BY rowid"""
        )
        for rowid, round_id, map_id, created, role, peers, raw in records:
            if role in BOT_ROLES:
                continue
            sole_peer = bool(peers and re.fullmatch(r"\d+", peers))
            decoded = json.loads(raw)
            obs = list(decode_frames(decoded, sole_peer))
            if not obs:
                continue
            first_row = first_row or rowid
            last_row = rowid
            rounds.add(round_id)
            protocols[decoded["protocol"]] += 1
            frames += len(obs)
            trace_dates.append(created)
            p = profiles[role_key(role)] if role else None
            if p is not None:
                p.series["uploads"] += 1
            maps[map_id].rounds.add(round_id)
            sample_route(obs, maps[map_id], p, map_id, decoded.get("events", ()))

    pool = Profile()
    types = defaultdict(Profile)
    for p in profiles.values():
        pool.merge(p)
        if p.style is not None:
            types[p.style].merge(p)
    identity = {
        "roles": roles,
        "players": {k: profile_json(p) for k, p in profiles.items()},
        "types": {k: profile_json(p) for k, p in types.items()},
        "all": profile_json(pool),
    }
    now = datetime.now(UTC)
    version = now.strftime("%Y%m%dt%H%M%S%f")
    meta = dict(
        generated=now.isoformat(timespec="seconds"),
        start=stamp(min(trace_dates, default=None)),
        end=stamp(max(trace_dates, default=None)),
        trace_start=stamp(min(trace_dates, default=None)),
        trace_end=stamp(max(trace_dates, default=None)),
        rounds=len(rounds),
        frames=frames,
        uploads=sum(protocols.values()),
        protocols=histogram(protocols),
        trace_rowids=[first_row, last_row],
        notes=notes_source,
        captures=0,
        capture_frames=0,
        duel_receipts=0,
    )
    return {
        "schema": 1,
        "version": version,
        "meta": meta,
        "grid": GRID,
        "horizons": HORIZONS,
        "maps": {str(i): map_json(m) for i, m in maps.items()},
        "profiles": identity,
    }


def runtime_text(model, min_cell=MIN_CELL, min_map_rounds=3):
    """Pipe-delimited runtime projection verified by SHA-256."""
    lines = ["P3B1|" + model["version"]]
    for map_id, m in model["maps"].items():
        if m["rounds"] < min_map_rounds:
            continue
        for cell, horizons in m["routes"].items():
            for h, row in horizons.items():
                route = row["to"][0]  # Most-supported destination, not an average across walls.
                if row["n"] >= min_cell and route["p"] >= 0.55:
                    confidence = min(0.8, route["p"] * min(1, row["n"] / (2 * min_cell)))
                    lines.append(
                        f"R|{map_id}|{cell}|{h}|{confidence:.3f}|" + ",".join(map(str, route["mean"]))
                    )
        positions = Counter({cell: n for cell, n in m["fights"].items() if n >= 12})
        for cell, row in m["gate_candidates"].items():
            positions[cell] += min(row["entries"], row["exits"])
        for origin, exits in m["spawn_first"].items():
            for cell, n in exits.items():
                if n >= 5:
                    positions[cell] += n
        for cell, n in positions.most_common(48):
            lines.append(f"O|{map_id}|{cell}|{n}")
    profiles = model["profiles"]
    personal = profiles["players"]
    pools = profiles["types"]
    for role, key in [("0", ""), *profiles["roles"].items()]:
        p = personal.get(key, {})
        style = p.get("type")
        group = pools.get(style, {})
        samples = p.get("samples", {})
        chain = (p if max(samples.get("uploads", 0), samples.get("capture_games", 0)) >= 3 else {}, group, profiles["all"])

        def metric(name):
            return next((q[name]["median"] for q in chain if q.get(name, {}).get("n", 0) >= MIN_PROFILE), None)

        trusted = p.get("samples", {}).get("deaths_with_damage", 0) >= 3
        if not trusted and group.get("samples", {}).get("deaths_with_damage", 0) < 3:
            style = profiles["all"]["type"] if profiles["all"]["samples"].get("deaths_with_damage", 0) >= 3 else None
        knife = metric("knifeRange") if style == "刀型" else None
        preferred = metric("range")
        retreat = metric("retreatHp")
        charge = metric("chargeHp")
        if any(v is not None for v in (knife, preferred, retreat, charge)):
            values = [0 if v is None else v for v in (knife, preferred, retreat, charge)]
            lines.append(f"P|{role}|{int(knife is not None)}|" + "|".join(map(str, values)))
        for map_id, camps in p.get("camps", {}).items():
            winners = [(cell, n) for cell, n in camps.items() if n >= 3][:3]
            for cell, n in winners:
                lines.append(f"C|{role}|{map_id}|{cell}|{n}")
    return "\n".join(lines) + "\n"


def learn_report(model):
    m = model["meta"]
    rows = [
        f"学习版本 {model['version']}，尚未转正。",
        f"{m['trace_start']} 至 {m['trace_end']}，{m['rounds']} 局、{m['uploads']} 份轨迹、{m['frames']} 帧。",
    ]
    for i, name in MAPS.items():
        data = model["maps"][str(i)]
        camps = data["camps"]
        if camps:
            cell, row = max(camps.items(), key=lambda x: x[1]["n"])
            if row["n"] >= 3:
                rows.append(f"{name}，网格 {cell} 有 {row['n']} 次至少 2 秒的停留，平均 {row['mean']:.1f} 秒。")
    passages = [
        (min(row["entries"], row["exits"]), i, k, row)
        for i, name in MAPS.items()
        for k, row in model["maps"][str(i)]["gate_candidates"].items()
    ]
    if passages:
        _, i, k, v = max(passages)
        rows.append(f"{MAPS[i]}，网格 {k} 记录 {v['entries']} 次进入、{v['exits']} 次离开。")
    p = model["profiles"]["all"]["range"]
    if p["n"]:
        rows.append(f"开枪时对手距离共 {p['n']} 次，中位数 {p['median']:.1f} 米。")
    return "\n".join(rows)


def publish_model(output, model, min_cell=MIN_CELL, min_map_rounds=3):
    output = Path(output)
    version = model["version"]
    save(output / f"model-{version}.json", model)
    wire = runtime_text(model, min_cell=min_cell, min_map_rounds=min_map_rounds)
    atomic(output / f"wire-{version}.txt", wire)
    return {"version": version, "sha256": sha256(wire.encode()).hexdigest(), "usable": len(wire.splitlines()) > 1}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    model = make_model(args.source)
    publish_model(args.output, model)
    report = learn_report(model)
    atomic(args.output / f"learn-{model['version']}.txt", report + "\n")
    save_report(args.output, "learn", report)
    print(report)
