"""𝗦𝘁𝗲𝗽𝗵𝗮𝗻𝗶𝗲 — бот-модератор для Telegram (aiogram 3)."""
import asyncio
import logging
import os
import random
import re
import sqlite3
import time
from collections import defaultdict, deque
from datetime import datetime, timedelta, timezone
from html import escape

from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.types import (BotCommand, CallbackQuery, ChatPermissions,
                           InlineKeyboardButton, InlineKeyboardMarkup, Message)

TOKEN = ""  # оставь пустым: токен лежит в файле token.txt

NAME = "𝗦𝘁𝗲𝗽𝗵𝗮𝗻𝗶𝗲"
ALLOWED_CHATS = {-1004349507406, -1003887591413}  # бот работает только здесь
COIN = "🪙"
START_COINS, MAX_BET = 100, 10000
WORK_COOLDOWN, BONUS_COOLDOWN, DAILY_BONUS = 3600, 86400, 200
WARN_LIMIT = 3
FLOOD_COUNT, FLOOD_SECONDS = 6, 7
REP_COOLDOWN = 60

# ───────────────────────── База данных ─────────────────────────
# /app/data на хостинге сохраняется между пересборками
DATA_DIR = "/app/data" if os.path.isdir("/app/data") else "."
db = sqlite3.connect(os.getenv("DB_PATH", os.path.join(DATA_DIR, "stephanie.db")))
db.executescript("""
CREATE TABLE IF NOT EXISTS users(chat INT, user INT, username TEXT, name TEXT,
    msgs INT DEFAULT 0, rep INT DEFAULT 0, warns INT DEFAULT 0, PRIMARY KEY(chat, user));
CREATE TABLE IF NOT EXISTS chats(chat INT PRIMARY KEY, rules TEXT, welcome TEXT,
    antilink INT DEFAULT 0, antiflood INT DEFAULT 1);
CREATE TABLE IF NOT EXISTS wallet(chat INT, user INT, coins INT, bio TEXT DEFAULT '',
    job TEXT DEFAULT 'courier', shifts INT DEFAULT 0, last_work REAL DEFAULT 0,
    last_bonus REAL DEFAULT 0, PRIMARY KEY(chat, user));
CREATE TABLE IF NOT EXISTS gifts(chat INT, user INT, item TEXT, sender TEXT);
CREATE TABLE IF NOT EXISTS mods(chat INT, user INT, name TEXT, PRIMARY KEY(chat, user));
CREATE TABLE IF NOT EXISTS log(chat INT, user INT, action TEXT, moder TEXT, reason TEXT, ts REAL);
CREATE TABLE IF NOT EXISTS words(chat INT, word TEXT, PRIMARY KEY(chat, word));
CREATE TABLE IF NOT EXISTS emoji(char TEXT PRIMARY KEY, id TEXT);
CREATE TABLE IF NOT EXISTS ranked(chat INT, user INT, stars INT DEFAULT 0, wins INT DEFAULT 0,
    games INT DEFAULT 0, last REAL DEFAULT 0, PRIMARY KEY(chat, user));
CREATE TABLE IF NOT EXISTS rankemoji(tier INT PRIMARY KEY, char TEXT, id TEXT);
CREATE TABLE IF NOT EXISTS locks(chat INT PRIMARY KEY, perms TEXT);
""")


def run(sql, *args):
    with db:
        return db.execute(sql, args).fetchone()


def touch(chat, user, username, name, msgs=0):
    run("INSERT INTO users(chat,user,username,name,msgs) VALUES(?,?,?,?,?) "
        "ON CONFLICT(chat,user) DO UPDATE SET username=excluded.username, "
        "name=excluded.name, msgs=msgs+excluded.msgs",
        chat, user, (username or "").lower(), name, msgs)


def setting(chat, key):
    run("INSERT OR IGNORE INTO chats(chat) VALUES(?)", chat)
    return run(f"SELECT {key} FROM chats WHERE chat=?", chat)[0]


def set_setting(chat, key, value):
    setting(chat, key)
    run(f"UPDATE chats SET {key}=? WHERE chat=?", value, chat)


# ───────────────────────── Оформление ─────────────────────────
def card(title, body, footer=""):
    text = f"<b>{title}</b>\n<blockquote>{body}</blockquote>"
    return text + (f"\n<i>{footer}</i>" if footer else "")


def mention(user_id, name):
    return f'<a href="tg://user?id={user_id}"><b>{escape(name)}</b></a>'


SECTIONS = {
    "mod": ("🔨 Модерация",
            "<b>/ban</b> [срок] [причина] — забанить\n"
            "<b>/unban</b> — разбанить\n"
            "<b>/kick</b> — выгнать\n"
            "<b>/mute</b> [срок] [причина] — заглушить\n"
            "<b>/unmute</b> — вернуть голос\n"
            "<b>/warn</b> [причина] — предупреждение\n"
            "<b>/unwarn</b> — снять одно\n"
            "<b>/warns</b> — сколько предупреждений\n\n"
            "Цель: ответом на сообщение, <code>@username</code> или ID.\n"
            "Срок: <code>10m</code>, <code>2h</code>, <code>3d</code>, <code>1w</code>"),
    "guard": ("🛡 Защита",
              "<b>/antilink</b> on|off — удалять ссылки\n"
              "<b>/antiflood</b> on|off — глушить за флуд\n"
              "<b>/del</b> — удалить сообщение (ответом)\n"
              "<b>/purge</b> — удалить всё от ответа (до 100)\n"
              "<b>/report</b> — позвать админов"),
    "chat": ("💬 Чат",
             "<b>/rules</b> — правила\n"
             "<b>/setrules</b> текст — задать правила\n"
             "<b>/setwelcome</b> текст — приветствие\n"
             "(метки <code>{name}</code> и <code>{chat}</code>)\n"
             "<b>/pin</b> — закрепить (ответом)\n"
             "<b>/unpin</b> — открепить"),
    "me": ("⭐ Профиль",
           "<b>/card</b> — твоя карточка\n"
           "<b>/id</b> — ID пользователя и чата\n"
           "<b>/top</b> — самые активные\n"
           "<b>+</b> или <b>спасибо</b> ответом — репутация"),
    "fun": ("🎲 Игры",
            "<b>/dice</b> — кубик\n"
            "<b>/coin</b> — орёл или решка\n"
            "<b>/dart</b> — дартс\n"
            "<b>/rps</b> камень|ножницы|бумага\n"
            "<b>/guess</b> — угадай число (+30)\n"
            "<b>/quiz</b> — викторина (+20)\n"
            "<b>/ball</b> вопрос — шар судьбы"),
    "rank": ("🏆 Рейтинг",
             "<b>/ranked</b> — сыграть матч (раз в 2 мин)\n"
             "<b>/rank</b> — твой ранг\n"
             "<b>/ranks</b> — все ранги\n"
             "<b>/rtop</b> — лидеры\n"
             "<b>/setrank</b> — значки рангов (админам)\n\n"
             "<i>Победа: +1 ⭐ и монеты. Поражение: −1 ⭐</i>"),
    "rp": ("🎭 Действия",
           "Напиши слово <b>ответом</b> на сообщение:\n"
           "<code>удар</code>, <code>пинок</code>, <code>щелбан</code>, <code>укус</code>,\n"
           "<code>обнять</code>, <code>погладить</code>, <code>пять</code>, <code>пожать руку</code>,\n"
           "<code>угостить</code>, <code>пощекотать</code>"),
    "money": ("💰 Экономика",
              "<b>/balance</b> — кошелёк\n"
              "<b>/bonus</b> — ежедневный бонус\n"
              "<b>/work</b> — смена (раз в час)\n"
              "<b>/jobs</b> — список работ\n"
              "<b>/job</b> номер — устроиться\n"
              "<b>/pay</b> сумма — перевод (ответом)\n"
              "<b>/rich</b> — богачи"),
    "casino": ("🎰 Казино",
               "<b>/slots</b> ставка — 2 одинаковых x1.5, 3 — x10\n"
               "<b>/roulette</b> ставка red|black|green\n"
               "<b>/flip</b> ставка — монетка x1.9\n"
               "<b>/cube</b> ставка 1-6 — угадай грань x5\n"
               "<b>/duel</b> ставка — дуэль (ответом)\n\n"
               "<i>Только игровые монеты, не деньги</i>"),
    "gift": ("🎁 Подарки",
             "<b>/shop</b> — витрина\n"
             "<b>/gift</b> номер — подарить (ответом)\n"
             "<b>/card</b> — карточка с подарками\n"
             "<b>/setbio</b> текст — описание о себе"),
    "staff": ("👮 Админам",
              "<b>/addmod</b>, <b>/delmod</b> — модераторы бота\n"
              "<b>/staff</b> — кто следит за чатом\n"
              "<b>/history</b> — наказания участника\n"
              "<b>/lock</b>, <b>/unlock</b> — закрыть чат\n"
              "<b>/addword</b>, <b>/delword</b>, <b>/words</b> — стоп-слова\n"
              "<b>/announce</b> текст — объявление\n"
              "<b>/grant</b> сумма — выдать монеты\n"
              "<b>/stats</b> — статистика чата\n"
              "<b>/setemoji</b> + прем-эмодзи — заменить обычные\n"
              "<b>/delemoji</b> — вернуть обычные\n\n"
              "<i>Модератору доступны: mute (до суток), unmute, warn, unwarn, del</i>"),
}
HOME = card(f"✨ {NAME}", "Слежу за порядком в чате.\n<b>Выбери раздел ниже</b> 👇",
            "Работаю только в своих чатах")


