"""Server-authoritative all-platform PvP statistics split by human vs AI opponents.

Records kills, deaths, sniper shots/hits, weapon held time, damage sources and kill
weapons across PC, Android and iOS without doing disk I/O under the room combat lock.
"""

from collections import Counter, defaultdict
from contextlib import closing
import json
import os
from pathlib import Path
import re
import sqlite3
import threading
import time

PVP_MODES = frozenset((4, 5, 6, 7, 9, 12))
TEAM_MODES = frozenset((5, 6, 9, 12))
SNIPER_WEAPONS = frozenset((24, 27))
MAX_HELD_STEP_SECONDS = 60.0
SNIPER_SHOT_COOLDOWN = 0.45
HIT_DEDUP_WINDOW = 0.20
FLUSH_INTERVAL = 5.0

SUFFIX_RE = re.compile(r"\s*(?:ipad|pc|手机|mobile)$", re.I)
AI_NAME_RE = re.compile(r"^(?:dahlia|达莉娅|bot)(?:\b|\s|pro|\d|$)", re.I)
MODEL_PREFIX_RE = re.compile(r"^[A-Z0-9][A-Z0-9-]*\s+")

DEFAULT_AI_BOT_ID = 104
WEAPON_NAMES = {
    24: "新月之怒",
    25: "UNCC-822 灵魂猎手",
    26: "觅血刃",
    27: "EGT-76 黑曜石",
    31: "流星",
    33: "碎地者",
}
SHORT_WEAPON_NAMES = {
    25: "毒枪",
    26: "刀",
    27: "黑狙",
    33: "碎地者",
}


def _default_ai_ids():
    ids = {12, 30, 31, DEFAULT_AI_BOT_ID}
    raw = os.environ.get("ARENA_AI_ROLE_IDS", "")
    for token in raw.split(","):
        token = token.strip()
        if token.isdecimal():
            ids.add(int(token))
    return frozenset(ids)


AI_ROLE_IDS = _default_ai_ids()


def clean_weapon_label(weapon_id=0, raw_label=""):
    """Normalize weapon IDs and combat labels to canonical display names."""
    if weapon_id:
        if weapon_id in SHORT_WEAPON_NAMES:
            return SHORT_WEAPON_NAMES[weapon_id]
        name = WEAPON_NAMES.get(weapon_id)
        if name:
            return MODEL_PREFIX_RE.sub("", name)
        return f"武器 {weapon_id}"
    text = str(raw_label or "").strip().replace("虚空冲刺", "暮光")
    if not text:
        return ""
    if "觅血刃" in text:
        return "刀"
    if "黑曜石" in text:
        return "黑狙"
    if "灵魂猎手" in text:
        return "毒枪"
    return MODEL_PREFIX_RE.sub("", text)


def is_ai_identity(player_id, name="", note=""):
    try:
        pid = int(player_id)
    except (TypeError, ValueError):
        pid = -1
    if pid in AI_ROLE_IDS:
        return True
    return bool(AI_NAME_RE.match(str(name or "").strip()) or AI_NAME_RE.match(str(note or "").strip()))


def is_ai_player(player):
    if player is None:
        return False
    return is_ai_identity(getattr(player, "user_id", -1), getattr(player, "name", ""))


def _room_opponents(room, player):
    if room is None or player is None:
        return ()
    is_team = room.mode in TEAM_MODES
    return tuple(
        other for other in room.players.values()
        if other is not player and (not is_team or other.team_id != player.team_id)
    )


def _solo_vs_bucket(room, player):
    opponents = _room_opponents(room, player)
    if not opponents:
        return None
    if any(not is_ai_player(o) for o in opponents):
        return "human"
    return "ai"


def db_path_for(player_db):
    return Path(player_db).with_name("pvp-stats.sqlite3")


