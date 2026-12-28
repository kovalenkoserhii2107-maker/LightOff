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
        self.silent = []

    async def send_photo(self, chat_id, photo, **kw):
        self.silent.append((chat_id, bool(kw.get("disable_notification"))))
        self.sent.append((chat_id, "photo"))
        return SimpleNamespace(photo=[SimpleNamespace(file_id=f"FILE{len(self.sent)}")])

    async def send_message(self, chat_id, text, **kw):
        self.silent.append((chat_id, bool(kw.get("disable_notification"))))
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


# ------------------------------------------------- режим обмеженого набору черг

def test_fixed_queues_flow(tmp_path):
    import datetime as dt

    from aiogram import Bot
    from aiogram.methods import AnswerCallbackQuery, EditMessageText, SendMessage, SendPhoto
    from aiogram.types import Message as TgMessage
    from aiogram.types import Update

    from lightoff.bot import LightOffBot

    calls = []

    class FakeBot(Bot):
        async def __call__(self, method, request_timeout=None):
            calls.append(method)
            if isinstance(method, (SendMessage, SendPhoto)):
                extra = {"photo": [{"file_id": "F", "file_unique_id": "U", "width": 1, "height": 1}]} \
                    if isinstance(method, SendPhoto) else {"text": method.text}
                return TgMessage(message_id=len(calls), date=dt.datetime.now(),
                                 chat={"id": method.chat_id, "type": "private"}, **extra)
            return True

    cfg = Config(bot_token="123456:TESTTOKEN0", regions=["kyiv-region"], db_path=tmp_path / "f.db",
                 fixed_queues=[("kyiv-region", "GPV3.1"), ("kyiv-region", "GPV6.1")])
    b = LightOffBot(cfg)
    fb = FakeBot("123456:TESTTOKEN0")
    b.bot = fb
    data = parse_payload("kyiv-region", FIXTURE.read_text(encoding="utf-8"), TZ)
    b.cache["kyiv-region"] = data
    b.cache_time["kyiv-region"] = 10**12
    b.now = lambda: datetime.combine(min(data.days), datetime.min.time(), TZ).replace(hour=12)

    user = {"id": 9, "is_bot": False, "first_name": "Оля"}
    chat = {"id": 9, "type": "private", "first_name": "Оля"}

    def message(text, n=[0]):
        n[0] += 1
        return Update.model_validate({"update_id": n[0], "message": {
            "message_id": n[0], "date": 0, "chat": chat, "from": user, "text": text,
            "entities": [{"type": "bot_command", "offset": 0, "length": len(text)}] if text.startswith("/") else []}},
            context={"bot": fb})

    def press(data_, n=[100]):
        n[0] += 1
        return Update.model_validate({"update_id": n[0], "callback_query": {
            "id": str(n[0]), "from": user, "chat_instance": "c", "data": data_,
            "message": {"message_id": 1, "date": 1796990000, "chat": chat, "text": "x"}}}, context={"bot": fb})

    # старий підписник іншої черги — буде відписаний і отримає пропозицію
    b.storage.subscribe(5, "kyiv-region", "GPV1.1")
    run(b.migrate_to_fixed())
    assert b.storage.user_subscriptions(5) == []
    note = [c for c in calls if isinstance(c, SendMessage) and c.chat_id == 5][0]
    assert "Черга 3.1 і Черга 6.1" in note.text

    calls.clear()
    run(b.dp.feed_update(fb, message("/start")))
    picker = [c for c in calls if isinstance(c, SendMessage)][-1]
    labels = [btn.text for row in picker.reply_markup.inline_keyboard for btn in row]
    assert labels == ["Черга 3.1", "Черга 6.1"]  # одразу вибір черги, без регіонів

    calls.clear()
    run(b.dp.feed_update(fb, press("g:kyiv-region:GPV6.1")))
    assert b.storage.user_subscriptions(9) == [("kyiv-region", "GPV6.1")]
    kinds = [type(c).__name__ for c in calls]
    assert "SendPhoto" in kinds and kinds.index("SendPhoto") < len(kinds) - 1  # фото, потім текст
    edit = [c for c in calls if isinstance(c, EditMessageText)][0]
    assert [btn.text for row in edit.reply_markup.inline_keyboard for btn in row] == ["Черга 3.1", "✅ Черга 6.1"]
    text = [c for c in calls if isinstance(c, SendMessage)][-1].text
    assert "📍 Черга 6.1" in text and "Київщина" not in text

    # повторне натискання: Telegram каже «message is not modified» — графік усе одно приходить
    from aiogram.exceptions import TelegramBadRequest

    send = FakeBot.__call__

    async def not_modified(self, method, request_timeout=None):
        if isinstance(method, EditMessageText):
            raise TelegramBadRequest(method=method, message="Bad Request: message is not modified: ...")
        return await send(self, method, request_timeout)

    calls.clear()
    FakeBot.__call__ = not_modified
    run(b.dp.feed_update(fb, press("g:kyiv-region:GPV6.1")))
    FakeBot.__call__ = send
    assert [type(c).__name__ for c in calls if isinstance(c, (SendPhoto, SendMessage))][:2] == ["SendPhoto", "SendMessage"]

    calls.clear()
    run(b.dp.feed_update(fb, press("g:kyiv-region:GPV1.1")))  # не дозволена черга
    assert any(isinstance(c, AnswerCallbackQuery) and c.show_alert for c in calls)
    assert b.storage.user_subscriptions(9) == [("kyiv-region", "GPV6.1")]
    run(fb.session.close())
    run(b.http.aclose())