def menu():
    buttons = [InlineKeyboardButton(text=title, callback_data=f"menu:{key}")
               for key, (title, _) in SECTIONS.items()]
    rows = [buttons[i:i + 2] for i in range(0, len(buttons), 2)]
    rows.append([InlineKeyboardButton(text="🏠 Главная", callback_data="menu:home")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


# ───────────────────────── Помощники ─────────────────────────
UNITS = {"m": 60, "h": 3600, "d": 86400, "w": 604800,
         "м": 60, "ч": 3600, "д": 86400, "н": 604800}


def parse_duration(word):
    """'10m' -> timedelta. None, если это не срок."""
    m = re.fullmatch(r"(\d{1,4})([mhdwмчдн])", word.lower())
    if not m:
        return None
    seconds = int(m[1]) * UNITS[m[2]]
    # Telegram считает сроки < 30 с и > 366 дней вечными
    return timedelta(seconds=min(max(seconds, 60), 365 * 86400))


async def has_right(message: Message, user_id, right=None):
    member = await message.bot.get_chat_member(message.chat.id, user_id)
    if member.status == "creator":
        return True
    return member.status == "administrator" and (right is None or getattr(member, right, False))


async def is_admin(message: Message, right=None):
    if message.sender_chat:  # анонимный админ пишет от имени самой группы
        return message.sender_chat.id == message.chat.id
    return await has_right(message, message.from_user.id, right)


def is_mod(chat, user):
    return run("SELECT 1 FROM mods WHERE chat=? AND user=?", chat, user) is not None


async def is_staff(message: Message):
    if await is_admin(message):
        return True
    return not message.sender_chat and is_mod(message.chat.id, message.from_user.id)


def add_log(message: Message, user, action, words=()):
    moder = "Анонимный админ" if message.sender_chat else message.from_user.full_name
    run("INSERT INTO log VALUES(?,?,?,?,?,?)", message.chat.id, user, action, moder,
        " ".join(words)[:200], time.time())


async def require(message: Message, right, mod_ok=False):
    if await is_admin(message, right):
        return True
    if mod_ok and not message.sender_chat and is_mod(message.chat.id, message.from_user.id):
        return True
    await message.reply(card("⛔ Нет доступа", "Эта команда только для админов с нужными правами."))
    return False


def get_target(message: Message, args):
    """Возвращает (id, имя, остальные аргументы) или None."""
    words = (args or "").split()
    first = words[0] if words else ""
    if first.startswith("@"):
        row = run("SELECT user, name FROM users WHERE chat=? AND username=?",
                  message.chat.id, first[1:].lower())
        return (row[0], row[1], words[1:]) if row else None
    if first.isdigit() and len(first) >= 5:
        row = run("SELECT name FROM users WHERE chat=? AND user=?", message.chat.id, int(first))
        return int(first), row[0] if row else first, words[1:]
    reply = message.reply_to_message
    if reply and reply.from_user and not reply.sender_chat:
        return reply.from_user.id, reply.from_user.full_name, words
    return None


async def punish_target(message: Message, command: CommandObject):
    mod_ok = command.command in ("mute", "warn", "unwarn")
    if not await require(message, "can_restrict_members", mod_ok):
        return None
    target = get_target(message, command.args)
    if not target:
        await message.reply(card("❓ Кого?", "Ответь на сообщение, укажи @username или ID.",
                                 "@username работает, если человек уже писал при мне"))
        return None
    if target[0] == message.bot.id or await has_right(message, target[0]):
        await message.reply(card("🙅 Не могу", "Админов и себя я не наказываю."))
        return None
    if (not await is_admin(message, "can_restrict_members")
            and (is_mod(message.chat.id, target[0]) or target[0] == message.from_user.id)):
        await message.reply(card("🙅 Не могу", "Модератор не может действовать на модераторов."))
        return None
    return target


async def mute(bot: Bot, chat_id, user_id, delta=None):
    until = datetime.now(timezone.utc) + delta if delta else None
    await bot.restrict_chat_member(chat_id, user_id, ChatPermissions(
        can_send_messages=False, can_send_audios=False, can_send_documents=False,
        can_send_photos=False, can_send_videos=False, can_send_video_notes=False,
        can_send_voice_notes=False, can_send_polls=False,
        can_send_other_messages=False), until_date=until)


def report_card(title, uid, name, delta=None, words=()):
    body = f"👤 {mention(uid, name)}"
    if delta is not None:
        body += f"\n⏳ <b>Срок:</b> {delta}".replace("days", "дн.").replace("day", "дн.")
    if words:
        body += f"\n📝 <b>Причина:</b> {escape(' '.join(words)[:500])}"
    return card(title, body, f"{NAME} следит за порядком")


# ───────────────────────── Команды ─────────────────────────
common, group = Router(), Router()
group.message.filter(F.chat.type.in_({"group", "supergroup"}))


@common.message(CommandStart())
@common.message(Command("help"))
async def start(message: Message):
    await message.answer(HOME, reply_markup=menu())


@common.callback_query(F.data.startswith("menu:"))
async def on_menu(call: CallbackQuery):
    key = call.data.split(":")[1]
    text = card(*SECTIONS[key]) if key in SECTIONS else HOME
    try:
        await call.message.edit_text(text, reply_markup=menu())
    except TelegramAPIError:
        pass  # тот же раздел или старое сообщение
    await call.answer()


@group.message(Command("ban", "mute"))
async def ban_mute(message: Message, command: CommandObject):
    target = await punish_target(message, command)
    if not target:
        return
    uid, name, words = target
    delta = parse_duration(words[0]) if words else None
    if delta:
        words = words[1:]
    if command.command == "mute" and not await is_admin(message, "can_restrict_members"):
        delta = min(delta or timedelta(days=1), timedelta(days=1))
    if command.command == "ban":
        until = datetime.now(timezone.utc) + delta if delta else None
        await message.bot.ban_chat_member(message.chat.id, uid, until_date=until)
        title = "🔨 Бан"
    else:
        await mute(message.bot, message.chat.id, uid, delta)
        title = "🔇 Мут"
    add_log(message, uid, title, words)
    await message.answer(report_card(title, uid, name, delta or "навсегда", words))


@group.message(Command("kick"))
async def kick(message: Message, command: CommandObject):
    if target := await punish_target(message, command):
        uid, name, words = target
        await message.bot.ban_chat_member(message.chat.id, uid)
        await message.bot.unban_chat_member(message.chat.id, uid, only_if_banned=True)
        add_log(message, uid, "👢 Кик", words)
        await message.answer(report_card("👢 Кик", uid, name, words=words))


@group.message(Command("unban", "unmute"))
async def unban_unmute(message: Message, command: CommandObject):
    if not await require(message, "can_restrict_members", command.command == "unmute"):
        return
    target = get_target(message, command.args)
    if not target:
        return await message.reply(card("❓ Кого?", "Ответь на сообщение, укажи @username или ID."))
    uid, name, _ = target
    if command.command == "unban":
        await message.bot.unban_chat_member(message.chat.id, uid, only_if_banned=True)
        title = "🕊 Разбан"
    else:
        chat = await message.bot.get_chat(message.chat.id)
        saved = run("SELECT perms FROM locks WHERE chat=?", message.chat.id)
        perms = ChatPermissions.model_validate_json(saved[0]) if saved else chat.permissions
        await message.bot.restrict_chat_member(message.chat.id, uid, perms)
        title = "🔊 Голос возвращён"
    await message.answer(report_card(title, uid, name))


@group.message(Command("warn"))
async def warn(message: Message, command: CommandObject):
    target = await punish_target(message, command)
    if not target:
        return
    uid, name, words = target
    chat = message.chat.id
    touch_name = run("SELECT username FROM users WHERE chat=? AND user=?", chat, uid)
    touch(chat, uid, touch_name[0] if touch_name else "", name)
    add_log(message, uid, "⚠️ Варн", words)
    run("UPDATE users SET warns=warns+1 WHERE chat=? AND user=?", chat, uid)
    count = run("SELECT warns FROM users WHERE chat=? AND user=?", chat, uid)[0]
    if count >= WARN_LIMIT:
        await mute(message.bot, chat, uid, timedelta(days=1))
        run("UPDATE users SET warns=0 WHERE chat=? AND user=?", chat, uid)
        return await message.answer(report_card(
            f"🚨 {WARN_LIMIT}/{WARN_LIMIT} — мут на сутки", uid, name, words=words))
    await message.answer(report_card(f"⚠️ Предупреждение {count}/{WARN_LIMIT}", uid, name, words=words))


@group.message(Command("unwarn"))
async def unwarn(message: Message, command: CommandObject):
    if target := await punish_target(message, command):
        run("UPDATE users SET warns=MAX(warns-1,0) WHERE chat=? AND user=?",
            message.chat.id, target[0])
        await message.answer(report_card("✅ Предупреждение снято", target[0], target[1]))


@group.message(Command("warns"))
async def warns(message: Message, command: CommandObject):
    uid, name, _ = get_target(message, command.args) or (
        message.from_user.id, message.from_user.full_name, [])
    row = run("SELECT warns FROM users WHERE chat=? AND user=?", message.chat.id, uid)
    await message.reply(card("📋 Предупреждения",
                             f"{mention(uid, name)}: <b>{row[0] if row else 0}/{WARN_LIMIT}</b>"))


@group.message(Command("antilink", "antiflood"))
async def toggle(message: Message, command: CommandObject):
    if not await require(message, "can_change_info"):
        return
    key, value = command.command, (command.args or "").strip().lower()
    if value in ("on", "off"):
        set_setting(message.chat.id, key, int(value == "on"))
    state = "✅ включён" if setting(message.chat.id, key) else "❌ выключен"
    await message.reply(card("🛡 Защита", f"<b>/{key}</b>: {state}", f"/{key} on или off"))


@group.message(Command("del"))
async def delete(message: Message):
    if await require(message, "can_delete_messages", True) and message.reply_to_message:
        await message.reply_to_message.delete()
        await message.delete()


@group.message(Command("purge"))
async def purge(message: Message):
    if not await require(message, "can_delete_messages"):
        return
    if not message.reply_to_message:
        return await message.reply(card("❓ Откуда?", "Ответь на первое сообщение для удаления."))
    first, last = message.reply_to_message.message_id, message.message_id
    ids = list(range(max(first, last - 99), last + 1))
    await message.bot.delete_messages(message.chat.id, ids)
    await message.answer(card("🧹 Чисто", "Сообщения удалены."))


@group.message(Command("pin", "unpin"))
async def pin(message: Message, command: CommandObject):
    if not await require(message, "can_pin_messages"):
        return
    reply = message.reply_to_message
    if command.command == "pin":
        if not reply:
            return await message.reply(card("📌 Что закрепить?", "Ответь на сообщение."))
        await reply.pin()
    else:
        await message.bot.unpin_chat_message(
            message.chat.id, message_id=reply.message_id if reply else None)
    await message.reply(card("📌 Готово", "Закрепы обновлены."))


@group.message(Command("report"))
async def report(message: Message):
    if not message.reply_to_message:
        return await message.reply(card("❓ На что жалоба?", "Ответь на сообщение нарушителя."))
    admins = await message.bot.get_chat_administrators(message.chat.id)
    hidden = "".join(f'<a href="tg://user?id={a.user.id}">⁣</a>'
                     for a in admins if not a.user.is_bot)
    await message.reply_to_message.reply(card("🚩 Жалоба", "Админы, взгляните!") + hidden)


@group.message(Command("rules"))
async def rules(message: Message):
    text = setting(message.chat.id, "rules") or "Правила пока не заданы."
    await message.reply(f"<b>📜 Правила чата</b>\n<blockquote expandable>{escape(text)}</blockquote>")


@group.message(Command("setrules", "setwelcome"))
async def set_text(message: Message, command: CommandObject):
    if not await require(message, "can_change_info"):
        return
    if not command.args:
        return await message.reply(card("✏️ Нужен текст", f"/{command.command} твой текст"))
    key = "rules" if command.command == "setrules" else "welcome"
    set_setting(message.chat.id, key, command.args[:2000])
    await message.reply(card("✅ Сохранено", "Текст обновлён."))


@group.message(F.new_chat_members)
async def welcome(message: Message):
    template = setting(message.chat.id, "welcome") or "Привет, {name}! Загляни в /rules"
    for user in message.new_chat_members:
        if not user.is_bot:
            text = escape(template).replace("{chat}", escape(message.chat.title or ""))
            text = text.replace("{name}", mention(user.id, user.full_name))
            await message.answer(card("👋 Добро пожаловать", text))


@common.message(Command("id"))
async def ids(message: Message):
    user = (message.reply_to_message or message).from_user
    await message.reply(card("🆔 Идентификаторы",
                             f"<b>Пользователь:</b> <code>{user.id}</code>\n"
                             f"<b>Чат:</b> <code>{message.chat.id}</code>"))


@group.message(Command("top"))
async def top(message: Message):
    with db:
        rows = db.execute("SELECT name, msgs FROM users WHERE chat=? AND msgs>0 "
                          "ORDER BY msgs DESC LIMIT 10", (message.chat.id,)).fetchall()
    body = "\n".join(f"<b>{i}.</b> {escape(n)} — {m}" for i, (n, m) in enumerate(rows, 1))
    await message.reply(card("🏆 Топ активных", body or "Пока пусто."))


rep_times = {}


@group.message(F.reply_to_message & F.text.lower().in_({"+", "спасибо"}))
async def reputation(message: Message):
    giver, user = message.from_user, message.reply_to_message.from_user
    if message.sender_chat or not user or user.is_bot or user.id == giver.id:
        return
    key = (message.chat.id, giver.id)
    if time.monotonic() - rep_times.get(key, -REP_COOLDOWN) < REP_COOLDOWN:
        return
    rep_times[key] = time.monotonic()
    touch(message.chat.id, user.id, user.username, user.full_name)
    run("UPDATE users SET rep=rep+1 WHERE chat=? AND user=?", message.chat.id, user.id)
    await message.reply(card("❤️ +1 к репутации", mention(user.id, user.full_name)))


@common.message(Command("dice", "dart"))
async def dice(message: Message, command: CommandObject):
    await message.answer_dice(emoji="🎲" if command.command == "dice" else "🎯")


@common.message(Command("coin"))
async def coin(message: Message):
    await message.reply(card("🪙 Монетка", f"<b>{random.choice(['Орёл', 'Решка'])}</b>"))


# ───────────────────────── Кошелёк ─────────────────────────
def wallet(chat, user, key="coins"):
    run("INSERT OR IGNORE INTO wallet(chat,user,coins) VALUES(?,?,?)", chat, user, START_COINS)
    return run(f"SELECT {key} FROM wallet WHERE chat=? AND user=?", chat, user)[0]


def set_wallet(chat, user, key, value):
    wallet(chat, user)
    run(f"UPDATE wallet SET {key}=? WHERE chat=? AND user=?", value, chat, user)


def add_coins(chat, user, amount):
    wallet(chat, user)
    run("UPDATE wallet SET coins=coins+? WHERE chat=? AND user=?", amount, chat, user)


def spend(chat, user, amount):
    """Списывает монеты, только если их хватает."""
    wallet(chat, user)
    with db:
        cur = db.execute("UPDATE wallet SET coins=coins-? WHERE chat=? AND user=? AND coins>=?",
                         (amount, chat, user, amount))
    return cur.rowcount == 1


def wait_text(seconds):
    hours, minutes = divmod(int(seconds) // 60 + 1, 60)
    return f"{hours} ч {minutes} мин" if hours else f"{minutes} мин"


async def say(message: Message, title, body, footer=""):
    await message.reply(card(title, body, footer))


async def player(message: Message):
    if message.sender_chat:
        await say(message, "🎭 Ты анонимен", "Отключи анонимность, чтобы играть.")
        return None
    return message.from_user


def other_user(message: Message, args):
    """Другой участник: ответом, @username или ID. -> (id, имя, остальные слова)"""
    words = (args or "").split()
    reply = message.reply_to_message
    if reply and reply.from_user and not (words and words[0].startswith("@")):
        if reply.sender_chat or reply.from_user.is_bot:
            return None
        target = (reply.from_user.id, reply.from_user.full_name, words)
    else:
        target = get_target(message, args)
    if not target or target[0] == message.from_user.id:
        return None
    return target


def number(word, top=MAX_BET):
    return int(word) if word.isascii() and word.isdigit() and 0 < int(word) <= top else None


# ───────────────────────── Действия ─────────────────────────
ACTIONS = {
    "удар": ("👊", "наносит удар"), "пинок": ("🦵", "даёт пинка"),
    "щелбан": ("🤏", "ставит щелбан"), "укус": ("😬", "кусает"),
    "обнять": ("🤗", "обнимает"), "погладить": ("🫳", "гладит по голове"),
    "пять": ("🙏", "даёт пять"), "пожать руку": ("🤝", "жмёт руку"),
    "угостить": ("🍪", "угощает печенькой"), "пощекотать": ("🪶", "щекочет"),
}


@group.message(F.reply_to_message & F.text.lower().in_(set(ACTIONS)))
async def action(message: Message):
    a, b = message.from_user, message.reply_to_message.from_user
    if message.sender_chat or not b:
        return
    emoji, verb = ACTIONS[message.text.lower()]
    await message.answer(f"<blockquote>{emoji} {mention(a.id, a.full_name)} {verb} → "
                         f"{mention(b.id, b.full_name)}</blockquote>")


# ───────────────────────── Карточка ─────────────────────────
JOBS = {  # код: (название, мин, макс, нужно смен)
    "courier": ("🚴 Курьер", 50, 100, 0), "barista": ("☕ Бариста", 90, 150, 5),
    "coder": ("💻 Программист", 150, 300, 15), "pilot": ("✈️ Пилот", 250, 450, 30),
    "boss": ("💼 Директор", 400, 700, 60),
}
GIFTS = [("🌹", "Роза", 100), ("🍫", "Шоколад", 150), ("🧸", "Мишка", 500),
         ("🎂", "Торт", 800), ("💍", "Кольцо", 2000), ("🏎", "Спорткар", 10000),
         ("👑", "Корона", 25000)]


@group.message(Command("card", "me"))
async def profile(message: Message, command: CommandObject):
    me = await player(message)
    if not me:
        return
    uid, name, _ = other_user(message, command.args) or (me.id, me.full_name, [])
    chat = message.chat.id
    msgs, rep, w = run("SELECT msgs, rep, warns FROM users WHERE chat=? AND user=?",
                       chat, uid) or (0, 0, 0)
    with db:
        gifts = db.execute("SELECT item, COUNT(*) FROM gifts WHERE chat=? AND user=? "
                           "GROUP BY item", (chat, uid)).fetchall()
    shelf = "  ".join(f"{item}×{n}" for item, n in gifts) or "пока пусто"
    bio = escape(wallet(chat, uid, "bio") or "Нет описания. Задай: /setbio")
    await message.reply(
        f"<b>💳 Карточка</b> {mention(uid, name)}\n"
        f"<blockquote><i>{bio}</i></blockquote>\n"
        f"<blockquote>{COIN} <b>Монеты:</b> {wallet(chat, uid)}\n"
        f"🏆 {rank_line(chat, uid)}\n"
        f"👔 <b>Работа:</b> {JOBS[wallet(chat, uid, 'job')][0]}\n"
        f"💬 <b>Сообщений:</b> {msgs}\n❤️ <b>Репутация:</b> {rep}\n"
        f"⚠️ <b>Варны:</b> {w}/{WARN_LIMIT}</blockquote>\n"
        f"<blockquote>🎁 <b>Подарки:</b> {shelf}</blockquote>")


@group.message(Command("setbio"))
async def setbio(message: Message, command: CommandObject):
    if me := await player(message):
        if not command.args:
            return await say(message, "✏️ Нужен текст", "/setbio люблю котиков")
        set_wallet(message.chat.id, me.id, "bio", command.args[:200])
        await say(message, "✅ Сохранено", "Смотри: /card")


# ───────────────────────── Экономика ─────────────────────────
@group.message(Command("balance"))
async def balance(message: Message):
    if me := await player(message):
        await say(message, "👛 Кошелёк", f"{COIN} <b>{wallet(message.chat.id, me.id)}</b>")


@group.message(Command("bonus"))
async def bonus(message: Message):
    if not (me := await player(message)):
        return
    chat = message.chat.id
    left = wallet(chat, me.id, "last_bonus") + BONUS_COOLDOWN - time.time()
    if left > 0:
        return await say(message, "⏳ Рано", f"Бонус будет через {wait_text(left)}.")
    set_wallet(chat, me.id, "last_bonus", time.time())
    add_coins(chat, me.id, DAILY_BONUS)
    await say(message, "🎉 Ежедневный бонус", f"+{DAILY_BONUS} {COIN}")


@group.message(Command("work"))
async def work(message: Message):
    if not (me := await player(message)):
        return
    chat = message.chat.id
    left = wallet(chat, me.id, "last_work") + WORK_COOLDOWN - time.time()
    if left > 0:
        return await say(message, "😮‍💨 Отдых", f"Следующая смена через {wait_text(left)}.")
    title, low, high, _ = JOBS[wallet(chat, me.id, "job")]
    pay = random.randint(low, high)
    shifts = wallet(chat, me.id, "shifts") + 1
    set_wallet(chat, me.id, "last_work", time.time())
    set_wallet(chat, me.id, "shifts", shifts)
    add_coins(chat, me.id, pay)
    await say(message, title, f"Смена окончена: <b>+{pay}</b> {COIN}", f"Всего смен: {shifts}")


@group.message(Command("jobs", "job"))
async def jobs(message: Message, command: CommandObject):
    if not (me := await player(message)):
        return
    chat, codes = message.chat.id, list(JOBS)
    shifts = wallet(chat, me.id, "shifts")
    choice = number((command.args or "").strip(), len(codes))
    if command.command == "job" and choice:
        title, _, _, need = JOBS[codes[choice - 1]]
        if shifts < need:
            return await say(message, "🔒 Рано", f"Нужно смен: {need}, у тебя {shifts}.")
        set_wallet(chat, me.id, "job", codes[choice - 1])
        return await say(message, "🤝 Принят на работу", f"<b>{title}</b>")
    body = "\n".join(f"<b>{i}.</b> {t} — {lo}–{hi} {COIN} {'✅' if shifts >= n else f'🔒 {n} смен'}"
                     for i, (t, lo, hi, n) in enumerate(JOBS.values(), 1))
    await say(message, "📋 Вакансии", body, "Устроиться: /job номер")


@group.message(Command("pay"))
async def pay(message: Message, command: CommandObject):
    if not (me := await player(message)):
        return
    target = other_user(message, command.args)
    amount = number(target[2][0], 10**9) if target and target[2] else None
    if not amount:
        return await say(message, "💸 Перевод", "Ответь человеку: <code>/pay 100</code>")
    if not spend(message.chat.id, me.id, amount):
        return await say(message, "😿 Не хватает", "Проверь /balance")
    add_coins(message.chat.id, target[0], amount)
    await say(message, "💸 Переведено", f"{mention(target[0], target[1])} получает {amount} {COIN}")


@group.message(Command("rich"))
async def rich(message: Message):
    with db:
        rows = db.execute("SELECT u.name, w.coins FROM wallet w JOIN users u USING(chat, user) "
                          "WHERE w.chat=? ORDER BY w.coins DESC LIMIT 10",
                          (message.chat.id,)).fetchall()
    body = "\n".join(f"<b>{i}.</b> {escape(n)} — {c} {COIN}" for i, (n, c) in enumerate(rows, 1))
    await say(message, "💎 Богачи чата", body or "Пока пусто.")


# ───────────────────────── Подарки ─────────────────────────
@group.message(Command("shop"))
async def shop(message: Message):
    body = "\n".join(f"<b>{i}.</b> {e} {n} — {p} {COIN}" for i, (e, n, p) in enumerate(GIFTS, 1))
    await say(message, "🛍 Витрина подарков", body, "Ответь человеку: /gift номер")


@group.message(Command("gift"))
async def gift(message: Message, command: CommandObject):
    if not (me := await player(message)):
        return
    target = other_user(message, command.args)
    choice = number(target[2][0], len(GIFTS)) if target and target[2] else None
    if not choice:
        return await say(message, "🎁 Подарок", "Ответь человеку: <code>/gift 1</code> (см. /shop)")
    emoji, title, price = GIFTS[choice - 1]
    if not spend(message.chat.id, me.id, price):
        return await say(message, "😿 Не хватает", f"Нужно {price} {COIN}")
    run("INSERT INTO gifts VALUES(?,?,?,?)", message.chat.id, target[0], emoji, me.full_name)
    await say(message, f"{emoji} Подарок!",
              f"{mention(me.id, me.full_name)} дарит {mention(target[0], target[1])}: <b>{title}</b>")


# ───────────────────────── Казино ─────────────────────────
RED = {1, 3, 5, 7, 9, 12, 14, 16, 18, 19, 21, 23, 25, 27, 30, 32, 34, 36}


@group.message(Command("slots", "roulette", "flip", "cube"))
async def casino(message: Message, command: CommandObject):
    if not (me := await player(message)):
        return
    game, words = command.command, (command.args or "").lower().split()
    bet = number(words[0]) if words else None
    pick = words[1] if len(words) > 1 else ""
    if (not bet or (game == "roulette" and pick not in ("red", "black", "green"))
            or (game == "cube" and not number(pick, 6))):
        hint = {"slots": "/slots 50", "roulette": "/roulette 50 red",
                "flip": "/flip 50", "cube": "/cube 50 3"}[game]
        return await say(message, "🎰 Как играть", f"<code>{hint}</code>", f"Ставка 1–{MAX_BET}")
    if not spend(message.chat.id, me.id, bet):
        return await say(message, "😿 Не хватает", "Заработай: /work или /bonus")
    if game == "slots":
        reels = [random.choice("🍒🍋🍇🔔⭐💎") for _ in range(3)]
        mult = {1: 10, 2: 1.5, 3: 0}[len(set(reels))]
        result = " | ".join(reels)
    elif game == "roulette":
        n = random.randint(0, 36)
        color = "green" if n == 0 else "red" if n in RED else "black"
        mult = (36 if color == "green" else 2) if pick == color else 0
        result = f"Выпало {n} {dict(red='🔴', black='⚫', green='🟢')[color]}"
    elif game == "flip":
        mult = random.choice((1.9, 0))
        result = "Орёл — победа!" if mult else "Решка — мимо"
    else:
        n = random.randint(1, 6)
        mult = 5 if n == int(pick) else 0
        result = f"Выпало {n}"
    win = int(bet * mult)
    add_coins(message.chat.id, me.id, win)
    outcome = f"🎉 Выигрыш {win}" if win else f"💥 Проигрыш {bet}"
    await say(message, "🎰 Казино", f"<b>{result}</b>\n{outcome} {COIN}",
              f"Баланс: {wallet(message.chat.id, me.id)}")


duels, quizzes, guesses, cooldowns = {}, {}, {}, {}


def buttons(*rows):
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=t, callback_data=d) for t, d in row] for row in rows])


