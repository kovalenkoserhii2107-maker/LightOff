import asyncio
import copy
import json
from datetime import date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from lightoff.config import Config
from lightoff.messages import CHANGED, NEW, schedule_text
from lightoff.render import render_schedule
from lightoff.schedule import hours_to_slots, parse_payload, slots_to_intervals, total_hours

TZ = ZoneInfo("Europe/Kyiv")
FIXTURE = Path(__file__).parent / "fixtures" / "kyiv-region.json"


def hours(off=(), first=(), second=(), maybe=()):
    h = {str(i): "yes" for i in range(1, 25)}
    for i in off:
        h[str(i)] = "no"
    for i in first:
        h[str(i)] = "first"
    for i in second:
        h[str(i)] = "second"
    for i in maybe:
        h[str(i)] = "maybe"
    return h


def test_intervals_like_screenshot():
    slots = hours_to_slots(hours(off=(3, 4, 5, 12, 13, 14, 20, 21, 22), first=(6,), second=(11, 19)))
    labels = [iv.label() for iv in slots_to_intervals(slots)]
    assert labels == ["02:00 – 05:30", "10:30 – 14:00", "18:30 – 22:00"]
    assert total_hours(slots) == 10.5


def test_possible_outages_are_ignored():
    slots = hours_to_slots(hours(off=(1,), maybe=(5, 6)))
    assert [iv.label() for iv in slots_to_intervals(slots)] == ["00:00 – 01:00"]


def test_parse_mirror_json():
    data = parse_payload("kyiv-region", FIXTURE.read_text(encoding="utf-8"), TZ)
    assert data.days and data.groups()
    assert data.group_name("GPV1.1") == "Черга 1.1"
    assert all(len(s) == 48 for g in data.days.values() for s in g.values())


def test_parse_dtek_html():
    raw = json.loads(FIXTURE.read_text(encoding="utf-8"))
    html = (
        "<html><script>DisconSchedule.preset = " + json.dumps(raw["preset"]) + "\n"
        "DisconSchedule.fact = " + json.dumps(raw["fact"]) + ";</script></html>"
    )
    a = parse_payload("x", html, TZ)
    b = parse_payload("x", FIXTURE.read_text(encoding="utf-8"), TZ)
    assert a.days == b.days and a.updated == b.updated


def test_text_and_image():
    slots = hours_to_slots(hours(off=(3, 4), second=(10,)))
    now = datetime(2026, 12, 11, 9, 40, tzinfo=TZ)
    text = schedule_text(kind=CHANGED, day=now.date(), now=now, region_name="м. Київ",
                         group_name="Черга 3.1", slots=slots, updated="11.12, 08:15", old_slots="0" * 48)
    assert "Зміни в графіку на сьогодні" in text
    assert "02:00 – 04:00" in text and "09:30 – 10:00" in text
    assert "Було:" in text and "Зараз світла немає (до 10:00)" in text
    png = render_schedule(now.date(), "Черга 3.1", slots, "11.12, 08:15")
    assert png[:8] == b"\x89PNG\r\n\x1a\n"


# ---------------------------------------------------------------- потік бота

class FakeTelegram:
    def __init__(self):
        self.sent = []

    async def send_photo(self, chat_id, photo, **kw):
        self.sent.append((chat_id, "photo"))
        return SimpleNamespace(photo=[SimpleNamespace(file_id=f"FILE{len(self.sent)}")])

    async def send_message(self, chat_id, text, **kw):
        self.sent.append((chat_id, text))
        return SimpleNamespace()


@pytest.fixture
def bot(tmp_path):
    from lightoff.bot import LightOffBot

    cfg = Config(bot_token="123456:TEST", regions=["kyiv-region"], db_path=tmp_path / "t.db")
    b = LightOffBot(cfg)
    raw = json.loads(FIXTURE.read_text(encoding="utf-8"))
    today = datetime.fromtimestamp(int(next(iter(raw["fact"]["data"]))), TZ).date()
    b.now = lambda: datetime.combine(today, datetime.min.time(), TZ).replace(hour=12)
    b.raw = raw
    b.fake = FakeTelegram()
    b.bot = b.fake

    async def fake_fetch(region):
        data = parse_payload(region, json.dumps(b.raw), TZ)
        b.cache[region] = data
        return data

    b.fetch = fake_fetch
    return b


def run(coro):
    return asyncio.run(coro)