def _fixed_bot(tmp_path, fixed):
    import datetime as dt

    from aiogram import Bot
    from aiogram.methods import SendMessage, SendPhoto
    from aiogram.types import Message as TgMessage
    from aiogram.types import Update

    from lightoff.bot import LightOffBot

    calls = []

    class FakeBot(Bot):
        async def __call__(self, method, request_timeout=None):
            calls.append(method)
            if isinstance(method, (SendMessage, SendPhoto)):
                extra = {"photo": [{"file_id": "F", "file_unique_id": "U", "width": 1, "height": 1}]} \
                    if isinstance(method, SendPhoto) else {"text": method.text}
                return TgMessage(message_id=len(calls), date=dt.datetime.now(),
                                 chat={"id": method.chat_id, "type": "private"}, **extra)
            return True

    b = LightOffBot(Config(bot_token="123456:TESTTOKEN0", regions=["kyiv-region"],
                           db_path=tmp_path / "w.db", fixed_queues=fixed))
    fb = FakeBot("123456:TESTTOKEN0")
    b.bot = fb
    data = parse_payload("kyiv-region", FIXTURE.read_text(encoding="utf-8"), TZ)
    b.cache["kyiv-region"] = data
    b.cache_time["kyiv-region"] = 10**12
    b.now = lambda: datetime.combine(min(data.days), datetime.min.time(), TZ).replace(hour=12)
    user = {"id": 9, "is_bot": False, "first_name": "Оля"}
    chat = {"id": 9, "type": "private", "first_name": "Оля"}
    counter = [0]

    def message(text):
        counter[0] += 1
        return Update.model_validate({"update_id": counter[0], "message": {
            "message_id": counter[0], "date": 1796990000, "chat": chat, "from": user, "text": text,
            "entities": [{"type": "bot_command", "offset": 0, "length": len(text)}] if text.startswith("/") else []}},
            context={"bot": fb})

    def press(data_):
        counter[0] += 1
        return Update.model_validate({"update_id": counter[0], "callback_query": {
            "id": str(counter[0]), "from": user, "chat_instance": "c", "data": data_,
            "message": {"message_id": 1, "date": 1796990000, "chat": chat, "text": "x"}}}, context={"bot": fb})

    return b, fb, calls, message, press


def test_all_queues_of_region(tmp_path):
    from aiogram.methods import AnswerCallbackQuery, EditMessageText, SendMessage

    b, fb, calls, message, press = _fixed_bot(tmp_path, [("kyiv-region", "*")])
    b.storage.subscribe(5, "kyiv", "GPV1.1")          # інший регіон — прибирається
    b.storage.subscribe(6, "kyiv-region", "GPV2.2")   # будь-яка черга регіону — лишається
    run(b.migrate_to_fixed())
    assert b.storage.user_subscriptions(5) == [] and b.storage.user_subscriptions(6) == [("kyiv-region", "GPV2.2")]
    assert any(isinstance(c, SendMessage) and c.chat_id == 5 for c in calls)
    assert not any(isinstance(c, SendMessage) and c.chat_id == 6 for c in calls)

    calls.clear()
    run(b.dp.feed_update(fb, message("/start")))
    kb = [c for c in calls if isinstance(c, SendMessage)][-1].reply_markup.inline_keyboard
    labels = [btn.text for row in kb for btn in row]
    assert len(labels) == 12 and labels[:3] == ["Черга 1.1", "Черга 1.2", "Черга 2.1"]
    assert all(len(row) == 3 for row in kb)

    calls.clear()
    run(b.dp.feed_update(fb, press("g:kyiv-region:GPV5.2")))
    assert b.storage.user_subscriptions(9) == [("kyiv-region", "GPV5.2")]
    edit = [c for c in calls if isinstance(c, EditMessageText)][0]
    assert "✅ Черга 5.2" in [btn.text for row in edit.reply_markup.inline_keyboard for btn in row]

    calls.clear()
    run(b.dp.feed_update(fb, press("g:kyiv:GPV1.1")))
    assert any(isinstance(c, AnswerCallbackQuery) and c.show_alert for c in calls)
    run(fb.session.close())
    run(b.http.aclose())


