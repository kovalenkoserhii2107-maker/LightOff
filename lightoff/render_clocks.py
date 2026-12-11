"""Ще один стиль: два звичайні 12-годинні циферблати — 00–12 і 12–24.

Відключення — темні сектори з червоною кромкою, кольори як на основній картинці.
"""
from __future__ import annotations

import io
import math
from datetime import date

from PIL import Image, ImageDraw

from .render import (
    BG, BLOCK, BLOCK_BAR, GRID_BG, INK, LINE, LINE_STRONG, MUTED, PILL, PILL_TEXT, SUB, draw_icon, font,
)
from .render_dial import S, W, _f, _p, _text, _text_w
from .schedule import OFF, day_title, fmt_hours, slots_to_intervals, total_hours


def _clock(d: ImageDraw.ImageDraw, cx: float, cy: float, R: float, slots12: str, first_hour: int) -> None:
    """Циферблат на 12 годин; slots12 — 24 пів години, first_hour — 0 або 12."""
    # обідок і циферблат
    d.ellipse([_p(cx - R - 3), _p(cy - R - 3), _p(cx + R + 3), _p(cy + R + 3)], fill=LINE_STRONG)
    d.ellipse([_p(cx - R), _p(cy - R), _p(cx + R), _p(cy + R)], fill=GRID_BG)

    rw = R * 0.64  # радіус секторів
    box = [_p(cx - rw), _p(cy - rw), _p(cx + rw), _p(cy + rw)]
    # сектори відключень (кожна пів години — 15°)
    k = 0
    while k < 24:
        if slots12[k] != OFF:
            k += 1
            continue
        j = k
        while j < 24 and slots12[j] == OFF:
            j += 1
        a0, a1 = -90 + k * 15, -90 + j * 15
        d.pieslice(box, a0, a1, fill=BLOCK)
        d.arc(box, a0, a1, fill=BLOCK_BAR, width=_p(9))
        k = j

    # годинні лінії поверх секторів — щоб рахувати години
    for h in range(12):
        ang = math.radians(-90 + h * 30)
        c, s = math.cos(ang), math.sin(ang)
        major = h % 3 == 0
        d.line([(_p(cx + 22 * c), _p(cy + 22 * s)), (_p(cx + (rw - 1) * c), _p(cy + (rw - 1) * s))],
               fill=LINE_STRONG if major else LINE, width=_p(2))
        # риски на обідку
        r0, r1 = R - (13 if major else 9), R - 2
        d.line([(_p(cx + r0 * c), _p(cy + r0 * s)), (_p(cx + r1 * c), _p(cy + r1 * s))],
               fill=INK if major else SUB, width=_p(4 if major else 2))
        # цифри (24-годинні, щоб не плутати ранок і вечір)
        rl = R * 0.80
        _text(d, (cx + rl * c, cy + rl * s), f"{first_hour + h:02d}",
              _f("black" if major else "bold", 30 if major else 25), INK if major else SUB, anchor="mm")

    # центр
    d.ellipse([_p(cx - 20), _p(cy - 20), _p(cx + 20), _p(cy + 20)], fill=BLOCK)
    d.ellipse([_p(cx - 7), _p(cy - 7), _p(cx + 7), _p(cy + 7)], fill=BLOCK_BAR)


def render_clocks(day: date, group_name: str, slots: str, updated: str | None, region_name: str | None = None) -> bytes:
    intervals = slots_to_intervals(slots)
    rows = max(1, math.ceil(len(intervals) / 2))
    list_top = 812
    row_h = 104
    H = list_top + rows * row_h + 92

    img = Image.new("RGB", (_p(W), _p(H)), BG)
    d = ImageDraw.Draw(img)

    # --- Шапка
    _text(d, (40, 34), day_title(day), _f("black", 46), INK)
    pf = _f("black", 28)
    pill_w = max(228, _text_w(d, group_name, pf) + 80)
    d.rounded_rectangle([_p(W - 40 - pill_w), _p(38), _p(W - 40), _p(96)], radius=_p(29), fill=BLOCK)
    _text(d, (W - 40 - pill_w / 2, 67), group_name, pf, "#FFFFFF", anchor="mm")
    off = total_hours(slots, OFF)
    draw_icon(d, _p(53), _p(121), _p(24), bolt=SUB)
    _text(d, (78, 121), f"Всього: {fmt_hours(off)} год", _f("bold", 28), SUB, anchor="lm")

    # --- Два циферблати
    R = 232
    cy = 430
    for i, (cx, first, title) in enumerate(((282, 0, "00:00 – 12:00"), (W - 282, 12, "12:00 – 24:00"))):
        part = slots[i * 24:(i + 1) * 24]
        _clock(d, cx, cy, R, part, first)
        hours_off = total_hours(part, OFF)
        _text(d, (cx, cy + R + 44), title, _f("black", 30), INK, anchor="mm")
        caption = f"без світла {fmt_hours(hours_off)} год" if hours_off else "світло є"
        _text(d, (cx, cy + R + 84), caption, _f("bold", 24), BLOCK_BAR if hours_off else "#1E8E4E", anchor="mm")

    # --- Інтервали
    if intervals:
        col_w = (W - 40 * 2 - 24) / 2
        for k, iv in enumerate(intervals):
            col, row = k % 2, k // 2
            x0 = 40 + col * (col_w + 24)
            y0 = list_top + row * row_h
            d.rounded_rectangle([_p(x0), _p(y0), _p(x0 + col_w), _p(y0 + 84)], radius=_p(12), fill=BLOCK)
            d.rectangle([_p(x0), _p(y0), _p(x0 + 9), _p(y0 + 84)], fill=BLOCK_BAR)
            _text(d, (x0 + 30, y0 + 42), iv.label(), _f("black", 34), "#FFFFFF", anchor="lm")
            dur = f"{fmt_hours(iv.hours)} год"
            df = _f("bold", 24)
            pw = _text_w(d, dur, df) + 32
            px1 = x0 + col_w - 16
            d.rounded_rectangle([_p(px1 - pw), _p(y0 + 22), _p(px1), _p(y0 + 62)], radius=_p(20), fill=PILL)
            _text(d, (px1 - pw / 2, y0 + 42), dur, df, PILL_TEXT, anchor="mm")
    else:
        d.rounded_rectangle([_p(40), _p(list_top), _p(W - 40), _p(list_top + 84)], radius=_p(12), fill="#E6F5EC")
        _text(d, (W / 2, list_top + 42), "Відключень не заплановано", _f("black", 34), "#1E8E4E", anchor="mm")

    # --- Підвал
    if updated:
        _text(d, (40, H - 52), f"Оновлено ДТЕК: {updated}", _f("medium", 22), MUTED, anchor="lm")

    img = img.resize((W, H), Image.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    return buf.getvalue()