def init_db(stats_db):
    stats_db = Path(stats_db)
    stats_db.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(stats_db, timeout=2)) as db, db:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA synchronous=NORMAL")
        db.executescript(
            """
            CREATE TABLE IF NOT EXISTS pvp_player_stats (
                player_id INTEGER NOT NULL,
                vs TEXT NOT NULL CHECK(vs IN ('human', 'ai')),
                games INTEGER NOT NULL DEFAULT 0,
                seconds REAL NOT NULL DEFAULT 0,
                kills INTEGER NOT NULL DEFAULT 0,
                deaths INTEGER NOT NULL DEFAULT 0,
                sniper_shots INTEGER NOT NULL DEFAULT 0,
                sniper_hits INTEGER NOT NULL DEFAULT 0,
                ai_shots_against INTEGER NOT NULL DEFAULT 0,
                ai_hits_against INTEGER NOT NULL DEFAULT 0,
                switches INTEGER NOT NULL DEFAULT 0,
                last_match INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (player_id, vs)
            );
            CREATE TABLE IF NOT EXISTS pvp_weapon_stats (
                player_id INTEGER NOT NULL,
                vs TEXT NOT NULL CHECK(vs IN ('human', 'ai')),
                label TEXT NOT NULL,
                held_ms INTEGER NOT NULL DEFAULT 0,
                damage INTEGER NOT NULL DEFAULT 0,
                kills INTEGER NOT NULL DEFAULT 0,
                shots INTEGER NOT NULL DEFAULT 0,
                hits INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (player_id, vs, label)
            );
            """
        )


def _new_player_delta():
    return {
        "games": 0,
        "seconds": 0.0,
        "kills": 0,
        "deaths": 0,
        "sniper_shots": 0,
        "sniper_hits": 0,
        "ai_shots_against": 0,
        "ai_hits_against": 0,
        "switches": 0,
        "last_match": 0,
    }


def _new_weapon_delta():
    return {"held_ms": 0, "damage": 0, "kills": 0, "shots": 0, "hits": 0}