@group.message(Command("duel"))
async def duel(message: Message, command: CommandObject):
    if not (me := await player(message)):
        return
    target = other_user(message, command.args)
    bet = number(target[2][0]) if target and target[2] else None
    if not bet:
        return await say(message, "⚔️ Дуэль", "Ответь сопернику: <code>/duel 100</code>")
    key = f"{message.chat.id}_{message.message_id}"
    duels[key] = (me.id, me.full_name, target[0], target[1], bet)
    await message.answer(
        card("⚔️ Вызов на дуэль", f"{mention(me.id, me.full_name)} → "
             f"{mention(target[0], target[1])}\nСтавка: <b>{bet}</b> {COIN}"),
        reply_markup=buttons([("✅ Принять", f"duel:yes:{key}"), ("❌ Отказ", f"duel:no:{key}")]))


@group.callback_query(F.data.startswith("duel:"))
async def duel_answer(call: CallbackQuery):
    _, answer, key = call.data.split(":")
    if key not in duels:
        return await call.answer("Дуэль уже неактуальна")
    a, a_name, b, b_name, bet = duels[key]
    if call.from_user.id != b and not (answer == "no" and call.from_user.id == a):
        return await call.answer("Это не твоя дуэль", show_alert=True)
    del duels[key]
    chat = call.message.chat.id
    if answer == "no":
        text = card("⚔️ Дуэль отменена", "Сегодня без крови.")
    elif not spend(chat, a, bet):
        text = card("⚔️ Дуэль отменена", "У вызвавшего не хватает монет.")
    elif not spend(chat, b, bet):
        add_coins(chat, a, bet)
        text = card("⚔️ Дуэль отменена", "У соперника не хватает монет.")
    else:
        winner, name = random.choice([(a, a_name), (b, b_name)])
        add_coins(chat, winner, bet * 2)
        text = card("🏆 Победа в дуэли", f"{mention(winner, name)} забирает {bet * 2} {COIN}")
    await call.message.edit_text(text)
    await call.answer()


