"""Альтернативний стиль картинки: 24-годинний циферблат у кольорах основної картинки.

Темне — відключення (з червоною смугою, як блоки на основній картинці), біле — світло є.
У центрі — скільки годин без світла, під циферблатом — список інтервалів.
"""
from __future__ import annotations

import io
import math
from datetime import date
from typing import Callable

from PIL import Image, ImageDraw, ImageFilter

from .render import (
    BG, BLOCK, BLOCK_BAR, GRID_BG, INK, LINE, LINE_STRONG, MUTED, PILL, PILL_TEXT, SUB, draw_icon, font,
)
from .sun import DEFAULT_COORDS, day_weight_fn
from .schedule import DAYS_UA, MONTHS_UA_GEN, OFF, ON, fmt_hours, fmt_minutes, hours_word, slots_to_intervals, total_hours

# Підсвічування дня/ночі: кольори неба; межі — за реальним сходом/заходом сонця (lightoff/sun.py)
SKY_DAY = (255, 196, 64)
SKY_NIGHT = (84, 104, 172)
SKY_DUSK = (238, 128, 96)
# насиченіші кольори для світіння всередині кола
INNER_DAY = (255, 182, 24)
INNER_DUSK = (236, 98, 70)
INNER_NIGHT = (40, 56, 132)   # захід/світанок — щоб градієнт не сірів між жовтим і синім
# Позначення змін (варіанти: stripes — штрихування, badges — значки, accent — м'який акцент)
REMOVED_HATCH = "#D3D9E2"   # скасовані відключення — ледь помітне сіре штрихування
REMOVED_CARD = "#ECEFF3"
REMOVED_TEXT = "#9AA4B4"
NEW_STRIPE = "#4B5670"      # світліші смуги на темному — додані години (варіант stripes)
ACCENT = "#F0A030"          # м'який бурштиновий акцент (варіант accent)
GOOD = "#1E8E4E"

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


def _time_marks(segs: list[list]) -> list[tuple[float, str, bool]]:
    """Кути (0..360, від 3-ї години за годинниковою) і підписи початку/кінця відключень."""
    marks = []
    for kind, a, b in segs:
        if kind != OFF or b - a >= 48:
            continue
        marks.append(((-90 + a * 7.5) % 360, fmt_minutes((a % 48) * 30), True))
        marks.append(((-90 + b * 7.5) % 360, fmt_minutes(b * 30 if b == 48 else (b % 48) * 30), False))
    return sorted(marks)


def _ang_dist(a: float, b: float) -> float:
    x = abs(a - b) % 360
    return min(x, 360 - x)


def _draw_time_marks(d: ImageDraw.ImageDraw, cx: float, cy: float, r_out: float, marks) -> None:
    mf = _f("black", 25)
    last_on_level: list[float] = []
    for deg, label, is_start in marks:
        lvl = 0
        while lvl < len(last_on_level) and _ang_dist(deg, last_on_level[lvl]) < 16:
            lvl += 1
        if lvl == len(last_on_level):
            last_on_level.append(deg)
        else:
            last_on_level[lvl] = deg
        ang = math.radians(deg)
        c, s = math.cos(ang), math.sin(ang)
        tw = _text_w(d, label, mf)
        half_w, half_h = tw / 2 + 12, 19
        r = r_out + 12 + abs(c) * half_w + abs(s) * half_h + lvl * 46
        # червона засічка від кільця до плашки
        d.line([(_p(cx + (r_out - 14) * c), _p(cy + (r_out - 14) * s)),
                (_p(cx + (r - 10) * c), _p(cy + (r - 10) * s))], fill=BLOCK_BAR, width=_p(4))
        x, y = cx + r * c, cy + r * s
        d.rounded_rectangle([_p(x - half_w), _p(y - half_h), _p(x + half_w), _p(y + half_h)],
                            radius=_p(half_h), fill=BLOCK if is_start else PILL)
        _text(d, (x, y), label, mf, "#FFFFFF" if is_start else PILL_TEXT, anchor="mm")


def _sky_color(w: float) -> tuple[int, int, int]:
    """Колір неба: ніч (0) → захід (0.5) → день (1)."""
    a, b, t = (SKY_NIGHT, SKY_DUSK, w * 2) if w < 0.5 else (SKY_DUSK, SKY_DAY, w * 2 - 1)
    return tuple(round(a[i] + (b[i] - a[i]) * t) for i in range(3))