class Tracker:
    """In-memory combat stat accumulator with background SQLite WAL flushing."""

    def __init__(self):
        self._lock = threading.Lock()
        self._db_path = None
        self._player_deltas = {}
        self._weapon_deltas = {}
        self._flusher_started = False
        self._stop_event = threading.Event()

    def configure(self, player_db, start_flusher=True):
        stats_db = db_path_for(player_db)
        init_db(stats_db)
        with self._lock:
            self._db_path = stats_db
            if start_flusher and not self._flusher_started:
                self._flusher_started = True
                self._stop_event.clear()
                thread = threading.Thread(target=self._flush_loop, name="pvp-stats-flush", daemon=True)
                thread.start()
        return stats_db

    def reset_for_tests(self):
        with self._lock:
            self._db_path = None
            self._player_deltas.clear()
            self._weapon_deltas.clear()

    def _flush_loop(self):
        while not self._stop_event.wait(FLUSH_INTERVAL):
            try:
                self.flush()
            except Exception:
                pass

    def _pdelta(self, player_id, vs, now_ts=None):
        key = (int(player_id), vs)
        entry = self._player_deltas.get(key)
        if entry is None:
            entry = _new_player_delta()
            self._player_deltas[key] = entry
        if now_ts is not None and now_ts > entry["last_match"]:
            entry["last_match"] = int(now_ts)
        return entry

    def _wdelta(self, player_id, vs, label):
        key = (int(player_id), vs, label)
        entry = self._weapon_deltas.get(key)
        if entry is None:
            entry = _new_weapon_delta()
            self._weapon_deltas[key] = entry
        return entry

    def _credit_held(self, room, player, now_mono, now_ts):
        if player is None or room is None or room.mode not in PVP_MODES:
            return
        state = player.__dict__.get("_pvp_stat_held")
        if not state:
            return
        start_mono, weapon_id, vs = state
        elapsed = now_mono - start_mono
        if 0.0 < elapsed <= MAX_HELD_STEP_SECONDS and player.user_id > 0:
            ms = int(round(elapsed * 1000))
            label = clean_weapon_label(weapon_id=weapon_id) if weapon_id else ""
            with self._lock:
                if self._db_path is None:
                    return
                self._pdelta(player.user_id, vs, now_ts)["seconds"] += elapsed
                if label and ms > 0:
                    self._wdelta(player.user_id, vs, label)["held_ms"] += ms

    def on_spawn(self, room, player, weapon_id, now_mono=None, now_ts=None):
        if room is None or player is None or room.mode not in PVP_MODES or player.user_id <= 0:
            return
        if self._db_path is None:
            return
        now_mono = time.monotonic() if now_mono is None else now_mono
        now_ts = int(time.time()) if now_ts is None else int(now_ts)
        vs = _solo_vs_bucket(room, player)
        if vs is None:
            player.__dict__.pop("_pvp_stat_held", None)
            return
        self._credit_held(room, player, now_mono, now_ts)
        player.__dict__["_pvp_stat_held"] = (now_mono, int(weapon_id or 0), vs)

        round_tag = (room.room_id, room.started_at, vs)
        seen = player.__dict__.setdefault("_pvp_stat_rounds", set())
        if round_tag not in seen:
            if len(seen) > 32:
                seen.clear()
            seen.add(round_tag)
            with self._lock:
                if self._db_path is not None:
                    self._pdelta(player.user_id, vs, now_ts)["games"] += 1

    def on_weapon_switch(self, room, player, old_weapon_id, new_weapon_id, now_mono=None, now_ts=None):
        if room is None or player is None or room.mode not in PVP_MODES or player.user_id <= 0:
            return
        if self._db_path is None or player.is_dead:
            return
        now_mono = time.monotonic() if now_mono is None else now_mono
        now_ts = int(time.time()) if now_ts is None else int(now_ts)
        self._credit_held(room, player, now_mono, now_ts)
        vs = _solo_vs_bucket(room, player)
        if vs is None:
            player.__dict__.pop("_pvp_stat_held", None)
            return
        player.__dict__["_pvp_stat_held"] = (now_mono, int(new_weapon_id or 0), vs)
        if old_weapon_id != new_weapon_id:
            with self._lock:
                if self._db_path is not None:
                    self._pdelta(player.user_id, vs, now_ts)["switches"] += 1

    def on_shot(self, room, player, weapon_id, now_mono=None, now_ts=None):
        if room is None or player is None or room.mode not in PVP_MODES or player.user_id <= 0:
            return
        if self._db_path is None or weapon_id not in SNIPER_WEAPONS:
            return
        now_mono = time.monotonic() if now_mono is None else now_mono
        now_ts = int(time.time()) if now_ts is None else int(now_ts)
        last_shot = player.__dict__.get("_pvp_stat_last_sniper", -10.0)
        if now_mono - last_shot < SNIPER_SHOT_COOLDOWN:
            return
        player.__dict__["_pvp_stat_last_sniper"] = now_mono
        player.__dict__["_pvp_stat_sniper_hit_credit"] = False
        vs = _solo_vs_bucket(room, player)
        if vs is None:
            return
        label = clean_weapon_label(weapon_id=weapon_id)
        opponents = _room_opponents(room, player)
        human_targets = [o for o in opponents if not is_ai_player(o) and o.user_id > 0]
        with self._lock:
            if self._db_path is None:
                return
            self._pdelta(player.user_id, vs, now_ts)["sniper_shots"] += 1
            if label:
                self._wdelta(player.user_id, vs, label)["shots"] += 1
            if is_ai_player(player) and len(human_targets) == 1:
                self._pdelta(human_targets[0].user_id, "ai", now_ts)["ai_shots_against"] += 1

    def on_hit(self, room, attacker, victim, attacker_type, weapon_id, damage, now_mono=None, now_ts=None):
        if (room is None or attacker is None or victim is None or attacker is victim
                or room.mode not in PVP_MODES or self._db_path is None):
            return
        if attacker.user_id <= 0:
            return
        now_mono = time.monotonic() if now_mono is None else now_mono
        now_ts = int(time.time()) if now_ts is None else int(now_ts)
        vs = "ai" if is_ai_player(victim) else "human"
        if attacker_type == 0 and weapon_id in SNIPER_WEAPONS and int(damage) > 0:
            label = clean_weapon_label(weapon_id=weapon_id)
            last_hit = attacker.__dict__.get("_pvp_stat_last_sniper_hit", -10.0)
            if now_mono - last_hit >= HIT_DEDUP_WINDOW:
                attacker.__dict__["_pvp_stat_last_sniper_hit"] = now_mono
                with self._lock:
                    if self._db_path is None:
                        return
                    self._pdelta(attacker.user_id, vs, now_ts)["sniper_hits"] += 1
                    if label:
                        self._wdelta(attacker.user_id, vs, label)["hits"] += 1
                    if is_ai_player(attacker) and not is_ai_player(victim) and victim.user_id > 0:
                        self._pdelta(victim.user_id, "ai", now_ts)["ai_hits_against"] += 1

    def on_damage(self, room, victim, attacker, label, amount, now_ts=None):
        amount = int(amount or 0)
        if (room is None or victim is None or attacker is None or attacker is victim
                or amount <= 0 or room.mode not in PVP_MODES or self._db_path is None):
            return
        if attacker.user_id <= 0:
            return
        clean = clean_weapon_label(raw_label=label)
        if not clean:
            return
        now_ts = int(time.time()) if now_ts is None else int(now_ts)
        vs = "ai" if is_ai_player(victim) else "human"
        with self._lock:
            if self._db_path is None:
                return
            self._pdelta(attacker.user_id, vs, now_ts)
            self._wdelta(attacker.user_id, vs, clean)["damage"] += amount

    def on_kill(self, room, killer, victim, kill_label="", now_mono=None, now_ts=None):
        if room is None or victim is None or room.mode not in PVP_MODES or self._db_path is None:
            return
        now_mono = time.monotonic() if now_mono is None else now_mono
        now_ts = int(time.time()) if now_ts is None else int(now_ts)
        self._credit_held(room, victim, now_mono, now_ts)
        victim.__dict__.pop("_pvp_stat_held", None)
        if killer is None or killer is victim:
            return
        clean = clean_weapon_label(raw_label=kill_label)
        killer_vs = "ai" if is_ai_player(victim) else "human"
        victim_vs = "ai" if is_ai_player(killer) else "human"
        with self._lock:
            if self._db_path is None:
                return
            if killer.user_id > 0:
                self._pdelta(killer.user_id, killer_vs, now_ts)["kills"] += 1
                if clean:
                    self._wdelta(killer.user_id, killer_vs, clean)["kills"] += 1
            if victim.user_id > 0:
                self._pdelta(victim.user_id, victim_vs, now_ts)["deaths"] += 1

    def on_player_end(self, room, player, now_mono=None, now_ts=None):
        if room is None or player is None:
            return
        now_mono = time.monotonic() if now_mono is None else now_mono
        now_ts = int(time.time()) if now_ts is None else int(now_ts)
        self._credit_held(room, player, now_mono, now_ts)
        player.__dict__.pop("_pvp_stat_held", None)

    def on_room_end(self, room, now_mono=None, now_ts=None):
        if room is None:
            return
        now_mono = time.monotonic() if now_mono is None else now_mono
        now_ts = int(time.time()) if now_ts is None else int(now_ts)
        for p in list(room.players.values()):
            self.on_player_end(room, p, now_mono=now_mono, now_ts=now_ts)

    def flush(self):
        with self._lock:
            db_path = self._db_path
            if db_path is None or (not self._player_deltas and not self._weapon_deltas):
                return
            p_batch = self._player_deltas
            w_batch = self._weapon_deltas
            self._player_deltas = {}
            self._weapon_deltas = {}
        try:
            with closing(sqlite3.connect(db_path, timeout=2)) as db, db:
                db.executemany(
                    """
                    INSERT INTO pvp_player_stats
                        (player_id, vs, games, seconds, kills, deaths,
                         sniper_shots, sniper_hits, ai_shots_against, ai_hits_against,
                         switches, last_match)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(player_id, vs) DO UPDATE SET
                        games = games + excluded.games,
                        seconds = seconds + excluded.seconds,
                        kills = kills + excluded.kills,
                        deaths = deaths + excluded.deaths,
                        sniper_shots = sniper_shots + excluded.sniper_shots,
                        sniper_hits = sniper_hits + excluded.sniper_hits,
                        ai_shots_against = ai_shots_against + excluded.ai_shots_against,
                        ai_hits_against = ai_hits_against + excluded.ai_hits_against,
                        switches = switches + excluded.switches,
                        last_match = MAX(last_match, excluded.last_match)
                    """,
                    [
                        (
                            pid, vs, d["games"], d["seconds"], d["kills"], d["deaths"],
                            d["sniper_shots"], d["sniper_hits"], d["ai_shots_against"],
                            d["ai_hits_against"], d["switches"], d["last_match"],
                        )
                        for (pid, vs), d in p_batch.items()
                    ],
                )
                db.executemany(
                    """
                    INSERT INTO pvp_weapon_stats
                        (player_id, vs, label, held_ms, damage, kills, shots, hits)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(player_id, vs, label) DO UPDATE SET
                        held_ms = held_ms + excluded.held_ms,
                        damage = damage + excluded.damage,
                        kills = kills + excluded.kills,
                        shots = shots + excluded.shots,
                        hits = hits + excluded.hits
                    """,
                    [
                        (
                            pid, vs, label, d["held_ms"], d["damage"], d["kills"],
                            d["shots"], d["hits"],
                        )
                        for (pid, vs, label), d in w_batch.items()
                    ],
                )
        except sqlite3.Error:
            with self._lock:
                for key, d in p_batch.items():
                    cur = self._player_deltas.setdefault(key, _new_player_delta())
                    for k, v in d.items():
                        cur[k] = max(cur[k], v) if k == "last_match" else cur[k] + v
                for key, d in w_batch.items():
                    cur = self._weapon_deltas.setdefault(key, _new_weapon_delta())
                    for k, v in d.items():
                        cur[k] += v