# ───────────────────────── Мини-игры ─────────────────────────
@group.message(Command("rps"))
async def rps(message: Message, command: CommandObject):
    beats = {"камень": "ножницы", "ножницы": "бумага", "бумага": "камень"}
    pick = (command.args or "").strip().lower()
    if pick not in beats:
        return await say(message, "✂️ Игра", "<code>/rps камень</code>")
    mine = random.choice(list(beats))
    result = "Ничья" if mine == pick else "Ты победил!" if beats[pick] == mine else "Я победила!"
    await say(message, "✂️ Камень-ножницы-бумага", f"Мой выбор: <b>{mine}</b>\n{result}")


@group.message(Command("ball"))
async def ball(message: Message):
    answer = random.choice(["Да", "Нет", "Скорее да", "Скорее нет", "Определённо!",
                            "Спроси позже", "Даже не думай", "Всё возможно"])
    await say(message, "🔮 Шар судьбы", f"<b>{answer}</b>")


def cooldown(key, seconds):
    now = time.monotonic()
    if now < cooldowns.get(key, 0):
        return True
    cooldowns[key] = now + seconds
    return False


@group.message(Command("guess"))
async def guess(message: Message):
    if message.chat.id in guesses:
        return await say(message, "🔢 Игра идёт", "Пишите числа от 1 до 100!")
    if cooldown(("guess", message.chat.id), 300):
        return await say(message, "⏳ Пауза", "Новая игра раз в 5 минут.")
    guesses[message.chat.id] = random.randint(1, 100)
    await say(message, "🔢 Угадай число", "Я загадала от 1 до 100. Приз: 30 " + COIN)


