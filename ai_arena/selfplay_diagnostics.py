"""Self-play capture parser & 7-category survival failure attribution classifier."""

import csv
import re

CHECK_SECONDS = 3.0
CAUSES = (
    "治愈可用但未用",
    "低于治愈血线未撤向掩体",
    "站在或穿过对方光束",
    "隔墙受击",
    "自己隔墙射击未命中",
    "对方幽灵未破时用暮光冲刺",
    "护盾可用但未开",
    "其他",
)


def parse_fields(details):
    out = {}
    for token in str(details or "").split():
        if "=" in token:
            k, v = token.split("=", 1)
            out[k] = v
    return out


def ordered_pair(slots, n):
    """Alternate candidate vs current arms symmetrically across paired self-play slots."""
    return {s: ("candidate" if i == n % 2 else "current") for i, s in enumerate(slots)}


def classify_death(samples, actions, recap, at, hit_received=False, seconds=CHECK_SECONDS):
    """Attribute a self-play death to zero or more tactical failure modes within a lookback window."""
    window = [x for x in samples if 0 <= at - x[0] <= seconds]
    events = [(t, kind, x) for t, kind, x in actions if 0 <= at - t <= seconds]
    saw = lambda name: any(x.get(name) == "1" for _, x in window)
    tags = []
    if saw("cureReady") and not any(k == "cure" for _, k, _ in events):
        tags.append(CAUSES[0])
    low = [x for _, x in window if x.get("below") == "1"]
    if low and all(x.get("cover") == "0" for x in low):
        tags.append(CAUSES[1])
    if saw("beam"):
        tags.append(CAUSES[2])
    incoming = next(
        (x["wall"] for t, x in reversed(window) if at - t <= 0.35 and x.get("wall", "-1") != "-1"),
        None,
    )
    if hit_received and incoming is not None:
        tags.append(f"{CAUSES[3]}（身体连线墙层 {incoming}）")
    misses = set()
    for t, k, x in events:
        if (
            k == "shot"
            and x.get("wall", "-1") != "-1"
            and at - t >= 0.20
            and not any(
                q == "hit" and h.get("weapon") == x.get("weapon") and -0.05 <= u - t <= 0.20
                for u, q, h in actions
            )
        ):
            misses.add(x["wall"])
    if misses:
        tags.append(f"{CAUSES[4]}（墙层 {'/'.join(sorted(misses))}）")
    if any(k == "dash" and x.get("ghost") == "1" for _, k, x in events):
        tags.append(CAUSES[5])
    if saw("shieldReady") and not any(k == "shield" for _, k, _ in events):
        tags.append(CAUSES[6])
    return {
        "causes": tags or [CAUSES[-1]],
        "position": window[-1][1].get("pos") if window and at - window[-1][0] <= 0.35 else None,
        "recap": recap,
    }


def sanitize_recap(text):
    """Strip account identifiers while preserving weapon labels and damage summary."""
    headline, *rest = text.split(" | ")
    weapon = re.search(r"（([^（）]+)）$", headline)

    def label(value):
        short = value.split()[-1] if value.split() else ""
        for number, name in (("25", "毒枪"), ("26", "刀"), ("27", "黑狙"), ("33", "碎地者")):
            if re.search(rf"\b{number}\b", value) or short in (
                {"25": "灵魂猎手", "26": "觅血刃", "27": "黑曜石", "33": "碎地者"}[number],
                name,
            ):
                return name
        return short if short in {
            "巨神", "暮光", "治愈", "刀", "弓刀", "手枪", "流星", "海吉尔", "毒枪", "点燃", "回溯", "幽灵", "荆棘"
        } else ("编号 " + short if short.isdecimal() else "未识别")

    lines = ["被对方击杀" if headline.startswith("被 ") else "你阵亡了"]
    if weapon:
        lines[0] += f"（{label(weapon[1])}）"
    for line in rest:
        if re.fullmatch(r"本条命共受到 \d+ 伤害", line):
            lines.append(line)
        elif match := re.fullmatch(r".+? {2,}(.+?) {2,}(\d+ 伤害 × \d+ 次)", line):
            lines.append(f"{label(match[1])} {match[2]}")
    return " | ".join(lines)


def parse_capture(path, round_id):
    """Parse a 4-column CSV match capture and classify all recorded deaths for round_id."""
    active, own, rival, credited = False, None, None, 0
    life, actions, deaths, hit_times = [], [], [], []
    pending = None

    def close_death(recap):
        utc, at = pending
        received = any(0 <= at - t <= 0.35 for t in hit_times)
        deaths.append(dict(utc=utc, **classify_death(life, actions, recap, at, received)))
        life.clear()
        actions.clear()
        hit_times.clear()

    with open(path, encoding="utf-8-sig", newline="") as stream:
        for row in csv.reader(stream):
            if len(row) != 4 or row[0] == "utc":
                continue
            utc, seconds, kind, details = row
            x = parse_fields(details)
            if kind in ("selfplay_start", "selfplay_end"):
                if active:
                    break
                active = kind == "selfplay_start" and x.get("round") == round_id
                continue
            if not active:
                continue
            at = float(seconds)
            if pending and (at - pending[1] > 1 or kind == "respawn"):
                close_death(None)
                pending = None
            target = x.get("target")
            if kind == "ai_actor" and target:
                if x.get("local") == "1":
                    own = target
                else:
                    rival = target
            elif kind == "selfplay_state":
                life.append((at, x))
            elif kind == "selfplay_action":
                actions.append((at, x["action"], x))
            elif kind == "hit_request" and rival is not None and target == rival:
                actions.append((at, "hit", x))
            elif kind == "hit_response" and x.get("local") == "1" and x.get("reported") == "0":
                hit_times.append(at)
            elif kind == "kill" and own is not None and target == own:
                if rival is not None and x.get("attacker") == rival:
                    credited += 1
                if pending:
                    close_death(None)
                pending = (utc, at)
            elif kind == "server_recap" and "text=" in details:
                if pending is None:
                    pending = (utc, at)
                close_death(sanitize_recap(details.partition("text=")[2]))
                pending = None
    if pending:
        close_death(None)
    return credited, deaths
