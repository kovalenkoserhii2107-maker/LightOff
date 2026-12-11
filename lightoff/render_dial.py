"""Альтернативний стиль картинки: 24-годинний циферблат у кольорах основної картинки.

Темне — відключення (з червоною смугою, як блоки на основній картинці), біле — світло є.
У центрі — скільки годин без світла, під циферблатом — список інтервалів.
"""
from __future__ import annotations

import io
import math
from datetime import date

from PIL import Image, ImageDraw

from .render import (
    BG, BLOCK, BLOCK_BAR, GRID_BG, INK, LINE, LINE_STRONG, MUTED, PILL, PILL_TEXT, SUB, draw_icon, font,
)
from .schedule import OFF, ON, day_title, fmt_hours, slots_to_intervals, total_hours

S = 2  # малюємо у 2x і зменшуємо — так краї кола згладжені
W = 1080


def _p(v: float) -> int:
    return round(v * S)


def _f(weight: str, size: int):
    return font(weight, size * S)


def _text(d: ImageDraw.ImageDraw, xy, text: str, f, fill, anchor: str = "la") -> None:
    d.text((_p(xy[0]), _p(xy[1])), text, font=f, fill=fill, anchor=anchor)


def _text_w(d: ImageDraw.ImageDraw, text: str, f) -> float:
    l, _, r, _ = d.textbbox((0, 0), text, font=f)
    return (r - l) / S


def _segments(slots: str) -> list[list]:
    """Однакові пів години підряд об'єднуємо, зокрема через північ."""
    segs: list[list] = []
    for k, kind in enumerate(slots):
        if segs and segs[-1][0] == kind:
            segs[-1][2] = k + 1
        else:
            segs.append([kind, k, k + 1])
    if len(segs) > 1 and segs[0][0] == segs[-1][0]:
        segs[-1][2] = 48 + segs[0][2]
        segs.pop(0)
    return segs


def render_dial(day: date, group_name: str, slots: str, updated: str | None, region_name: str | None = None) -> bytes:
    intervals = slots_to_intervals(slots)
    rows = max(1, math.ceil(len(intervals) / 2))
    list_top = 1086
    row_h = 104
    H = list_top + rows * row_h + 92

    img = Image.new("RGB", (_p(W), _p(H)), BG)
    d = ImageDraw.Draw(img)

    # --- Шапка: дата зліва, черга в темній плашці справа (як на основній картинці)
    _text(d, (40, 34), day_title(day), _f("black", 46), INK)
    pf = _f("black", 28)
    pill_w = max(228, _text_w(d, group_name, pf) + 80)
    d.rounded_rectangle([_p(W - 40 - pill_w), _p(38), _p(W - 40), _p(96)], radius=_p(29), fill=BLOCK)
    _text(d, (W - 40 - pill_w / 2, 67), group_name, pf, "#FFFFFF", anchor="mm")

    off = total_hours(slots, OFF)
    draw_icon(d, _p(53), _p(121), _p(24), bolt=SUB)
    _text(d, (78, 121), f"Всього: {fmt_hours(off)} год", _f("bold", 28), SUB, anchor="lm")

    # --- Циферблат
    cx, cy, R, thick = W / 2, 620, 318, 96
    r_out, r_in = R + thick / 2, R - thick / 2
    # у Pillow товста дуга малюється всередину від рамки, тому рамка — по зовнішньому радіусу
    box = [_p(cx - r_out), _p(cy - r_out), _p(cx + r_out), _p(cy + r_out)]

    # біла доріжка з рамкою
    d.ellipse([_p(cx - r_out - 2), _p(cy - r_out - 2), _p(cx + r_out + 2), _p(cy + r_out + 2)], fill=LINE_STRONG)
    d.ellipse([_p(cx - r_out), _p(cy - r_out), _p(cx + r_out), _p(cy + r_out)], fill=GRID_BG)

    # відключення: темна дуга + червона смуга по внутрішньому краю
    bar = 10
    rb = r_in + bar
    box_bar = [_p(cx - rb), _p(cy - rb), _p(cx + rb), _p(cy + rb)]
    segs = _segments(slots)
    for kind, a, b in segs:
        if kind != OFF:
            continue
        a0, a1 = -90 + a * 7.5, -90 + b * 7.5
        if len(segs) == 1:
            a0, a1 = -90, 270
        d.arc(box, a0, a1, fill=BLOCK, width=_p(thick))
        d.arc(box_bar, a0, a1, fill=BLOCK_BAR, width=_p(bar))

    # годинні поділки поперек кільця — щоб години легко рахувати
    for h in range(24):
        ang = math.radians(-90 + h * 15)
        c, s = math.cos(ang), math.sin(ang)
        major = h % 6 == 0
        d.line(
            [(_p(cx + (r_in + 1) * c), _p(cy + (r_in + 1) * s)), (_p(cx + (r_out - 1) * c), _p(cy + (r_out - 1) * s))],
            fill=LINE_STRONG if major else LINE, width=_p(3 if major else 2),
        )

    # внутрішнє коло
    inner = r_in - 4
    d.ellipse([_p(cx - inner - 2), _p(cy - inner - 2), _p(cx + inner + 2), _p(cy + inner + 2)], fill=LINE_STRONG)
    d.ellipse([_p(cx - inner), _p(cy - inner), _p(cx + inner), _p(cy + inner)], fill=BG)

    # підписи всіх 24 годин навколо
    for h in range(24):
        ang = math.radians(-90 + h * 15)
        major = h % 6 == 0
        rl = r_out + (40 if major else 34)
        _text(
            d, (cx + rl * math.cos(ang), cy + rl * math.sin(ang)), f"{h:02d}",
            _f("black" if major else "bold", 34 if major else 28), INK if major else SUB, anchor="mm",
        )

    # центр
    if intervals:
        _text(d, (cx, cy - 98), "без світла", _f("bold", 32), SUB, anchor="mm")
        _text(d, (cx, cy), fmt_hours(off), _f("black", 140), INK, anchor="mm")
        _text(d, (cx, cy + 90), "годин", _f("bold", 32), SUB, anchor="mm")
        _text(d, (cx, cy + 146), f"{fmt_hours(total_hours(slots, ON))} год зі світлом", _f("medium", 24), MUTED, anchor="mm")
    else:
        _text(d, (cx, cy - 26), "Світло", _f("black", 68), "#1E8E4E", anchor="mm")
        _text(d, (cx, cy + 44), "весь день", _f("black", 52), INK, anchor="mm")

    # --- Інтервали: як блоки на основній картинці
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
    fy = H - 52
    if updated:
        _text(d, (40, fy), f"Оновлено ДТЕК: {updated}", _f("medium", 22), MUTED, anchor="lm")
    lx = W - 40
    for label, fill in (("відключення", BLOCK), ("світло є", GRID_BG)):
        lf = _f("medium", 22)
        tw = _text_w(d, label, lf)
        _text(d, (lx, fy), label, lf, MUTED, anchor="rm")
        d.rounded_rectangle([_p(lx - tw - 32), _p(fy - 10), _p(lx - tw - 12), _p(fy + 10)],
                            radius=_p(5), fill=fill, outline=LINE_STRONG, width=_p(1))
        lx -= tw + 56

    img = img.resize((W, H), Image.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    return buf.getvalue()