@group.message(F.text.regexp(r"^[0-9]{1,3}$"), lambda m: m.chat.id in guesses)
async def guess_number(message: Message):
    if message.sender_chat:
        return
    n, secret = int(message.text), guesses[message.chat.id]
    if n != secret:
        return await message.reply("⬆️ Больше" if n < secret else "⬇️ Меньше")
    del guesses[message.chat.id]
    add_coins(message.chat.id, message.from_user.id, 30)
    await say(message, "🎯 Угадано!", f"Это {secret}. +30 {COIN}")


QUIZ = [("Самая большая планета?", ["Юпитер", "Сатурн", "Земля"]),
        ("Сколько дней в високосном году?", ["366", "365", "364"]),
        ("Столица Японии?", ["Токио", "Киото", "Осака"]),
        ("Химический символ золота?", ["Au", "Ag", "Zn"]),
        ("Сколько ног у паука?", ["8", "6", "10"]),
        ("Самый большой океан?", ["Тихий", "Атлантический", "Индийский"]),
        ("Сколько байт в килобайте (двоичном)?", ["1024", "1000", "512"]),
        ("Кто написал «Войну и мир»?", ["Толстой", "Достоевский", "Чехов"])]


@group.message(Command("quiz"))
async def quiz(message: Message):
    if cooldown(("quiz", message.chat.id), 60):
        return await say(message, "⏳ Пауза", "Новый вопрос раз в минуту.")
    question, answers = random.choice(QUIZ)
    options = random.sample(answers, len(answers))
    key = f"{message.chat.id}_{message.message_id}"
    quizzes[key] = (options.index(answers[0]), set())
    await message.answer(card("🧠 Викторина", question, f"Приз: 20 {COIN}, одна попытка"),
                         reply_markup=buttons(*[[(o, f"quiz:{i}:{key}")]
                                                for i, o in enumerate(options)]))


