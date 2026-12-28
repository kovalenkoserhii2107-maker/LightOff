"""Розбір даних ДТЕК і перетворення в інтервали відключень.

Формат ДТЕК (об'єкт ``DisconSchedule.fact`` на сторінці /shutdowns):

    fact.data[<unix-час півночі за Києвом>][<GPV3.1>][<"1".."24">] = "yes" | "no" | ...

Година "1" — це 00:00–01:00. Значення:
    yes      — світло є
    no       — світла немає всю годину
    first    — світла немає перші 30 хв
    second   — світла немає другі 30 хв
    maybe / mfirst / msecond — «можливі відключення»: бот їх ігнорує
                               (рахує як «світло є»).

Всередині бот зберігає день як рядок із 48 символів (по пів години):
    "0" — світло є, "1" — відключення.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import date, datetime
from zoneinfo import ZoneInfo

ON, OFF = "0", "1"

_HALVES = {
    "yes": (ON, ON),
    "no": (OFF, OFF),
    "first": (OFF, ON),
    "second": (ON, OFF),
}

DAYS_UA = ["Понеділок", "Вівторок", "Середа", "Четвер", "П’ятниця", "Субота", "Неділя"]
MONTHS_UA_GEN = [
    "січня", "лютого", "березня", "квітня", "травня", "червня",
    "липня", "серпня", "вересня", "жовтня", "листопада", "грудня",
]


@dataclass(frozen=True)
class Interval:
    start: int  # хвилини від півночі
    end: int
    kind: str = OFF

    @property
    def hours(self) -> float:
        return (self.end - self.start) / 60

    def label(self) -> str:
        return f"{fmt_minutes(self.start)} – {fmt_minutes(self.end)}"


@dataclass
class RegionData:
    region: str
    days: dict[date, dict[str, str]]  # день -> група -> 48 слотів
    group_names: dict[str, str]  # GPV3.1 -> "Черга 3.1"
    updated: str | None  # "11.12.2026 08:15" (як на сайті ДТЕК)
    content_hash: str | None = None

    def is_blank(self, day: date) -> bool:
        """У жодної черги немає відключень. Для завтрашнього дня це заготовка: ДТЕК заводить його
        порожнім ще до публікації графіка."""
        return not any(OFF in slots for slots in self.days.get(day, {}).values())

    def groups(self) -> list[str]:
        found: set[str] = set()
        for groups in self.days.values():
            found.update(groups)
        return sorted(found, key=group_sort_key)

    def group_name(self, group: str) -> str:
        return self.group_names.get(group) or default_group_name(group)


def group_sort_key(group: str) -> tuple:
    nums = re.findall(r"\d+", group)
    return tuple(int(n) for n in nums) or (10**9,), group


def default_group_name(group: str) -> str:
    m = re.match(r"GPV(.+)", group)
    return f"Черга {m.group(1)}" if m else group


def hours_to_slots(hours: dict) -> str:
    slots = []
    for h in range(1, 25):
        value = str(hours.get(str(h), hours.get(h, "yes"))).lower()
        slots.extend(_HALVES.get(value, (ON, ON)))
    return "".join(slots)


def slots_to_intervals(slots: str) -> list[Interval]:
    result: list[Interval] = []
    i = 0
    while i < len(slots):
        kind = slots[i]
        if kind == ON:
            i += 1
            continue
        j = i
        while j < len(slots) and slots[j] == kind:
            j += 1
        result.append(Interval(i * 30, j * 30, kind))
        i = j
    return result


def total_hours(slots: str, kind: str = OFF) -> float:
    return slots.count(kind) / 2


def fmt_minutes(minutes: int) -> str:
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def hours_word(value: float) -> str:
    """1 година, 2–4 години, 5–20 годин, 10.5 години."""
    if value != int(value):
        return "години"
    n = int(value)
    if n % 10 == 1 and n % 100 != 11:
        return "година"
    if n % 10 in (2, 3, 4) and n % 100 not in (12, 13, 14):
        return "години"
    return "годин"


def fmt_hours(value: float) -> str:
    return f"{value:g}"


def day_title(day: date) -> str:
    return f"{DAYS_UA[day.weekday()]}, {day.day} {MONTHS_UA_GEN[day.month - 1]}"


def short_update(updated: str | None) -> str | None:
    """"11.12.2026 08:15" -> "11.12, 08:15"."""
    if not updated:
        return None
    m = re.match(r"\s*(\d{1,2})\.(\d{1,2})\.\d{4}\s+(\d{1,2}:\d{2})", updated)
    if m:
        return f"{int(m.group(1)):02d}.{int(m.group(2)):02d}, {m.group(3)}"
    return updated.strip()


# ---------------------------------------------------------------- парсинг ---

def _extract_js_object(html: str, marker: str) -> dict | None:
    idx = html.find(marker)
    if idx < 0:
        return None
    start = html.find("{", idx)
    if start < 0:
        return None
    try:
        obj, _ = json.JSONDecoder().raw_decode(html[start:])
    except json.JSONDecodeError:
        return None
    return obj if isinstance(obj, dict) else None


def parse_payload(region: str, text: str, tz: ZoneInfo) -> RegionData:
    """Приймає або JSON (дзеркало outage-data-ua), або HTML сторінки ДТЕК /shutdowns."""
    stripped = text.lstrip()
    content_hash = None
    if stripped.startswith("{"):
        raw = json.loads(stripped)
        fact = raw.get("fact") or {}
        preset = raw.get("preset") or {}
        content_hash = (raw.get("meta") or {}).get("contentHash")
    else:
        fact = _extract_js_object(text, "DisconSchedule.fact") or {}
        preset = _extract_js_object(text, "DisconSchedule.preset") or {}
        if not fact:
            raise ValueError("на сторінці не знайдено DisconSchedule.fact (можливо, спрацював антибот)")

    days: dict[date, dict[str, str]] = {}
    for ts, groups in (fact.get("data") or {}).items():
        try:
            day = datetime.fromtimestamp(int(ts), tz).date()
        except (TypeError, ValueError):
            continue
        if not isinstance(groups, dict):
            continue
        days[day] = {g: hours_to_slots(h) for g, h in groups.items() if isinstance(h, dict)}

    return RegionData(
        region=region,
        days=days,
        group_names=dict(preset.get("sch_names") or {}),
        updated=fact.get("update") or fact.get("updateFact"),
        content_hash=content_hash,
    )
