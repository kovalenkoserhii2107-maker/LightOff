"""Альтернативний стиль картинки: 24-годинний циферблат (темна тема).

Жовте — світло є, темне — відключення. У центрі — скільки годин без світла,
під циферблатом — список інтервалів.
"""
from __future__ import annotations

import io
import math
from datetime import date

from PIL import Image, ImageDraw

from .render import font
from .schedule import OFF, ON, day_title, fmt_hours, slots_to_intervals, total_hours

S = 2  # малюємо у 2x і зменшуємо — так краї кола згладжені

W = 1080
BG = "#0E1320"
CARD = "#171E2E"
INK = "#F4F6FA"
SUB = "#9AA5BB"
LIGHT = "#FFD24D"
DARK_SEG = "#2B3346"
TICK = "#47516A"


def _p(v: float) -> int:
    return round(v * S)


def _text(draw: ImageDraw.ImageDraw, xy, text: str, f, fill, anchor: str = "la") -> None:
    draw.text((_p(xy[0]), _p(xy[1])), text, font=f, fill=fill, anchor=anchor)


def _f(weight: str, size: int):
    return font(weight, size * S)


def render_dial(day: date, group_name: str, slots: str, updated: str | None, region_name: str | None = None) -> bytes:
    intervals = slots_to_intervals(slots)
    rows = max(1, math.ceil(len(intervals) / 2))
    list_top = 1060
    row_h = 104
    H = list_top + rows * row_h + 96

    img = Image.new("RGB", (_p(W), _p(H)), BG)
    d = ImageDraw.Draw(img)

    # --- Шапка
    _text(d, (60, 56), day_title(day), _f("black", 50), INK)
    chip = f"{region_name} · {group_name}" if region_name else group_name
    cf = _f("bold", 28)
    l, t, r, b = d.textbbox((0, 0), chip, font=cf)
    cw = (r - l) / S + 44
    d.rounded_rectangle([_p(60), _p(128), _p(60 + cw), _p(180)], radius=_p(26), fill=LIGHT)
    _text(d, (60 + cw / 2, 154), chip, cf, BG, anchor="mm")

    # --- Циферблат
    cx, cy, R, thick = W / 2, 610, 330, 92
    box = [_p(cx - R), _p(cy - R), _p(cx + R), _p(cy + R)]

    # фон кільця
    d.ellipse(box, outline=DARK_SEG, width=_p(thick))

    # сегменти по пів години: однакові підряд об'єднуємо, через північ — теж
    segs: list[list] = []
    for k, kind in enumerate(slots):
        if segs and segs[-1][0] == kind:
            segs[-1][2] = k + 1
        else:
            segs.append([kind, k, k + 1])
    if len(segs) > 1 and segs[0][0] == segs[-1][0]:
        segs[-1][2] = 48 + segs[0][2]
        segs.pop(0)
    gap = 0.9  # градусів між різними сегментами
    for kind, a, b in segs:
        a0, a1 = -90 + a * 7.5, -90 + b * 7.5
        if len(segs) > 1:
            a0, a1 = a0 + gap / 2, a1 - gap / 2
        d.arc(box, a0, a1, fill=LIGHT if kind == ON else DARK_SEG, width=_p(thick))

    # поділки і підписи годин
    for h in range(24):
        ang = math.radians(-90 + h * 15)
        major = h % 3 == 0
        r0 = R + 14
        r1 = R + (34 if major else 24)
        d.line(
            [(_p(cx + r0 * math.cos(ang)), _p(cy + r0 * math.sin(ang))),
             (_p(cx + r1 * math.cos(ang)), _p(cy + r1 * math.sin(ang)))],
            fill=SUB if major else TICK, width=_p(3 if major else 2),
        )
        if major:
            rl = R + 66
            _text(d, (cx + rl * math.cos(ang), cy + rl * math.sin(ang)), f"{h:02d}", _f("bold", 30), SUB, anchor="mm")

    # центр
    off = total_hours(slots, OFF)
    on = total_hours(slots, ON)
    inner = R - thick / 2 - 18
    d.ellipse([_p(cx - inner), _p(cy - inner), _p(cx + inner), _p(cy + inner)], fill=CARD)
    if intervals:
        _text(d, (cx, cy - 104), "без світла", _f("bold", 32), SUB, anchor="mm")
        _text(d, (cx, cy - 4), fmt_hours(off), _f("black", 150), INK, anchor="mm")
        _text(d, (cx, cy + 90), "годин", _f("bold", 32), SUB, anchor="mm")
        _text(d, (cx, cy + 150), f"{fmt_hours(on)} год зі світлом", _f("bold", 26), LIGHT, anchor="mm")
    else:
        _text(d, (cx, cy - 20), "Світло", _f("black", 72), LIGHT, anchor="mm")
        _text(d, (cx, cy + 50), "весь день", _f("black", 56), INK, anchor="mm")

    # --- Список інтервалів
    if intervals:
        col_w = (W - 60 * 2 - 24) / 2
        for k, iv in enumerate(intervals):
            col, row = k % 2, k // 2
            x0 = 60 + col * (col_w + 24)
            y0 = list_top + row * row_h
            d.rounded_rectangle([_p(x0), _p(y0), _p(x0 + col_w), _p(y0 + 84)], radius=_p(22), fill=CARD)
            d.rounded_rectangle([_p(x0), _p(y0), _p(x0 + 10), _p(y0 + 84)], radius=_p(5), fill="#E5484D")
            _text(d, (x0 + 32, y0 + 42), iv.label(), _f("black", 34), INK, anchor="lm")
            _text(d, (x0 + col_w - 24, y0 + 42), f"{fmt_hours(iv.hours)} год", _f("bold", 26), SUB, anchor="rm")
    else:
        d.rounded_rectangle([_p(60), _p(list_top), _p(W - 60), _p(list_top + 84)], radius=_p(22), fill=CARD)
        _text(d, (W / 2, list_top + 42), "Відключень не заплановано", _f("black", 34), LIGHT, anchor="mm")

    # --- Підвал
    if updated:
        _text(d, (60, H - 60), f"Оновлено ДТЕК: {updated}", _f("medium", 24), SUB, anchor="lm")
    # легенда
    lx = W - 60
    for label, color in (("відключення", DARK_SEG), ("світло є", LIGHT)):
        lf = _f("medium", 24)
        l, t, r, b = d.textbbox((0, 0), label, font=lf)
        tw = (r - l) / S
        _text(d, (lx, H - 60), label, lf, SUB, anchor="rm")
        d.rounded_rectangle([_p(lx - tw - 34), _p(H - 70), _p(lx - tw - 14), _p(H - 50)], radius=_p(6), fill=color)
        lx -= tw + 60

    img = img.resize((W, H), Image.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    return buf.getvalue()