def test_branding_applied_once(tmp_path):
    from aiogram.methods import SetMyDescription, SetMyProfilePhoto, SetMyShortDescription

    from lightoff.branding import apply_branding, description, render_logo, short_description
    from lightoff.storage import Storage

    assert render_logo()[:3] == b"\xff\xd8\xff"  # JPEG
    assert len(short_description(["odesa"])) <= 120 and "Одещини" in short_description(["odesa"])
    assert len(description(["odesa"])) <= 512

    calls = []

    class FakeBot:
        async def set_my_short_description(self, text):
            calls.append(SetMyShortDescription(short_description=text))

        async def set_my_description(self, text):
            calls.append(SetMyDescription(description=text))

        async def set_my_profile_photo(self, photo):
            calls.append(SetMyProfilePhoto(photo=photo))

    st = Storage(tmp_path / "b.db")
    run(apply_branding(FakeBot(), st, ["odesa"]))
    assert [type(c).__name__ for c in calls] == ["SetMyShortDescription", "SetMyDescription", "SetMyProfilePhoto"]
    calls.clear()
    run(apply_branding(FakeBot(), st, ["odesa"]))  # аватар не перезавантажується
    assert [type(c).__name__ for c in calls] == ["SetMyShortDescription", "SetMyDescription"]


def test_welcome_new_and_returning(tmp_path):
    import re

    from aiogram.methods import SendMessage

    b, fb, calls, message, press = _fixed_bot(tmp_path, [("kyiv-region", "*")])
    run(b.dp.feed_update(fb, message("/start")))
    first = [c for c in calls if isinstance(c, SendMessage)][0].text
    assert "Як почати" in first and "Графік на завтра" in first and "щохвилини" in first and "/night" in first
    assert len(first) < 4096
    for tag in ("b",):  # HTML-теги збалансовані
        assert len(re.findall(f"<{tag}>", first)) == len(re.findall(f"</{tag}>", first))

    run(b.dp.feed_update(fb, press("g:kyiv-region:GPV3.1")))
    calls.clear()
    run(b.dp.feed_update(fb, message("/start")))
    again = [c for c in calls if isinstance(c, SendMessage)][0].text
    assert "З поверненням" in again and "Черга 3.1" in again and "Як почати" not in again

    calls.clear()
    run(b.dp.feed_update(fb, message("/help")))
    assert "Коли приходять повідомлення" in [c for c in calls if isinstance(c, SendMessage)][0].text
    run(fb.session.close())
    run(b.http.aclose())


def test_sun_times_odesa():
    from datetime import date as _date

    from lightoff.sun import day_weight_fn, sun_times

    rise, sett = sun_times(_date(2026, 12, 15))
    assert abs(rise - (7 * 60 + 35)) <= 4 and abs(sett - (16 * 60 + 11)) <= 4
    rise, sett = sun_times(_date(2026, 6, 21))  # літній час (UTC+3)
    assert abs(rise - (5 * 60 + 5)) <= 4 and abs(sett - (20 * 60 + 54)) <= 4
    w = day_weight_fn(_date(2026, 12, 15))
    assert w(12) == 1.0 and w(0) == 0.0 and 0 < w(16.4) < 1


