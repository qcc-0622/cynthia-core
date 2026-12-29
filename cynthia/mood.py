"""Deterministic mood projection from a bounded stream of user contact signals.

The fixture recognizer emits a closed vocabulary. Never store a copy of a
prompt, a provider response, or an inferred free-text biography here.
"""

import json
from dataclasses import dataclass, field

HOUR = 3600
RISE = {"miss": 4.5, "share": 6, "care": 12, "idle": 4}
HALF_LIFE = {"开心": 3, "想念": 12, "心疼": 6, "委屈": 4, "吃醋": 3, "担心": 10,
             "害羞": 1, "得意": 2, "烦躁": 1, "失落": 6, "好奇": 2, "安心": 12}
NEUTRAL = (0., 0., 0.)
AXES = ("pleasure", "arousal", "dominance")


def recognize(text: str) -> str:
    """Deliberately narrow synthetic examples, not natural-language inference."""
    if any(word in text for word in ("不顺利", "没结束", "还没", "没到家")):
        return "contact"
    if text.strip(" 。！!") == "结束啦" or any(
            word in text for word in ("面试结束", "面试顺利", "面试很顺利", "面试过了")):
        return "interview_done"
    if "面试" in text:
        return "interview"
    if "到家" in text:
        return "home"
    if "想你" in text:
        return "miss"
    if "分享" in text:
        return "share"
    return "contact"


def bounded(values):
    return tuple(max(-1., min(1., value)) for value in values)


def axes(values):
    return dict(zip(AXES, (round(v, 4) for v in values)))


@dataclass
class Mood:
    at: float
    instant: tuple = NEUTRAL
    base: tuple = NEUTRAL
    drives: dict = field(default_factory=lambda: dict.fromkeys(RISE, 0.))
    emotions: dict = field(default_factory=dict)
    worry: str | None = None
    space_until: float | None = None

    def advance(self, now):
        hours = max(0, now - self.at) / HOUR
        self.at = max(now, self.at)
        if self.space_until is not None and self.at >= self.space_until:
            self.space_until = None
        base = tuple(x * 0.5 ** (hours / 72) for x in self.base)
        self.instant = bounded(b + (i - old) * 0.5 ** (hours / 2)
                               for b, i, old in zip(base, self.instant, self.base))
        self.base = base
        for drive, half in RISE.items():
            self.drives[drive] = 1 - (1 - self.drives[drive]) * 0.5 ** (hours / half)
        for name in list(self.emotions):
            self.emotions[name] *= 0.5 ** (hours / HALF_LIFE[name])
            if self.emotions[name] < 0.15:
                del self.emotions[name]

    def contact(self, signal, change=None):
        self.drives["idle"] *= 0.2
        self.drives["miss"] *= 0.6
        delta = NEUTRAL
        changes = {}
        if change is not None:
            delta = tuple(change[key] for key in AXES)
            changes = change["emotions"]
            for key, step in change["drives"].items():
                self.drives[key] = max(0., min(1., self.drives[key] + step))
            if change["worry"] == "clear":
                self.worry = None
                self.drives["care"] *= .15
                self.emotions.pop("担心", None)
            elif change["worry"] != "keep":
                self.worry = change["worry"]
            if change["space"] == "request":
                self.space_until = self.at + 12 * HOUR
            elif change["space"] == "release":
                self.space_until = None
        elif signal == "interview":
            if not self.worry:
                self.drives["care"] = min(1., self.drives["care"] + 0.35)
            self.worry = "面试结果"
            delta, changes = (-0.1, 0.26, -0.08), {"担心": 0.25}
        elif signal == "interview_done" and self.worry:
            self.worry = None
            self.drives["care"] *= 0.15
            delta, changes = (0.3, -0.28, 0.1), {"安心": 0.5}
            self.emotions.pop("担心", None)
        elif signal == "home":
            delta, changes = (0.26, -0.12, 0.04), {"安心": 0.5}
        elif signal == "miss":
            self.drives["miss"] *= 0.15
            delta, changes = (0.28, 0.1, 0.), {"想念": 0.25, "开心": 0.5}
        elif signal == "share":
            self.drives["share"] *= 0.15
            delta, changes = (0.12, 0.18, 0.), {"好奇": 0.5}
        for name, step in changes.items():
            value = min(1., self.emotions.get(name, 0.) + step)
            if value >= 0.15:
                self.emotions[name] = value
            else:
                self.emotions.pop(name, None)
        # A small, slow shift in the baseline, independent of Ombre.
        self.base = bounded(b + d * 0.1 for b, d in zip(self.base, delta))
        self.instant = bounded(i + d for i, d in zip(self.instant, delta))

    @property
    def label(self):
        return max(self.emotions, key=self.emotions.get, default="平静")

    def view(self):
        return {"label": self.label, "instant": axes(self.instant), "base": axes(self.base),
                "emotions": {k: round(v, 4) for k, v in self.emotions.items()},
                "drives": {k: round(v, 4) for k, v in self.drives.items()}, "worry": self.worry,
                "space_until": self.space_until}


def project(rows, now, history=None):
    """Replay in commit order so removing a turn also removes its influence."""
    if not rows:
        return None, []
    mood = Mood(rows[0]["at"])
    last_shown = None
    notes = []
    for row in rows:
        mood.advance(row["at"])
        before = mood.instant
        change = json.loads(row["change_json"]) if row.get("change_json") else None
        mood.contact(row["signal"], change)
        status = row.get("state") or "offline_rules"
        threshold = row["note_threshold"]
        if status == "applied" and last_shown is None:
            last_shown = before
        if (status in ("offline_rules", "applied") and threshold is not None
                and (last_shown is None or any(
                    abs(a - b) + 1e-8 >= threshold for a, b in zip(last_shown, mood.instant)))):
            notes.append({"message_id": row["message_id"], "label": mood.label})
            last_shown = mood.instant
        if history is not None:
            history.append({"message_id": row["message_id"], "at": row["at"],
                            "status": status, "model_ref": row.get("model_ref"),
                            "label": mood.label, "instant": axes(mood.instant), "worry": mood.worry})
    mood.advance(now)
    return mood, notes