def _sky_halo(weight: Callable[[float], float], size: tuple[int, int], cx: float, cy: float, r0: float, r1: float) -> Image.Image:
    """М'який кольоровий ореол по зовнішньому краю кільця (шар RGBA)."""
    layer = Image.new("RGBA", size, (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    box = [_p(cx - r1), _p(cy - r1), _p(cx + r1), _p(cy + r1)]
    step = 0.5
    deg = 0.0
    while deg < 360:
        hour = deg / 15
        w = weight(hour + step / 30)
        col = _sky_color(w)
        alpha = round(175 + (200 - 175) * w)
        d.arc(box, -90 + deg, -90 + deg + step + 0.6, fill=col + (alpha,), width=_p(r1 - r0))
        deg += step
    return layer.filter(ImageFilter.GaussianBlur(_p(7)))


def _sky_disc(weight: Callable[[float], float], size: tuple[int, int], cx: float, cy: float, r: float) -> Image.Image:
    """Варіант «небо»: м'який диск за циферблатом — світлий удень, темно-синій уночі, із зірками."""
    layer = Image.new("RGBA", size, (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    box = [_p(cx - r), _p(cy - r), _p(cx + r), _p(cy + r)]
    rc = r + 30  # колір малюємо ширше за маску, щоб розмитий край не темнів
    cbox = [_p(cx - rc), _p(cy - rc), _p(cx + rc), _p(cy + rc)]
    day, dusk, night = (255, 233, 168), (246, 170, 132), (52, 66, 118)
    step = 0.5
    deg = 0.0
    while deg < 360:
        w = weight(deg / 15 + step / 30)
        a, b, t = (night, dusk, w * 2) if w < 0.5 else (dusk, day, w * 2 - 1)
        col = tuple(round(a[i] + (b[i] - a[i]) * t) for i in range(3))
        d.pieslice(cbox, -90 + deg, -90 + deg + step + 0.6, fill=col + (255,))
        deg += step
    # зірки в нічній частині
    for hour, rr, sz in ((22.6, 1.09, 3), (23.6, 1.17, 2.5), (0.5, 1.10, 2.5), (1.6, 1.18, 3), (2.5, 1.09, 2),
                         (3.4, 1.17, 3), (4.3, 1.10, 2.5), (21.7, 1.17, 2.5)):
        ang = math.radians(-90 + hour * 15)
        x, y = cx + (r / 1.22) * rr * math.cos(ang), cy + (r / 1.22) * rr * math.sin(ang)
        d.ellipse([_p(x - sz), _p(y - sz), _p(x + sz), _p(y + sz)], fill=(255, 255, 255, 200))
    mask = Image.new("L", size, 0)
    ImageDraw.Draw(mask).ellipse(box, fill=255)
    layer.putalpha(mask.filter(ImageFilter.GaussianBlur(_p(6))))
    return layer


def _sky_inner(weight: Callable[[float], float], size: tuple[int, int], cx: float, cy: float, r: float, fade: float) -> Image.Image:
    """Варіант «всередині»: колір неба по внутрішньому краю кільця, що м'яко тане до центру."""
    layer = Image.new("RGBA", size, (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    rc = r + 20
    cbox = [_p(cx - rc), _p(cy - rc), _p(cx + rc), _p(cy + rc)]
    step = 0.5
    deg = 0.0
    while deg < 360:
        w = weight(deg / 15 + step / 30)
        a, b, t = (INNER_NIGHT, INNER_DUSK, w * 2) if w < 0.5 else (INNER_DUSK, INNER_DAY, w * 2 - 1)
        col = tuple(round(a[i] + (b[i] - a[i]) * t) for i in range(3))
        d.pieslice(cbox, -90 + deg, -90 + deg + step + 0.6, fill=col + (255,))
        deg += step
    # радіальна прозорість: біля кільця — насичено, до центру — зникає
    mask = Image.new("L", size, 0)
    md = ImageDraw.Draw(mask)
    n = 48
    for k in range(n + 1):
        rr = r - fade * k / n
        t = 1 - k / n
        md.ellipse([_p(cx - rr), _p(cy - rr), _p(cx + rr), _p(cy + rr)], fill=round(255 * t ** 1.15))
    layer.putalpha(mask.filter(ImageFilter.GaussianBlur(_p(2))))
    return layer


def _runs(flags: list[bool]) -> list[tuple[int, int]]:
    """Відрізки підряд True серед 48 слотів."""
    runs, start = [], None
    for k, f in enumerate(flags + [False]):
        if f and start is None:
            start = k
        elif not f and start is not None:
            runs.append((start, k))
            start = None
    return runs


def _hatch_ring(img: Image.Image, cx: float, cy: float, r_out: float, thick: float, runs, color: str,
                bg: str = GRID_BG, width: float = 4, spacing: float = 14) -> None:
    """Штрихування ділянок кільця."""
    mask = Image.new("L", img.size, 0)
    md = ImageDraw.Draw(mask)
    box = [_p(cx - r_out), _p(cy - r_out), _p(cx + r_out), _p(cy + r_out)]
    for a, b in runs:
        md.arc(box, -90 + a * 7.5, -90 + b * 7.5, fill=255, width=_p(thick))
    hatch = Image.new("RGB", img.size, bg)
    hd = ImageDraw.Draw(hatch)
    step = _p(spacing)
    for x in range(-img.size[1], img.size[0], step):
        hd.line([(x, img.size[1]), (x + img.size[1], 0)], fill=color, width=_p(width))
    img.paste(hatch, (0, 0), mask)


def _plus(d: ImageDraw.ImageDraw, x: float, y: float, size: float, fill: str, width: float = 5) -> None:
    h = size / 2
    d.line([(_p(x - h), _p(y)), (_p(x + h), _p(y))], fill=fill, width=_p(width))
    d.line([(_p(x), _p(y - h)), (_p(x), _p(y + h))], fill=fill, width=_p(width))


def render_dial(
    day: date, group_name: str, slots: str, updated: str | None, region_name: str | None = None,
    old_slots: str | None = None, sky: str = "inner", coords: tuple[float, float] = DEFAULT_COORDS,
    changes: str = "stripes",
) -> bytes:
    # день/ніч — за реальною висотою сонця цього дня (схід, захід, сутінки)
    weight = day_weight_fn(day, coords)
    intervals = slots_to_intervals(slots)
    # Що змінилось порівняно з попереднім графіком
    if old_slots and len(old_slots) == len(slots):
        added = [n == OFF and o != OFF for n, o in zip(slots, old_slots)]
        removed = [n != OFF and o == OFF for n, o in zip(slots, old_slots)]
    else:
        added = removed = [False] * len(slots)
    added_runs, removed_runs = _runs(added), _runs(removed)
    removed_iv = slots_to_intervals("".join(OFF if f else ON for f in removed))
    changed = bool(added_runs or removed_runs)

    cards = [(iv, False) for iv in intervals] + [(iv, True) for iv in removed_iv]
    cards.sort(key=lambda c: c[0].start)
    rows = max(1, math.ceil(len(cards) / 2))
    list_top = 1096
    row_h = 104
    legend_h = 48 if changed else 0
    H = list_top + rows * row_h + legend_h + 92

    img = Image.new("RGB", (_p(W), _p(H)), BG)
    d = ImageDraw.Draw(img)

    # --- Шапка: великий день тижня і дата зліва, черга в темній плашці справа
    _text(d, (40, 70), DAYS_UA[day.weekday()], _f("black", 76), INK, anchor="lm")
    _text(d, (42, 140), f"{day.day} {MONTHS_UA_GEN[day.month - 1]}", _f("bold", 44), SUB, anchor="lm")
    pf = _f("black", 28)
    pill_w = max(228, _text_w(d, group_name, pf) + 80)
    d.rounded_rectangle([_p(W - 40 - pill_w), _p(42), _p(W - 40), _p(100)], radius=_p(29), fill=BLOCK)
    _text(d, (W - 40 - pill_w / 2, 71), group_name, pf, "#FFFFFF", anchor="mm")
    off = total_hours(slots, OFF)

    # --- Циферблат
    cx, cy, R, thick = W / 2, 612, 306, 92
    r_out, r_in = R + thick / 2, R - thick / 2
    # у Pillow товста дуга малюється всередину від рамки, тому рамка — по зовнішньому радіусу
    box = [_p(cx - r_out), _p(cy - r_out), _p(cx + r_out), _p(cy + r_out)]

    # ореол день/ніч під кільцем
    if sky == "disc":
        disc = _sky_disc(weight, img.size, cx, cy, r_out + 78)
        img.paste(disc, (0, 0), disc)
    elif sky == "halo":
        halo = _sky_halo(weight, img.size, cx, cy, r_out - 10, r_out + 30)
        img.paste(halo, (0, 0), halo)
    d = ImageDraw.Draw(img)

    # біла доріжка з рамкою
    d.ellipse([_p(cx - r_out - 2), _p(cy - r_out - 2), _p(cx + r_out + 2), _p(cy + r_out + 2)], fill=LINE_STRONG)
    d.ellipse([_p(cx - r_out), _p(cy - r_out), _p(cx + r_out), _p(cy + r_out)], fill=GRID_BG)

    # скасовані відключення — ледь помітне штрихування на білій доріжці
    if removed_runs:
        _hatch_ring(img, cx, cy, r_out, thick, removed_runs, REMOVED_HATCH, width=3, spacing=16)
        d = ImageDraw.Draw(img)

    # відключення: темна дуга + червона смуга по внутрішньому краю; додані — червоні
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
    if added_runs and changes == "stripes":
        # додані години: темні, але зі світлішим косим штрихуванням
        _hatch_ring(img, cx, cy, r_out, thick - bar, added_runs, NEW_STRIPE, bg=BLOCK, width=5, spacing=18)
        d = ImageDraw.Draw(img)
    if added_runs and changes == "accent":
        ra = r_out - 3
        box_a = [_p(cx - ra), _p(cy - ra), _p(cx + ra), _p(cy + ra)]
        for a, b in added_runs:
            d.arc(box_a, -90 + a * 7.5, -90 + b * 7.5, fill=ACCENT, width=_p(12))

    # годинні поділки поперек кільця — щоб години легко рахувати
    for h in range(24):
        ang = math.radians(-90 + h * 15)
        c, s = math.cos(ang), math.sin(ang)
        major = h % 6 == 0
        d.line(
            [(_p(cx + (r_in + 1) * c), _p(cy + (r_in + 1) * s)), (_p(cx + (r_out - 1) * c), _p(cy + (r_out - 1) * s))],
            fill=LINE_STRONG if major else LINE, width=_p(3 if major else 2),
        )

    # значки «+» / «−» посередині ділянок, що змінились
    for a, b in added_runs:
        ang = math.radians(-90 + (a + b) / 2 * 7.5)
        x, y = cx + (R + 2) * math.cos(ang), cy + (R + 2) * math.sin(ang)
        if changes == "badges":
            d.ellipse([_p(x - 19), _p(y - 19), _p(x + 19), _p(y + 19)], fill="#FFFFFF")
            _plus(d, x, y, 18, BLOCK, 4.5)
        elif changes == "stripes":
            d.ellipse([_p(x - 17), _p(y - 17), _p(x + 17), _p(y + 17)], fill=BLOCK)
            _plus(d, x, y, 18, "#FFFFFF", 4)
        else:
            _plus(d, x, y, 20, ACCENT, 5)
    if changes == "badges":
        for a, b in removed_runs:
            ang = math.radians(-90 + (a + b) / 2 * 7.5)
            x, y = cx + (R + 2) * math.cos(ang), cy + (R + 2) * math.sin(ang)
            d.ellipse([_p(x - 19), _p(y - 19), _p(x + 19), _p(y + 19)], fill="#FFFFFF", outline=REMOVED_TEXT, width=_p(2))
            d.line([(_p(x - 9), _p(y)), (_p(x + 9), _p(y))], fill=REMOVED_TEXT, width=_p(4.5))

    # внутрішнє коло
    inner = r_in - 4
    d.ellipse([_p(cx - inner - 2), _p(cy - inner - 2), _p(cx + inner + 2), _p(cy + inner + 2)], fill=LINE_STRONG)
    d.ellipse([_p(cx - inner), _p(cy - inner), _p(cx + inner), _p(cy + inner)], fill=BG)
    if sky == "inner":
        glow = _sky_inner(weight, img.size, cx, cy, inner, 84)
        img.paste(glow, (0, 0), glow)
        d = ImageDraw.Draw(img)

    # підписи годин навколо (крім тих, де стоїть плашка з точним часом)
    marks = _time_marks(segs)
    for h in range(24):
        if any(_ang_dist((-90 + h * 15) % 360, m[0]) < 11 for m in marks):
            continue
        ang = math.radians(-90 + h * 15)
        major = h % 6 == 0
        rl = r_out + (40 if major else 34)
        _text(
            d, (cx + rl * math.cos(ang), cy + rl * math.sin(ang)), f"{h:02d}",
            _f("black" if major else "bold", 34 if major else 28),
            ("#FFFFFF" if major else "#E4E9F5") if sky == "disc" and weight(h) < 0.5 else (INK if major else SUB),
            anchor="mm",
        )

    # точний час початку/кінця відключень — плашки на місці підписів годин
    _draw_time_marks(d, cx, cy, r_out, marks)

    # центр
    if intervals:
        _text(d, (cx, cy - 98), "без світла", _f("bold", 32), SUB, anchor="mm")
        _text(d, (cx, cy), fmt_hours(off), _f("black", 140), INK, anchor="mm")
        _text(d, (cx, cy + 90), hours_word(off), _f("bold", 32), SUB, anchor="mm")
    else:
        _text(d, (cx, cy - 26), "Світло", _f("black", 68), GOOD, anchor="mm")
        _text(d, (cx, cy + 44), "весь день", _f("black", 52), INK, anchor="mm")
    delta = off - total_hours(old_slots, OFF) if changed else 0
    if delta:
        word = "більше" if delta > 0 else "менше"
        _text(d, (cx, cy + (146 if intervals else 112)), f"на {fmt_hours(abs(delta))} год {word}", _f("bold", 26),
              SUB, anchor="mm")
    elif intervals:
        _text(d, (cx, cy + 146), f"{fmt_hours(total_hours(slots, ON))} год зі світлом", _f("medium", 24), MUTED, anchor="mm")

    # --- Інтервали: як блоки на основній картинці (+ скасовані — бліді, закреслені)
    if cards:
        col_w = (W - 40 * 2 - 24) / 2
        for k, (iv, gone) in enumerate(cards):
            col, row = k % 2, k // 2
            x0 = 40 + col * (col_w + 24)
            y0 = list_top + row * row_h
            x1 = x0 + col_w
            if gone:
                d.rounded_rectangle([_p(x0), _p(y0), _p(x1), _p(y0 + 84)], radius=_p(12), fill=REMOVED_CARD)
                lf = _f("black", 34)
                _text(d, (x0 + 30, y0 + 42), iv.label(), lf, REMOVED_TEXT, anchor="lm")
                tw = _text_w(d, iv.label(), lf)
                d.line([(_p(x0 + 26), _p(y0 + 44)), (_p(x0 + 34 + tw), _p(y0 + 44))], fill=REMOVED_TEXT, width=_p(3))
                tag = "скасовано"
                tf = _f("bold", 22)
                _text(d, (x1 - 24, y0 + 42), tag, tf, REMOVED_TEXT, anchor="rm")
                continue
            new_min = sum(30 for k2 in range(iv.start // 30, iv.end // 30) if k2 < len(added) and added[k2])
            d.rounded_rectangle([_p(x0), _p(y0), _p(x1), _p(y0 + 84)], radius=_p(12), fill=BLOCK)
            d.rectangle([_p(x0), _p(y0), _p(x0 + 9), _p(y0 + 84)], fill=ACCENT if new_min and changes == "accent" else BLOCK_BAR)
            _text(d, (x0 + 30, y0 + 42), iv.label(), _f("black", 34), "#FFFFFF", anchor="lm")
            dur = f"{fmt_hours(iv.hours)} год"
            df = _f("bold", 24)
            pw = _text_w(d, dur, df) + 32
            px1 = x1 - 16
            d.rounded_rectangle([_p(px1 - pw), _p(y0 + 22), _p(px1), _p(y0 + 62)], radius=_p(20), fill=PILL)
            _text(d, (px1 - pw / 2, y0 + 42), dur, df, PILL_TEXT, anchor="mm")
            if new_min:
                tag = "+" + (f"{fmt_hours(new_min / 60)} год" if new_min < iv.end - iv.start else "нове")
                tf = _f("black", 21)
                tw = _text_w(d, tag, tf) + 24
                tag_box = [_p(x1 - 14 - tw), _p(y0 - 13), _p(x1 - 14), _p(y0 + 15)]
                if changes == "accent":
                    d.rounded_rectangle(tag_box, radius=_p(14), fill=ACCENT)
                    _text(d, (x1 - 14 - tw / 2, y0 + 1), tag, tf, INK, anchor="mm")
                else:
                    d.rounded_rectangle(tag_box, radius=_p(14), fill="#FFFFFF", outline=BLOCK, width=_p(2.5))
                    _text(d, (x1 - 14 - tw / 2, y0 + 1), tag, tf, INK, anchor="mm")
    else:
        d.rounded_rectangle([_p(40), _p(list_top), _p(W - 40), _p(list_top + 84)], radius=_p(12), fill="#E6F5EC")
        _text(d, (W / 2, list_top + 42), "Відключень не заплановано", _f("black", 34), GOOD, anchor="mm")

    # --- Легенда змін (лише коли графік змінився)
    lf = _f("medium", 22)
    if changed:
        ly = list_top + rows * row_h + 18
        lx = 40
        if added_runs:
            sw = [_p(lx), _p(ly - 12), _p(lx + 34), _p(ly + 12)]
            if changes == "stripes":
                d.rounded_rectangle(sw, radius=_p(5), fill=BLOCK)
                for t in (-9, 0, 9):
                    xm = lx + 17 + t
                    d.line([(_p(xm - 5), _p(ly + 9)), (_p(xm + 5), _p(ly - 9))], fill=NEW_STRIPE, width=_p(3))
            elif changes == "accent":
                d.rounded_rectangle(sw, radius=_p(5), fill=BLOCK)
                d.rectangle([_p(lx), _p(ly - 12), _p(lx + 34), _p(ly - 6)], fill=ACCENT)
            else:
                d.ellipse([_p(lx + 5), _p(ly - 12), _p(lx + 29), _p(ly + 12)], fill="#FFFFFF", outline=BLOCK, width=_p(2))
                _plus(d, lx + 17, ly, 11, BLOCK, 3)
            _text(d, (lx + 46, ly), "додано", lf, MUTED, anchor="lm")
            lx += 46 + _text_w(d, "додано", lf) + 36
        if removed_runs:
            sw = [_p(lx), _p(ly - 12), _p(lx + 34), _p(ly + 12)]
            if changes == "badges":
                d.ellipse([_p(lx + 5), _p(ly - 12), _p(lx + 29), _p(ly + 12)], fill="#FFFFFF", outline=REMOVED_TEXT, width=_p(2))
                d.line([(_p(lx + 11), _p(ly)), (_p(lx + 23), _p(ly))], fill=REMOVED_TEXT, width=_p(3))
            else:
                d.rounded_rectangle(sw, radius=_p(5), fill=GRID_BG, outline=LINE, width=_p(1))
                for t in (-9, 0, 9):
                    xm = lx + 17 + t
                    d.line([(_p(xm - 5), _p(ly + 9)), (_p(xm + 5), _p(ly - 9))], fill=REMOVED_HATCH, width=_p(3))
            _text(d, (lx + 46, ly), "скасовано", lf, MUTED, anchor="lm")

    # --- Підвал
    fy = H - 52
    if updated:
        _text(d, (40, fy), f"Оновлено ДТЕК: {updated}", _f("medium", 22), MUTED, anchor="lm")
    lx = W - 40
    for label, fill in (("відключення", BLOCK), ("світло є", GRID_BG)):
        tw = _text_w(d, label, lf)
        _text(d, (lx, fy), label, lf, MUTED, anchor="rm")
        d.rounded_rectangle([_p(lx - tw - 32), _p(fy - 10), _p(lx - tw - 12), _p(fy + 10)],
                            radius=_p(5), fill=fill, outline=LINE_STRONG, width=_p(1))
        lx -= tw + 56

    img = img.resize((W, H), Image.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    return buf.getvalue()