def test_restart_with_new_version_sends_nothing(bot, monkeypatch):
    """Оновлення бота: та сама база й ті самі дані — жодних повторних розсилок; зміни — новий формат."""
    import lightoff.bot as botmod
    from lightoff.bot import LightOffBot

    bot.cfg.image_style = "dial"
    bot.cfg.broadcast_tag = "already-sent"
    bot.storage.subscribe(111, "kyiv-region", "GPV1.1")
    run(bot.check_all())  # початковий стан
    bot.storage.set_meta("broadcast_tag", "already-sent")
    bot.storage.commit()

    # «нова версія» на тій самій базі
    b2 = LightOffBot(bot.cfg)
    b2.now, b2.raw, b2.fake = bot.now, bot.raw, FakeTelegram()
    b2.bot = b2.fake

    async def fake_fetch(region):
        data = parse_payload(region, json.dumps(b2.raw), TZ)
        b2.cache[region] = data
        return data

    b2.fetch = fake_fetch
    calls = []
    real = botmod.render_dial
    monkeypatch.setattr(botmod, "render_dial", lambda *a, **kw: calls.append(kw) or real(*a, **kw))

    run(b2.check_all())
    run(b2.migrate_to_fixed())
    run(b2.startup_broadcast())
    assert b2.fake.sent == []

    data = b2.raw["fact"]["data"]
    today_ts = next(iter(data))
    old = hours_to_slots(data[today_ts]["GPV1.1"])
    data[today_ts]["GPV1.1"] = hours(off=(3, 4, 5, 20))
    run(b2.check_all())
    assert [m if m == "photo" else "text" for _, m in b2.fake.sent] == ["photo", "text"]
    assert calls and calls[-1]["old_slots"] == old


def test_hours_word():
    from lightoff.schedule import hours_word

    got = {v: hours_word(v) for v in (0, 1, 2, 4, 5, 11, 12, 14, 21, 22, 24, 10.5)}
    assert got == {0: "годин", 1: "година", 2: "години", 4: "години", 5: "годин", 11: "годин", 12: "годин",
                   14: "годин", 21: "година", 22: "години", 24: "години", 10.5: "години"}


def test_night_messages_are_silent(bot):
    noon = bot.now()
    bot.storage.subscribe(111, "kyiv-region", "GPV1.1")
    bot.storage.subscribe(222, "kyiv-region", "GPV1.1")
    bot.storage.set_night_sound(222, True)  # сам увімкнув звук
    run(bot.check_all())
    data = bot.raw["fact"]["data"]
    day = data[next(iter(data))]

    # (година, хвилина) -> чи тихо для 111; межі: 00:00 тихо, 06:00 вже зі звуком
    for k, (h, m, quiet) in enumerate([(0, 0, True), (5, 59, True), (6, 0, False), (12, 0, False), (23, 59, False)]):
        bot.now = lambda h=h, m=m: noon.replace(hour=h, minute=m)
        day["GPV1.1"] = hours(off=(k + 1, k + 2))
        bot.fake.silent.clear()
        run(bot.check_all())
        assert sorted(bot.fake.silent) == [(111, quiet), (111, quiet), (222, False), (222, False)], (h, m)

    # відповідь на дію користувача — завжди звичайна, адмінська розсилка — теж тиха
    bot.now = lambda: noon.replace(hour=3)
    bot.fake.silent.clear()
    run(bot.send_current(111, "kyiv-region", "GPV1.1"))
    assert bot.fake.silent == [(111, False), (111, False)]
    bot.fake.silent.clear()
    run(bot.broadcast_text("привіт"))
    run(bot.broadcast_current("вступ"))
    assert (111, False) not in bot.fake.silent and (222, True) not in bot.fake.silent


def test_night_toggle_buttons(tmp_path):
    from aiogram.methods import EditMessageText, SendMessage

    b, fb, calls, message, press = _fixed_bot(tmp_path, [("kyiv-region", "*")])
    b.storage.subscribe(9, "kyiv-region", "GPV3.1")

    def buttons(m):
        return {btn.text: btn.callback_data for row in m.reply_markup.inline_keyboard for btn in row}

    for command, screen in (("/night", "night"), ("/my", "my")):
        calls.clear()
        run(b.dp.feed_update(fb, message(command)))
        sent = [c for c in calls if isinstance(c, SendMessage)][-1]
        assert "без звуку" in sent.text and buttons(sent)["🔔 Увімкнути звук уночі"] == f"n:{screen}:1"
        run(b.dp.feed_update(fb, press(f"n:{screen}:1")))
        edit = [c for c in calls if isinstance(c, EditMessageText)][-1]
        assert b.storage.night_sound(9) and "зі звуком" in edit.text
        assert buttons(edit)["🌙 Вимкнути звук уночі"] == f"n:{screen}:0"
        run(b.dp.feed_update(fb, press(f"n:{screen}:0")))
        assert not b.storage.night_sound(9)
    assert b.storage.user_subscriptions(9) == [("kyiv-region", "GPV3.1")]


