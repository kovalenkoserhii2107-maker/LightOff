"""Тексти повідомлень (HTML-розмітка Telegram)."""
from __future__ import annotations

from datetime import date, datetime
from html import escape

from .schedule import OFF, ON, Interval, day_title, fmt_hours, fmt_minutes, slots_to_intervals, total_hours

NEW = "new"
CHANGED = "changed"
CURRENT = "current"


def relative_day(day: date, today: date) -> str:
    delta = (day - today).days
    return {0: "сьогодні", 1: "завтра", -1: "вчора"}.get(delta, day.strftime("%d.%m"))


def _interval_line(iv: Interval) -> str:
    return f"🔴 <b>{iv.label()}</b>  ({fmt_hours(iv.hours)} год)"


def _now_status(slots: str, now: datetime) -> str | None:
    idx = (now.hour * 60 + now.minute) // 30
    state = slots[idx]
    if state == OFF:
        j = idx
        while j < 48 and slots[j] == OFF:
            j += 1
        back = "до кінця доби" if j >= 48 else f"до {fmt_minutes(j * 30)}"
        return f"⚫️ Зараз світла немає ({back})"
    nxt = next((j for j in range(idx + 1, 48) if slots[j] == OFF), None)
    if nxt is None:
        return "💡 Зараз світло є, до кінця доби відключень не заплановано"
    return f"💡 Зараз світло є, наступне відключення о {fmt_minutes(nxt * 30)}"


def schedule_text(
    *,
    kind: str,
    day: date,
    now: datetime,
    region_name: str,
    group_name: str,
    slots: str,
    updated: str | None,
    old_slots: str | None = None,
) -> str:
    rel = relative_day(day, now.date())
    if kind == NEW:
        header = f"📅 <b>Графік на {rel}</b>"
    elif kind == CHANGED:
        header = f"⚠️ <b>Зміни в графіку на {rel}</b>"
    else:
        header = f"🗓 <b>Графік на {rel}</b>"

    lines = [
        header,
        f"<b>{escape(day_title(day))}</b>",
        "📍 " + " · ".join(escape(x) for x in (region_name, group_name) if x),
        "",
    ]

    intervals = slots_to_intervals(slots)
    if intervals:
        lines += [_interval_line(iv) for iv in intervals]
    else:
        lines.append("✅ Відключень не заплановано")

    off = total_hours(slots, OFF)
    lines += [
        "",
        f"🔌 Без світла: <b>{fmt_hours(off)} год</b>",
        f"💡 Зі світлом: <b>{fmt_hours(total_hours(slots, ON))} год</b>",
    ]

    if kind == CHANGED and old_slots is not None:
        old = slots_to_intervals(old_slots)
        was = ", ".join(iv.label() for iv in old) if old else "без відключень"
        diff = fmt_hours(off - total_hours(old_slots, OFF))
        if not diff.startswith("-") and diff != "0":
            diff = "+" + diff
        lines += ["", f"↩️ Було: <s>{was}</s>", f"Різниця: {diff} год без світла"]

    if day == now.date():
        status = _now_status(slots, now)
        if status:
            lines += ["", status]

    if updated:
        lines += ["", f"<i>Оновлено ДТЕК: {escape(updated)}</i>"]
    return "\n".join(lines)


def _how_it_works(dial: bool) -> str:
    picture = (
        "<b>Як читати картинку</b>\n"
        "Коло — це 24 години доби. Темні ділянки — світла немає, білі — світло є. "
        "Біля кола підписано точний час початку й кінця кожного відключення, "
        "у центрі — скільки годин без світла за добу. Під колом — ті самі інтервали списком.\n\n"
        if dial else
        "<b>Як читати картинку</b>\n"
        "Темні блоки на шкалі 00–24 — години без світла, поруч — точний час і тривалість.\n\n"
    )
    return (
        "<b>Коли приходять повідомлення</b>\n"
        "📅 <b>Графік на завтра</b> — щойно ДТЕК його опублікує (зазвичай увечері).\n"
        "⚠️ <b>Зміни</b> — якщо графік на сьогодні чи завтра оновили, надішлю новий і покажу, що було раніше.\n"
        "🔄 Дані перевіряю щохвилини, тож затримка — зазвичай кілька хвилин.\n"
        "🌙 Уночі (00:00–06:00) повідомлення приходять без звуку. Увімкнути звук — /night.\n"
        "🔕 Якщо нічого не змінюється — не турбую.\n\n"
        + picture +
        "<b>Кнопки внизу</b>\n"
        "📅 Графік — актуальний графік зараз\n"
        "➕ Додати чергу — підписатися ще на одну\n"
        "📋 Мої черги — переглянути, відписатися, звук уночі"
    )


def welcome_text(area: str = "", dial: bool = True) -> str:
    where = f" для {area}" if area else ""
    return (
        f"👋 Вітаю! Я надсилаю графіки відключень світла ДТЕК{where}.\n\n"
        "<b>Як почати</b>\n"
        "1️⃣ Оберіть свою чергу (її можна дізнатися на сайті ДТЕК за своєю адресою).\n"
        "2️⃣ Я одразу надішлю актуальний графік — на сьогодні і на завтра, якщо він уже є.\n"
        "3️⃣ Далі все приходить само — нічого натискати не треба.\n\n"
        + _how_it_works(dial)
    )


def help_text(area: str = "", dial: bool = True) -> str:
    where = f" для {area}" if area else ""
    return (
        f"💡 Бот надсилає графіки відключень світла ДТЕК{where}.\n\n"
        + _how_it_works(dial)
        + "\n\n<b>Команди</b>\n"
        "/start — обрати чергу\n"
        "/now — графік на сьогодні і завтра\n"
        "/my — мої черги / відписатися\n"
        "/night — звук уночі: увімкнути або вимкнути\n"
        "/stop — відписатися від усього"
    )


def night_status(sound: bool) -> str:
    return "🔔 Уночі (00:00–06:00) повідомлення приходять <b>зі звуком</b>." if sound \
        else "🌙 Уночі (00:00–06:00) повідомлення приходять <b>без звуку</b>."


ADMIN_HELP = (
    "<b>Команди адміністратора</b>\n"
    "/stats — статистика користувачів\n"
    "/users — список користувачів (останні 40)\n"
    "/send <i>текст</i> — повідомлення всім користувачам\n"
    "/broadcast — надіслати всім підписникам їхній актуальний графік"
)