def test_flow_baseline_new_day_and_change(bot):
    bot.storage.subscribe(111, "kyiv-region", "GPV1.1")
    bot.storage.subscribe(222, "kyiv-region", "GPV1.1")
    bot.storage.subscribe(333, "kyiv-region", "GPV2.1")

    run(bot.check_all())  # перший запуск — лише запам'ятовуємо
    assert bot.fake.sent == []

    run(bot.check_all())  # нічого не змінилось
    assert bot.fake.sent == []

    # з'явився графік на завтра
    data = bot.raw["fact"]["data"]
    today_ts = next(iter(data))
    tomorrow_ts = str(int(today_ts) + 86400)
    data[tomorrow_ts] = copy.deepcopy(data[today_ts])
    data[tomorrow_ts]["GPV1.1"] = hours(off=(3, 4, 5, 12, 13, 14), first=(6,), second=(11,))
    run(bot.check_all())
    chats = [c for c, _ in bot.fake.sent]
    assert sorted(set(chats)) == [111, 222, 333]
    # для кожного чату: спершу фото, одразу після нього — текст
    for chat in (111, 222, 333):
        msgs = [m for c, m in bot.fake.sent if c == chat]
        assert msgs[0] == "photo" and "Графік на завтра" in msgs[1] and len(msgs) == 2
    assert "02:00 – 05:30" in [m for c, m in bot.fake.sent if c == 111][1]

    # графік на завтра змінився лише для 1.1
    bot.fake.sent.clear()
    data[tomorrow_ts]["GPV1.1"] = hours(off=(3, 4, 5))
    run(bot.check_all())
    assert sorted({c for c, _ in bot.fake.sent}) == [111, 222]
    text = bot.fake.sent[1][1]
    assert "Зміни в графіку на завтра" in text and "Було:" in text

    # повтор без змін — тиша
    bot.fake.sent.clear()
    run(bot.check_all())
    assert bot.fake.sent == []


def test_subscribe_sends_current(bot):
    run(bot.send_current(555, "kyiv-region", "GPV1.1"))
    assert [m if m == "photo" else "text" for _, m in bot.fake.sent] == ["photo", "text"]
    assert "Графік на сьогодні" in bot.fake.sent[1][1]


def test_default_queue_button(bot):
    bot.cfg.default_region, bot.cfg.default_group = "kyiv-region", "GPV3.1"
    first = bot.regions_kb().inline_keyboard[0][0]
    assert first.callback_data == "g:kyiv-region:GPV3.1" and "Київщина" in first.text


def test_dial_render():
    from lightoff.render_dial import render_dial

    for slots in ("0" * 48, "1" * 48, hours_to_slots(hours(off=(1, 24), second=(12,)))):
        assert render_dial(date(2026, 12, 11), "Черга 3.1", slots, "11.12, 08:15", "Одещина")[:4] == b"\x89PNG"



def test_user_tracking_and_admin_stats(bot):
    st = bot.storage
    st.touch_user(1, "private", "ivan", "Іван Петренко")
    st.touch_user(2, "group", None, "Будинок 3/3")
    st.subscribe(1, "odesa", "GPV3.1")
    st.subscribe(2, "odesa", "GPV3.1")
    st.subscribe(3, "kyiv", "GPV1.1")  # старий підписник без запису в users
    st.mark_blocked(2)
    s = st.stats()
    assert s["users"] == 2 and s["blocked"] == 1 and s["groups"] == 1 and s["subscribed"] == 2
    rows = {r[0]: r for r in st.users_list()}
    assert rows[1][3] == "Іван Петренко" and rows[1][7] == "odesa:GPV3.1"
    assert rows[2][6] == 1 and st.subscribers("odesa", "GPV3.1") == [1]
    st.touch_user(2, "group", None, None)  # повернулися — розблоковано, назва збереглася
    assert {r[0]: r for r in st.users_list()}[2][3] == "Будинок 3/3"
    st.add_admin(10)
    assert bot.is_admin(10) and not bot.is_admin(1)


def test_migration_adds_old_subscribers(tmp_path):
    from lightoff.storage import Storage

    s1 = Storage(tmp_path / "x.db")
    s1.subscribe(77, "odesa", "GPV3.1")
    s1.db.execute("DELETE FROM users")
    s1.db.commit()
    s1.db.close()
    s2 = Storage(tmp_path / "x.db")
    assert 77 in s2.active_user_ids()


def test_startup_broadcast_once(bot):
    bot.storage.subscribe(111, "kyiv-region", "GPV1.1")
    bot.storage.subscribe(111, "kyiv-region", "GPV2.1")
    bot.storage.subscribe(222, "kyiv-region", "GPV1.1")
    bot.cfg.broadcast_tag, bot.cfg.broadcast_text = "dial-v1", "🆕 Новий вигляд"
    run(bot.startup_broadcast())
    m111 = [m for c, m in bot.fake.sent if c == 111]
    assert m111[0] == "🆕 Новий вигляд" and m111.count("photo") == 2 and len(m111) == 5
    bot.fake.sent.clear()
    run(bot.startup_broadcast())  # той самий тег — повторно не надсилає
    assert bot.fake.sent == []


def test_blocked_user_is_marked(bot):
    from aiogram.exceptions import TelegramForbiddenError
    from aiogram.methods import SendMessage

    bot.storage.touch_user(5, "private", None, "X")
    bot.storage.subscribe(5, "kyiv-region", "GPV1.1")

    async def forbidden():
        raise TelegramForbiddenError(method=SendMessage(chat_id=5, text="x"), message="Forbidden: bot was blocked by the user")

    run(bot._call(5, forbidden))
    assert bot.storage.stats()["blocked"] == 1 and bot.storage.user_subscriptions(5) == []