@group.callback_query(F.data.startswith("quiz:"))
async def quiz_answer(call: CallbackQuery):
    _, choice, key = call.data.split(":")
    if key not in quizzes:
        return await call.answer("Вопрос уже закрыт")
    right, tried = quizzes[key]
    if call.from_user.id in tried:
        return await call.answer("У тебя была одна попытка")
    tried.add(call.from_user.id)
    if int(choice) != right:
        return await call.answer("❌ Неверно", show_alert=True)
    del quizzes[key]
    user = call.from_user
    add_coins(call.message.chat.id, user.id, 20)
    await call.message.edit_text(card("✅ Верно!", f"{mention(user.id, user.full_name)} +20 {COIN}"))
    await call.answer()


# ───────────────────────── Инструменты админов ─────────────────────────
@group.message(Command("addmod", "delmod"))
async def mods(message: Message, command: CommandObject):
    if not await require(message, "can_promote_members"):
        return
    target = get_target(message, command.args)
    reply = message.reply_to_message
    if not target or (reply and reply.from_user.id == target[0] and reply.from_user.is_bot):
        return await say(message, "❓ Кого?", "Ответь на сообщение участника.")
    uid, name, _ = target
    if command.command == "addmod":
        run("INSERT OR REPLACE INTO mods VALUES(?,?,?)", message.chat.id, uid, name)
        title = "👮 Новый модератор"
    else:
        run("DELETE FROM mods WHERE chat=? AND user=?", message.chat.id, uid)
        title = "👋 Модератор снят"
    await say(message, title, mention(uid, name))


@group.message(Command("staff"))
async def staff(message: Message):
    admins = await message.bot.get_chat_administrators(message.chat.id)
    with db:
        rows = db.execute("SELECT name FROM mods WHERE chat=?", (message.chat.id,)).fetchall()
    top_list = "\n".join(f"👑 {escape(a.user.full_name)}" for a in admins
                         if not a.user.is_bot and getattr(a, "is_anonymous", False) is not True)
    mod_list = "\n".join(f"👮 {escape(n)}" for (n,) in rows) or "нет"
    await say(message, "🏛 Команда чата",
              f"<b>Админы:</b>\n{top_list}\n\n<b>Модераторы бота:</b>\n{mod_list}")


@group.message(Command("history"))
async def history(message: Message, command: CommandObject):
    if not await is_staff(message):
        return await say(message, "⛔ Нет доступа", "Только для админов и модераторов.")
    target = get_target(message, command.args)
    if not target:
        return await say(message, "❓ Кого?", "Ответь на сообщение участника.")
    with db:
        rows = db.execute("SELECT action, moder, reason, ts FROM log WHERE chat=? AND user=? "
                          "ORDER BY ts DESC LIMIT 10", (message.chat.id, target[0])).fetchall()
    body = "\n".join(f"{a} · {datetime.fromtimestamp(t):%d.%m %H:%M} · {escape(m)}"
                     + (f"\n<i>{escape(r)}</i>" if r else "") for a, m, r, t in rows)
    await say(message, f"🗂 История: {escape(target[1])}", body or "Чисто ✨")


@group.message(Command("lock", "unlock"))
async def lock(message: Message, command: CommandObject):
    if not await require(message, "can_restrict_members"):
        return
    chat = message.chat.id
    saved = run("SELECT perms FROM locks WHERE chat=?", chat)
    if command.command == "lock":
        if not saved:
            info = await message.bot.get_chat(chat)
            await message.bot.set_chat_permissions(
                chat, ChatPermissions(can_send_messages=False),
                use_independent_chat_permissions=True)
            run("INSERT INTO locks VALUES(?,?)", chat, info.permissions.model_dump_json())
        return await say(message, "🔒 Чат закрыт", "Писать могут только админы.")
    if not saved:
        return await say(message, "🔓 Уже открыт", "Я его не закрывала.")
    await message.bot.set_chat_permissions(
        chat, ChatPermissions.model_validate_json(saved[0]),
        use_independent_chat_permissions=True)
    run("DELETE FROM locks WHERE chat=?", chat)
    await say(message, "🔓 Чат открыт", "Можно общаться!")