TRACKER = Tracker()


def _ranked_counts(counter, percent=False):
    total = sum(counter.values())
    if total <= 0:
        return []
    return [
        [label, round(100 * val / total) if percent else int(val)]
        for label, val in counter.most_common()
        if val > 0
    ]


def _build_rows(player_rows, weapon_rows, names_by_id, notes):
    weapons_by_pid = defaultdict(lambda: {"held": Counter(), "damage": Counter(), "kills": Counter()})
    for pid, label, held_ms, dmg, kills in weapon_rows:
        entry = weapons_by_pid[pid]
        if held_ms > 0:
            entry["held"][label] += held_ms
        if dmg > 0:
            entry["damage"][label] += dmg
        if kills > 0:
            entry["kills"][label] += kills

    groups = {}
    for row in player_rows:
        pid = row["player_id"]
        role = str(pid)
        note = str(notes.get(role, "") or "").strip()
        title = SUFFIX_RE.sub("", note).strip() or note
        key = ("note", title.casefold()) if title else ("role", role)
        group = groups.setdefault(
            key,
            {
                "title": title,
                "roles": set(),
                "names": set(),
                "games": 0,
                "seconds": 0.0,
                "kills": 0,
                "deaths": 0,
                "opShots": 0,
                "opHits": 0,
                "dShots": 0,
                "dHits": 0,
                "switches": 0,
                "last": 0,
                "held": Counter(),
                "damage": Counter(),
                "killWeapons": Counter(),
            },
        )
        if note == title and title:
            group["title"] = title
        group["roles"].add(role)
        if pid in names_by_id and names_by_id[pid]:
            group["names"].add(names_by_id[pid])
        group["games"] += row["games"]
        group["seconds"] += row["seconds"]
        group["kills"] += row["kills"]
        group["deaths"] += row["deaths"]
        group["opShots"] += row["sniper_shots"]
        group["opHits"] += row["sniper_hits"]
        group["dShots"] += row["ai_shots_against"]
        group["dHits"] += row["ai_hits_against"]
        group["switches"] += row["switches"]
        if row["last_match"] > group["last"]:
            group["last"] = row["last_match"]
        w = weapons_by_pid.get(pid)
        if w:
            group["held"].update(w["held"])
            group["damage"].update(w["damage"])
            group["killWeapons"].update(w["kills"])

    out = []
    for g in groups.values():
        minutes = g["seconds"] / 60.0
        fights = g["kills"] + g["deaths"]
        op_shots, op_hits = g["opShots"], g["opHits"]
        d_shots, d_hits = g["dShots"], g["dHits"]
        out.append(
            {
                "name": g["title"] or "(unlabeled)",
                "accounts": sorted(g["roles"], key=int),
                "names": sorted(g["names"]),
                "games": g["games"],
                "minutes": round(minutes, 2),
                "kills": g["kills"],
                "deaths": g["deaths"],
                "killShare": round(100 * g["kills"] / fights, 1) if fights else None,
                "dHits": d_hits,
                "dShots": d_shots,
                "dHitRate": round(100 * min(d_hits, d_shots) / d_shots, 1) if d_shots >= 5 else None,
                "opHits": op_hits,
                "opShots": op_shots,
                "opHitRate": round(100 * min(op_hits, op_shots) / op_shots, 1) if op_shots >= 5 else None,
                "damage": _ranked_counts(g["damage"], percent=True),
                "killWeapons": _ranked_counts(g["killWeapons"], percent=False),
                "held": _ranked_counts(g["held"], percent=True),
                "lastMatch": g["last"] or None,
                "switchRate": round(g["switches"] / minutes, 1) if minutes >= 0.5 else None,
            }
        )
    return sorted(out, key=lambda r: (-r["kills"], -r["minutes"], r["name"]))