def test_night_sound_column_added_to_old_db(tmp_path):
    import sqlite3

    from lightoff.storage import Storage

    path = tmp_path / "old.db"
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE users (chat_id INTEGER PRIMARY KEY, kind TEXT, username TEXT, name TEXT, "
               "first_seen INTEGER NOT NULL, last_seen INTEGER NOT NULL, blocked INTEGER NOT NULL DEFAULT 0)")
    db.execute("INSERT INTO users VALUES (7, 'private', NULL, 'Оля', 1, 2, 0)")
    db.commit()
    db.close()
    st = Storage(path)
    assert not st.night_sound(7) and [r[0] for r in st.users_list()] == [7]
    st.set_night_sound(7, True)
    st.touch_user(7, "private", None, "Оля")
    assert st.night_sound(7) and Storage(path).night_sound(7)


def test_blank_tomorrow_is_not_a_schedule(bot):
    """ДТЕК заводить завтрашній день порожнім до публікації: не розсилаємо його і не звемо перший графік змінами."""
    for chat, group in ((111, "GPV1.1"), (222, "GPV2.1")):
        bot.storage.subscribe(chat, "kyiv-region", group)
    run(bot.check_all())
    data = bot.raw["fact"]["data"]
    today_ts = next(iter(data))
    tomorrow_ts = str(int(today_ts) + 86400)
    data[tomorrow_ts] = {g: hours(off=()) for g in data[today_ts]}
    run(bot.check_all())
    assert bot.fake.sent == []
    run(bot.send_current(111, "kyiv-region", "GPV1.1"))  # кнопка «Графік» теж не показує заготовку
    assert not any("завтра" in m for _, m in bot.fake.sent)

    bot.fake.sent.clear()
    data[tomorrow_ts]["GPV1.1"] = hours(off=(11, 12, 13, 14))
    run(bot.check_all())
    texts = {c: m for c, m in bot.fake.sent if m != "photo"}
    assert "Графік на завтра" in texts[111] and "Зміни" not in texts[111] and "Було" not in texts[111]
    assert "Відключень не заплановано" in texts[222]  # графік є, у цієї черги відключень немає

    bot.fake.sent.clear()  # далі — справжні зміни
    data[tomorrow_ts]["GPV1.1"] = hours(off=(11, 12))
    run(bot.check_all())
    assert "Зміни в графіку на завтра" in bot.fake.sent[1][1] and {c for c, _ in bot.fake.sent} == {111}


def test_blank_day_saved_by_old_version(bot):
    """Заготовка, яку вже зберегла стара версія, теж не перетворює перший графік на «Зміни»."""
    bot.storage.subscribe(111, "kyiv-region", "GPV1.1")
    run(bot.check_all())
    data = bot.raw["fact"]["data"]
    today_ts = next(iter(data))
    tomorrow_ts = str(int(today_ts) + 86400)
    tomorrow = bot.now().date() + timedelta(days=1)
    for g in data[today_ts]:
        bot.storage.save_slots("kyiv-region", g, tomorrow, "0" * 48, None)
    data[tomorrow_ts] = {g: hours(off=()) for g in data[today_ts]}
    data[tomorrow_ts]["GPV1.1"] = hours(off=(11, 12))
    run(bot.check_all())
    assert "Графік на завтра" in bot.fake.sent[1][1] and "Було" not in bot.fake.sent[1][1]


def test_day_without_outages_is_announced_when_it_comes(bot):
    bot.storage.subscribe(111, "kyiv-region", "GPV1.1")
    run(bot.check_all())
    data = bot.raw["fact"]["data"]
    today_ts = next(iter(data))
    data[str(int(today_ts) + 86400)] = {g: hours(off=()) for g in data[today_ts]}
    run(bot.check_all())
    assert bot.fake.sent == []
    midnight = bot.now() + timedelta(hours=12, minutes=5)
    bot.now = lambda: midnight
    run(bot.check_all())
    assert "Графік на сьогодні" in bot.fake.sent[1][1] and "Відключень не заплановано" in bot.fake.sent[1][1]
    bot.fake.sent.clear()
    run(bot.check_all())
    assert bot.fake.sent == []