@group.message(Command("addword", "delword", "words"))
async def stopwords(message: Message, command: CommandObject):
    if not await require(message, "can_delete_messages"):
        return
    chat, word = message.chat.id, (command.args or "").strip().lower()[:50]
    if command.command == "addword" and word:
        run("INSERT OR IGNORE INTO words VALUES(?,?)", chat, word)
    elif command.command == "delword" and word:
        run("DELETE FROM words WHERE chat=? AND word=?", chat, word)
    body = ", ".join(escape(w) for w in stop_list(chat)) or "список пуст"
    await message.reply(f"<b>🚫 Стоп-слова</b>\n<blockquote><tg-spoiler>{body}</tg-spoiler></blockquote>")


def stop_list(chat):
    with db:
        return [w for (w,) in db.execute("SELECT word FROM words WHERE chat=?", (chat,))]


def has_stop_word(chat, text):
    return any(re.search(rf"(?<!\w){re.escape(w)}(?!\w)", text.lower()) for w in stop_list(chat))


@group.message(Command("announce"))
async def announce(message: Message, command: CommandObject):
    if not await require(message, "can_pin_messages"):
        return
    if not command.args:
        return await say(message, "📢 Нужен текст", "/announce текст объявления")
    sent = await message.answer(card("📢 Объявление", escape(command.args[:2000])))
    await sent.pin()


@group.message(Command("grant"))
async def grant(message: Message, command: CommandObject):
    if not await require(message, "can_promote_members"):
        return
    reply = message.reply_to_message
    amount = number((command.args or "").strip(), 10**6)
    if not amount or not reply or reply.sender_chat or reply.from_user.is_bot:
        return await say(message, "🏦 Выдача", "Ответь участнику: <code>/grant 500</code>")
    add_coins(message.chat.id, reply.from_user.id, amount)
    await say(message, "🏦 Выдано",
              f"{mention(reply.from_user.id, reply.from_user.full_name)} +{amount} {COIN}")


@group.message(Command("stats"))
async def stats(message: Message):
    chat = message.chat.id
    users, msgs = run("SELECT COUNT(*), COALESCE(SUM(msgs),0) FROM users WHERE chat=?", chat)
    punishments = run("SELECT COUNT(*) FROM log WHERE chat=?", chat)[0]
    coins = run("SELECT COALESCE(SUM(coins),0) FROM wallet WHERE chat=?", chat)[0]
    await say(message, "📊 Статистика чата",
              f"👥 <b>Участников писало:</b> {users}\n💬 <b>Сообщений:</b> {msgs}\n"
              f"🔨 <b>Наказаний:</b> {punishments}\n{COIN} <b>Монет в обороте:</b> {coins}")


# ───────────────────────── Рейтинг ─────────────────────────
TIERS = ["Воин", "Элита", "Мастер", "Грандмастер", "Эпик", "Легенда",
         "Мифический", "Мифическая честь", "Мифическая слава", "Бессмертный"]
TIER_EMOJI = ["🥉", "🥈", "🥇", "🎖", "💜", "🧡", "🔮", "🏵", "🌟", "👑"]
DIVISIONS = [(3, 3), (3, 4), (4, 4), (5, 5), (5, 5), (5, 5)]  # (дивизионов, звёзд в каждом)
ROMAN = ["I", "II", "III", "IV", "V"]
ROLES = ["Танк", "Боец", "Убийца", "Маг", "Стрелок", "Поддержка"]


def rank_of(stars):
    """Всего звёзд -> (номер ранга, подпись)."""
    for tier, (count, size) in enumerate(DIVISIONS):
        if stars < count * size:
            division, got = divmod(stars, size)
            return tier, f"{TIERS[tier]} {ROMAN[count - 1 - division]} · {got}/{size} ⭐"
        stars -= count * size
    tier = 6 + (stars >= 25) + (stars >= 50) + (stars >= 100)
    return tier, f"{TIERS[tier]} · {stars} ⭐"


def badge(tier):
    row = run("SELECT char, id FROM rankemoji WHERE tier=?", tier)
    if not row:
        return TIER_EMOJI[tier]
    return f'<tg-emoji emoji-id="{row[1]}">{row[0]}</tg-emoji>'


def ranked_row(chat, user):
    run("INSERT OR IGNORE INTO ranked(chat,user) VALUES(?,?)", chat, user)
    return run("SELECT stars, wins, games, last FROM ranked WHERE chat=? AND user=?", chat, user)


def rank_line(chat, user):
    tier, label = rank_of(ranked_row(chat, user)[0])
    return f"{badge(tier)} <b>{label}</b>"


@group.message(Command("ranked"))
async def ranked(message: Message):
    if not (me := await player(message)):
        return
    chat = message.chat.id
    stars, wins, games, last = ranked_row(chat, me.id)
    left = last + 120 - time.time()
    if left > 0:
        return await say(message, "⏳ Поиск матча", f"Подожди {int(left) + 1} сек.")
    win = random.random() < 0.55
    kills, deaths = random.randint(3 if win else 0, 15), random.randint(0, 5 if win else 10)
    assists = random.randint(1, 18)
    mvp = win and kills + assists >= 18
    old_tier = rank_of(stars)[0]
    # на ранге Воин звёзды не теряются
    new = stars + 1 if win else stars - (old_tier > 0)
    run("UPDATE ranked SET stars=?, wins=?, games=?, last=? WHERE chat=? AND user=?",
        new, wins + win, games + 1, time.time(), chat, me.id)
    reward = (30 + 20 * mvp) if win else 0
    add_coins(chat, me.id, reward)
    tier = rank_of(new)[0]
    news = "\n🎊 <b>Новый ранг!</b>" if tier > old_tier else \
        "\n📉 Ранг понижен" if tier < old_tier else ""
    await message.reply(
        f"<b>{'🏆 ПОБЕДА' if win else '💀 ПОРАЖЕНИЕ'}</b>{' · MVP' if mvp else ''}\n"
        f"<blockquote>🎮 <b>Роль:</b> {random.choice(ROLES)}\n"
        f"⚔️ <b>K/D/A:</b> {kills}/{deaths}/{assists}\n"
        f"{COIN} <b>Награда:</b> {reward}</blockquote>\n"
        f"<blockquote>{rank_line(chat, me.id)}{news}</blockquote>")


@group.message(Command("rank"))
async def my_rank(message: Message, command: CommandObject):
    if not (me := await player(message)):
        return
    uid, name, _ = other_user(message, command.args) or (me.id, me.full_name, [])
    _, wins, games, _ = ranked_row(message.chat.id, uid)
    rate = round(wins * 100 / games) if games else 0
    await message.reply(
        f"<b>🏆 Ранг</b> {mention(uid, name)}\n<blockquote>{rank_line(message.chat.id, uid)}\n"
        f"🎮 <b>Матчей:</b> {games}\n📈 <b>Побед:</b> {rate}%</blockquote>")


@group.message(Command("ranks"))
async def all_ranks(message: Message):
    body = "\n".join(f"{badge(i)} <b>{name}</b>" for i, name in enumerate(TIERS))
    await message.reply(f"<b>🗺 Ранги</b>\n<blockquote>{body}</blockquote>")