def export_snapshot(player_db, notes_path=None):
    """Export human, ai, and combined all-platform PvP stats."""
    TRACKER.flush()
    stats_db = db_path_for(player_db)
    now_ts = int(time.time())
    if not stats_db.exists():
        return {
            "ready": True,
            "source": "server",
            "updated": now_ts,
            "rows": {"human": [], "ai": [], "all": []},
        }

    notes = {}
    notes_file = Path(notes_path) if notes_path else Path(player_db).with_name("account_notes.json")
    if notes_file.exists():
        try:
            notes = json.loads(notes_file.read_text("utf-8"))
        except (OSError, ValueError):
            notes = {}

    names_by_id = {}
    player_db_uri = Path(player_db).resolve().as_uri() + "?mode=ro"
    try:
        with closing(sqlite3.connect(player_db_uri, uri=True, timeout=2)) as pdb:
            for pid, name in pdb.execute("SELECT id, name FROM players"):
                names_by_id[int(pid)] = name
    except sqlite3.Error:
        pass

    stats_uri = stats_db.resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(stats_uri, uri=True, timeout=2)) as sdb:
        sdb.row_factory = sqlite3.Row
        p_all = [dict(r) for r in sdb.execute("SELECT * FROM pvp_player_stats")]
        w_all = list(sdb.execute("SELECT player_id, vs, label, held_ms, damage, kills FROM pvp_weapon_stats"))

    def rows_for(vs_filter):
        if vs_filter is None:
            merged_p = {}
            for r in p_all:
                pid = r["player_id"]
                cur = merged_p.get(pid)
                if cur is None:
                    merged_p[pid] = dict(r)
                else:
                    for k in ("games", "seconds", "kills", "deaths", "sniper_shots", "sniper_hits",
                              "ai_shots_against", "ai_hits_against", "switches"):
                        cur[k] += r[k]
                    cur["last_match"] = max(cur["last_match"], r["last_match"])
            merged_w = defaultdict(lambda: [0, 0, 0])
            for pid, _, label, held_ms, dmg, kw in w_all:
                m = merged_w[(pid, label)]
                m[0] += held_ms
                m[1] += dmg
                m[2] += kw
            return _build_rows(
                list(merged_p.values()),
                [(pid, label, v[0], v[1], v[2]) for (pid, label), v in merged_w.items()],
                names_by_id,
                notes,
            )
        pf = [r for r in p_all if r["vs"] == vs_filter]
        wf = [(pid, label, held_ms, dmg, kw) for pid, vs, label, held_ms, dmg, kw in w_all if vs == vs_filter]
        return _build_rows(pf, wf, names_by_id, notes)

    return {
        "ready": True,
        "source": "server",
        "updated": now_ts,
        "rows": {
            "human": rows_for("human"),
            "ai": rows_for("ai"),
            "all": rows_for(None),
        },
    }
