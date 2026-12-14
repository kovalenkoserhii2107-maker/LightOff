"""Положення сонця: висота над горизонтом, схід і захід — для підсвічування дня/ночі на циферблаті.

Формули NOAA (точність ~1 хв), без зовнішніх залежностей.
"""
from __future__ import annotations

import math
from datetime import date, datetime, time, timedelta
from typing import Callable
from zoneinfo import ZoneInfo

# Координати центрів регіонів (широта, довгота)
REGION_COORDS: dict[str, tuple[float, float]] = {
    "odesa": (46.48, 30.73),
    "kyiv": (50.45, 30.52),
    "kyiv-region": (50.45, 30.52),
    "dnipro": (48.46, 35.05),
}
DEFAULT_COORDS = REGION_COORDS["odesa"]
KYIV = ZoneInfo("Europe/Kyiv")

# Висота сонця, з якої вже повний «день», і до якої ще не повна «ніч» (градуси)
FULL_DAY_ALT = 4.0
FULL_NIGHT_ALT = -10.0


def _utc_offset_hours(day: date, tz: ZoneInfo) -> float:
    off = datetime.combine(day, time(12), tz).utcoffset() or timedelta(0)
    return off.total_seconds() / 3600


def _solar(day: date, utc_hours: float) -> tuple[float, float]:
    """Схилення сонця (рад) і рівняння часу (хв) на момент дня."""
    n = day.timetuple().tm_yday
    g = 2 * math.pi / 365 * (n - 1 + (utc_hours - 12) / 24)
    eqtime = 229.18 * (0.000075 + 0.001868 * math.cos(g) - 0.032077 * math.sin(g)
                       - 0.014615 * math.cos(2 * g) - 0.040849 * math.sin(2 * g))
    decl = (0.006918 - 0.399912 * math.cos(g) + 0.070257 * math.sin(g) - 0.006758 * math.cos(2 * g)
            + 0.000907 * math.sin(2 * g) - 0.002697 * math.cos(3 * g) + 0.00148 * math.sin(3 * g))
    return decl, eqtime


def altitude(day: date, local_hour: float, coords: tuple[float, float] = DEFAULT_COORDS, tz: ZoneInfo = KYIV) -> float:
    """Висота сонця (градуси) о local_hour (0..24, місцевий час) цього дня."""
    lat, lon = coords
    utc_h = local_hour - _utc_offset_hours(day, tz)
    decl, eqtime = _solar(day, utc_h)
    solar_min = utc_h * 60 + eqtime + 4 * lon
    ha = math.radians(solar_min / 4 - 180)
    phi = math.radians(lat)
    sin_alt = math.sin(phi) * math.sin(decl) + math.cos(phi) * math.cos(decl) * math.cos(ha)
    return math.degrees(math.asin(max(-1.0, min(1.0, sin_alt))))


def sun_times(day: date, coords: tuple[float, float] = DEFAULT_COORDS, tz: ZoneInfo = KYIV) -> tuple[int, int] | None:
    """(схід, захід) у хвилинах від місцевої півночі; None — полярний день/ніч."""
    lat, lon = coords
    decl, eqtime = _solar(day, 12 - _utc_offset_hours(day, tz))
    phi = math.radians(lat)
    cos_ha = (math.cos(math.radians(90.833)) / (math.cos(phi) * math.cos(decl))) - math.tan(phi) * math.tan(decl)
    if not -1 <= cos_ha <= 1:
        return None
    ha = math.degrees(math.acos(cos_ha))
    offset = _utc_offset_hours(day, tz) * 60
    rise = 720 - 4 * (lon + ha) - eqtime + offset
    sett = 720 - 4 * (lon - ha) - eqtime + offset
    return round(rise), round(sett)


def day_weight_fn(day: date, coords: tuple[float, float] = DEFAULT_COORDS, tz: ZoneInfo = KYIV) -> Callable[[float], float]:
    """Функція годин (0..24) -> 1 удень, 0 уночі, плавно в сутінках — за реальною висотою сонця."""
    def weight(hour: float) -> float:
        t = (altitude(day, hour % 24, coords, tz) - FULL_NIGHT_ALT) / (FULL_DAY_ALT - FULL_NIGHT_ALT)
        t = min(1.0, max(0.0, t))
        return t * t * (3 - 2 * t)
    return weight