@group.message(Command("rtop"))
async def rank_top(message: Message):
    with db:
        rows = db.execute("SELECT u.name, r.stars FROM ranked r JOIN users u USING(chat, user) "
                          "WHERE r.chat=? AND r.games>0 ORDER BY r.stars DESC LIMIT 10",
                          (message.chat.id,)).fetchall()
    body = "\n".join(f"<b>{i}.</b> {badge(rank_of(st)[0])} {escape(n)} — {rank_of(st)[1]}"
                     for i, (n, st) in enumerate(rows, 1))
    await message.reply(f"<b>👑 Лидеры</b>\n<blockquote>{body or 'Матчей ещё не было.'}</blockquote>")


@group.message(Command("setrank"))
async def set_rank(message: Message, command: CommandObject):
    if not await require(message, "can_promote_members"):
        return
    source = message.reply_to_message or message
    text = source.text or source.caption or ""
    found = [e for e in (source.entities or source.caption_entities or [])
             if e.type == "custom_emoji"]
    words = (command.args or "").split()
    first = number(words[0], len(TIERS)) if words else None
    if not found:
        body = "\n".join(f"<b>{i}.</b> {name}" for i, name in enumerate(TIERS, 1))
        return await say(message, "🎨 Значки рангов", body,
                         "/setrank 1 эмодзи — один ранг, /setrank и 10 эмодзи — все по порядку")
    start = (first or 1) - 1
    for tier, e in enumerate(found[:len(TIERS) - start], start):
        run("INSERT OR REPLACE INTO rankemoji VALUES(?,?,?)",
            tier, e.extract_from(text), e.custom_emoji_id)
    await all_ranks(message)


# ───────────────────────── Premium-эмодзи ─────────────────────────
def decorate(text):
    """Заменяет обычные эмодзи в HTML-тексте на сохранённые premium."""
    with db:
        table = dict(db.execute("SELECT char, id FROM emoji"))
    if not table:
        return text
    keys = "|".join(re.escape(k) for k in sorted(table, key=len, reverse=True))
    pattern = re.compile(rf"(?<!\u200d)({keys})\ufe0f?(?!\u200d)")
    parts = re.split(r"(<code>.*?</code>|<tg-emoji[^>]*>.*?</tg-emoji>|<[^>]+>)", text, flags=re.S)
    for i in range(0, len(parts), 2):  # чётные части — текст вне тегов
        parts[i] = pattern.sub(
            lambda m: f'<tg-emoji emoji-id="{table[m[1]]}">{m[0]}</tg-emoji>', parts[i])
    return "".join(parts)


async def premium(make_request, bot, method):
    text = getattr(method, "text", None)
    if type(method).__name__ in ("SendMessage", "EditMessageText") and text:
        new = decorate(text)
        if new != text:
            try:
                return await make_request(bot, method.model_copy(update={"text": new}))
            except TelegramBadRequest:
                logging.warning("Premium-эмодзи не приняты, отправляю обычные")
    return await make_request(bot, method)


@group.message(Command("setemoji", "delemoji"))
async def set_emoji(message: Message, command: CommandObject):
    if not await require(message, "can_promote_members"):
        return
    if command.command == "delemoji":
        run("DELETE FROM emoji")
        return await say(message, "🧽 Сброшено", "Снова обычные эмодзи.")
    source = message.reply_to_message or message
    text = source.text or source.caption or ""
    found = [e for e in (source.entities or source.caption_entities or [])
             if e.type == "custom_emoji"]
    for e in found:
        char = e.extract_from(text).replace("\ufe0f", "")
        run("INSERT OR REPLACE INTO emoji VALUES(?,?)", char, e.custom_emoji_id)
    if not found:
        return await say(message, "❓ Не вижу premium-эмодзи",
                         "Напиши /setemoji и добавь их в то же сообщение.")
    await say(message, "✅ Сохранено", f"Эмодзи: <b>{len(found)}</b>. Проверь: /help")


# ───────────────────── Доступ только в свои чаты ─────────────────────
async def gate(handler, message: Message, data):
    if message.chat.id in ALLOWED_CHATS:
        return await handler(message, data)
    if message.chat.type == "private" and (message.text or "").startswith("/start"):
        await message.answer(card("🔒 Закрытый бот", f"{NAME} работает только в своих чатах."))
    logging.info("Пропущен чужой чат %s", message.chat.id)


async def gate_button(handler, call: CallbackQuery, data):
    if call.message and call.message.chat.id in ALLOWED_CHATS:
        return await handler(call, data)
    await call.answer("Здесь я не работаю")


# ───────────────────── Фильтры сообщений ─────────────────────
flood = defaultdict(deque)
albums = deque(maxlen=200)


def has_link(message: Message):
    entities = (message.entities or []) + (message.caption_entities or [])
    return any(e.type in ("url", "text_link") for e in entities)


def is_flood(key, now):
    times = flood[key]
    times.append(now)
    while now - times[0] > FLOOD_SECONDS:
        times.popleft()
    return len(times) >= FLOOD_COUNT


async def guard(handler, message: Message, data):
    user, chat = message.from_user, message.chat
    if chat.type not in ("group", "supergroup") or not user or message.sender_chat:
        return await handler(message, data)
    edited = message.edit_date is not None
    touch(chat.id, user.id, user.username, user.full_name, 0 if edited else 1)
    try:
        if (has_stop_word(chat.id, message.text or message.caption or "")
                and not await is_staff(message)):
            await message.delete()
            await message.answer(card("🚫 Запрещённое слово", mention(user.id, user.full_name)))
            return
        if setting(chat.id, "antilink") and has_link(message) and not await is_staff(message):
            await message.delete()
            await message.answer(card("🔗 Ссылки запрещены", mention(user.id, user.full_name)))
            return
        new_album = message.media_group_id not in albums
        if message.media_group_id:
            albums.append(message.media_group_id)
        if (not edited and (not message.media_group_id or new_album)
                and setting(chat.id, "antiflood")
                and is_flood((chat.id, user.id), time.monotonic())
                and not await is_staff(message)):
            flood.pop((chat.id, user.id), None)
            await mute(message.bot, chat.id, user.id, timedelta(minutes=5))
            await message.answer(report_card("🌊 Флуд — мут на 5 минут", user.id, user.full_name))
            return
    except TelegramAPIError:
        logging.exception("Не хватает прав для защиты чата")
    return await handler(message, data)


async def on_error(event):
    logging.error("Ошибка", exc_info=event.exception)
    message = event.update.message
    if message and isinstance(event.exception, TelegramAPIError):
        try:
            await message.reply(card("⚙️ Не получилось",
                                     "Проверь, что я админ и у меня есть нужные права."))
        except TelegramAPIError:
            pass


async def main():
    logging.basicConfig(level=logging.INFO)
    token = (TOKEN or os.getenv("BOT_TOKEN", "")).strip()
    token_file = os.path.join(os.path.dirname(os.path.abspath(__file__)), "token.txt")
    if not token and os.path.exists(token_file):
        with open(token_file, encoding="utf-8-sig") as f:
            token = f.read().strip()
    if not token:
        raise SystemExit("Создай рядом с bot.py файл token.txt и вставь туда токен")
    bot = Bot(token, default=DefaultBotProperties(parse_mode="HTML"))
    bot.session.middleware(premium)
    dp = Dispatcher()
    dp.message.outer_middleware(gate)
    dp.edited_message.outer_middleware(gate)
    dp.callback_query.outer_middleware(gate_button)
    dp.message.outer_middleware(guard)
    dp.edited_message.outer_middleware(guard)
    dp.include_routers(common, group)
    dp.errors.register(on_error)
    await bot.set_my_commands([BotCommand(command=c, description=d) for c, d in (
        ("help", "Меню"), ("rules", "Правила"), ("card", "Моя карточка"),
        ("work", "Поработать"), ("ranked", "Рейтинговый матч"), ("bonus", "Бонус дня"), ("shop", "Подарки"),
        ("top", "Топ активных"), ("report", "Позвать админов"))])
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
