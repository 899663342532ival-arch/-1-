"""𝗦𝘁𝗲𝗽𝗵𝗮𝗻𝗶𝗲 — бот-модератор для Telegram (aiogram 3)."""
import asyncio
import base64
import json
import logging
import os
import random
import re
import sqlite3
import time
from collections import defaultdict, deque
from datetime import datetime, timedelta, timezone
from html import escape

import aiohttp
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
CREATE TABLE IF NOT EXISTS emoji(char TEXT PRIMARY KEY, id TEXT, src TEXT);
CREATE TABLE IF NOT EXISTS ranked(chat INT, user INT, stars INT DEFAULT 0, wins INT DEFAULT 0,
    games INT DEFAULT 0, last REAL DEFAULT 0, PRIMARY KEY(chat, user));
CREATE TABLE IF NOT EXISTS rankemoji(tier INT PRIMARY KEY, char TEXT, id TEXT);
CREATE TABLE IF NOT EXISTS mlstats(chat INT, user INT, mmr INT DEFAULT 1000, mvp INT DEFAULT 0,
    gold INT DEFAULT 0, silver INT DEFAULT 0, bronze INT DEFAULT 0, streak INT DEFAULT 0,
    best INT DEFAULT 0, champs INT DEFAULT 0, active REAL DEFAULT 0, PRIMARY KEY(chat, user));
CREATE TABLE IF NOT EXISTS heroes(id INTEGER PRIMARY KEY, name TEXT UNIQUE, role INT,
    lanes TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS laneemoji(lane INT PRIMARY KEY, char TEXT, id TEXT);
CREATE TABLE IF NOT EXISTS packs(name TEXT PRIMARY KEY, title TEXT, total INT, used INT, ts REAL);
CREATE TABLE IF NOT EXISTS packview(chat INT, idx INT, char TEXT, id TEXT, pack TEXT,
    PRIMARY KEY(chat, idx));
CREATE TABLE IF NOT EXISTS heromm(chat INT, user INT, hero TEXT, power INT DEFAULT 0,
    games INT DEFAULT 0, wins INT DEFAULT 0, PRIMARY KEY(chat, user, hero));
CREATE TABLE IF NOT EXISTS heroicon(name TEXT PRIMARY KEY, char TEXT, id TEXT);
CREATE TABLE IF NOT EXISTS matches(chat INT, user INT, ts REAL, mode TEXT, hero TEXT, win INT,
    kda TEXT, medal TEXT, delta INT);
CREATE TABLE IF NOT EXISTS mlcfg(chat INT, key TEXT, value INT, PRIMARY KEY(chat, key));
CREATE TABLE IF NOT EXISTS champ(chat INT PRIMARY KEY, fee INT);
CREATE TABLE IF NOT EXISTS champ_players(chat INT, user INT, name TEXT, PRIMARY KEY(chat, user));
CREATE TABLE IF NOT EXISTS locks(chat INT PRIMARY KEY, perms TEXT);
""")


# старые базы: добавляем новые колонки
for _sql in ("ALTER TABLE heroes ADD COLUMN lanes TEXT DEFAULT ''",
             "ALTER TABLE emoji ADD COLUMN src TEXT"):
    try:
        with db:
            db.execute(_sql)
    except sqlite3.OperationalError:
        pass  # колонка уже есть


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
    "rank": ("🏆 Арена",
             "<b>/ranked</b> — рейтинг: линия → герой\n"
             "<b>/classic</b> — без потери MMR\n"
             "<b>/brawl</b> — быстрый случайный бой\n"
             "<b>/rank</b> — профиль бойца\n"
             "<b>/mltop</b> — топы\n"
             "<b>/matches</b> — история матчей\n"
             "<b>/heroes</b> — герои по линиям, <b>/heroes</b> Имя — карточка\n"
             "<b>/ranks</b>, <b>/season</b>\n\n"
             "<i>На каждой линии только подходящие герои. "
             "Основная линия героя даёт бонус к победе</i>"),
    "words": ("⌨️ Без слэша",
              "<b>Арена:</b> ап рейт, классика, бравл, мой ранг, топ арены, матчи\n"
              "<b>Монеты:</b> бонус, работать, баланс, профиль, магазин, богачи\n"
              "<b>Игры:</b> слоты 50, монетка 50, рулетка 50 красное, кубик, викторина\n"
              "<b>Ответом:</b> дуэль 100, перевод 100, подарить 1\n"
              "<b>Модерам (ответом):</b> мут 10m, бан, кик, варн, размут\n\n"
              "<i>Причину наказания пиши со второй строки</i>"),
    "champ": ("🏟 Чемпионат",
              "<b>/champ</b> взнос — открыть турнир (админ)\n"
              "Участие, старт и отмена — кнопками.\n"
              "От 2 до 16 игроков, серии до 2 побед.\n"
              "Чемпиону 70% фонда и 🏆, финалисту 30%."),
    "setup": ("⚙️ Настройка арены",
              "<b>/mlset</b> — паузы, шансы, MMR, награды\n"
              "<b>/addhero</b> Роль Имя | линии — новый герой\n"
              "<b>/herolane</b> Имя | линии — поменять линии\n"
              "<b>/delhero</b> Имя — убрать героя\n"
              "<b>/newseason</b> — новый сезон"),
    "emoji": ("🎨 Premium-эмодзи",
              "<b>/loadpack</b> ссылка — пак по ссылке; ИИ сам раскладывает лица героев, ранги, линии и эмодзи\n"
              "(<code>noai</code> — без ИИ, <code>replace</code> — перезаписать лица, ранги и линии)\n"
              "<b>/pack</b> ссылка — показать пак с номерами\n"
              "<b>/setemoji</b> 🏆 12 — заменить эмодзи номером из пака\n"
              "<b>/setrank</b>, <b>/setlane</b> — значки рангов и линий\n"
              "<b>/heroicon</b> Имя — лицо героя\n"
              "<b>/herofaces</b> — лица героям подряд\n"
              "<b>/faces</b> — у кого уже есть лицо\n"
              "<b>/packs</b>, <b>/emojis</b> — паки и что осталось"),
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
              "<i>Модератору доступны: mute (до суток), unmute, warn, unwarn, del, "
              "а также выбор лиц героев: /pack, /heroicon, /herofaces, /faces</i>"),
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
    footer = ""
    if mod_ok:  # для команд, доступных модераторам, показываем, почему отказ
        uid = message.from_user.id if message.from_user else 0
        footer = (f"ID {uid} · модератор бота: {'да' if is_mod(message.chat.id, uid) else 'нет'}"
                  f" · от имени канала/чата: {'да' if message.sender_chat else 'нет'}")
    await message.reply(card("⛔ Нет доступа", "Эта команда только для админов с нужными правами.",
                             footer))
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
    """Строки кнопок: (текст, данные) или (текст, данные, id premium-значка)."""
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=b[0], callback_data=b[1],
                              **({"icon_custom_emoji_id": b[2]} if len(b) > 2 else {}))
         for b in row] for row in rows])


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


# ───────────────────────── Арена ─────────────────────────
TIERS = ["Воин", "Элита", "Мастер", "Грандмастер", "Эпик", "Легенда",
         "Мифический", "Мифическая честь", "Мифическая слава", "Бессмертный"]
TIER_EMOJI = ["🥉", "🥈", "🥇", "🎖", "💜", "🧡", "🔮", "🏵", "🌟", "👑"]
DIVISIONS = [(3, 3), (3, 4), (4, 4), (5, 5), (5, 5), (5, 5)]  # (дивизионов, звёзд в каждом)
ROMAN = ["I", "II", "III", "IV", "V"]
ROLES = [("🛡", "Танк"), ("⚔️", "Боец"), ("🗡", "Убийца"),
         ("🔮", "Маг"), ("🏹", "Стрелок"), ("💚", "Поддержка")]
LANES = [("💰", "Золотая линия"), ("📘", "Линия опыта"), ("✨", "Мид"),
         ("🌲", "Лес"), ("🧭", "Роум")]
LANE_CODES = "gxmjr"  # золото, опыт, мид, лес, роум
LANE_WORDS = (("золото", "золотая", "gold"), ("опыт", "exp", "эксп"), ("мид", "mid"),
              ("лес", "jungle", "лесник"), ("роум", "roam", "роумер"))
# линии героя по умолчанию (по роли); первая — основная
ROLE_LANES = {0: "41", 1: "13", 2: "3", 3: "2", 4: "0", 5: "4"}
MODES = {"ranked": "РЕЙТИНГ", "classic": "КЛАССИКА", "brawl": "БРАВЛ"}
MEDALS = {"mvp": "🏅 MVP", "gold": "🥇 Золото", "silver": "🥈 Серебро", "bronze": "🥉 Бронза"}
MANIAC_KILLS, SAVAGE_KILLS = 11, 14  # порог серий убийств
BASE_MMR = 1000
PAGE = 18  # героев на странице выбора
# настройка: (по умолчанию, мин, макс, описание)
ML_SETTINGS = {
    "cooldown": (120, 0, 3600, "пауза между матчами, сек"),
    "winrate": (52, 30, 70, "базовый шанс победы, %"),
    "reward": (30, 0, 1000, "монеты за победу"),
    "mmrwin": (25, 1, 100, "MMR за победу"),
    "mmrloss": (20, 0, 100, "MMR за поражение"),
    "decaydays": (3, 0, 60, "дней без игр до сгорания (0 = выкл)"),
    "decay": (20, 0, 200, "MMR сгорает за каждый следующий день"),
    "prize": (500, 0, 10000, "приз чемпионата от 4 участников"),
}
# роль -> «Имя:линии; ...», линии: g золото, x опыт, m мид, j лес, r роум (первая — основная)
ROSTER_VERSION = 1
ROSTER = {
    0: "Tigreal:r,x; Franco:r; Atlas:r; Khufra:r; Johnson:r; Hylos:r,x; Gloo:x,r; Grock:x,r; "
       "Minotaur:r; Akai:r,x; Baxia:x,r; Belerick:r,x; Uranus:x; Lolita:r; Gatotkaca:x,r; "
       "Barats:x; Fredrinn:x; Edith:x,r; Esmeralda:x,m",
    1: "Chou:x,j; Zilong:x,j; Paquito:x; Alucard:x,j; Yin:x,j; Balmond:x,j; Bane:x; Alpha:x,j; "
       "Freya:x; Hilda:x; Lapu-Lapu:x; Minsitthar:x; Ruby:x; Sun:x; Thamuz:x; Terizla:x; "
       "Khaleed:x; Aldous:x,j; Leomord:x,j; Martis:x,j; Roger:j,x; Guinevere:x,j; Masha:x; "
       "Argus:x; Badang:x,j; Jawhead:x,r; Silvanna:x; X.Borg:x; Yu Zhong:x; Aulus:x,j; "
       "Dyrroth:x,j; Arlott:x,j; Phoveus:x; Cici:x; Julian:x,j; Lukas:x; Benedetta:x,j",
    2: "Lancelot:j; Gusion:j,m; Hayabusa:j,x; Ling:j; Fanny:j; Saber:j; Karina:j; Helcurt:j; "
       "Natalia:j; Hanzo:j; Selena:j,m; Harley:m,j; Aamon:j; Joy:j; Nolan:j; Suyou:j,x; "
       "Yi Sun-shin:j",
    3: "Kagura:m; Eudora:m; Valentina:m; Lunox:m; Pharsa:m; Aurora:m; Cyclops:m; Alice:m,r; "
       "Gord:m; Vexana:m; Odette:m; Zhask:m; Valir:m; Lylia:m; Harith:m; Luo Yi:m,r; Yve:m; "
       "Vale:m; Xavier:m; Novaria:m; Chang'e:m; Cecilion:m; Zhuxin:m; Kadita:m; Nana:m,r",
    4: "Layla:g; Miya:g; Granger:g,j; Beatrix:g; Wanwan:g; Moskov:g,j; Bruno:g; Clint:g; "
       "Karrie:g,j; Claude:g,j; Brody:g; Irithel:g; Hanabi:g; Lesley:g,j; Popol and Kupa:g; "
       "Natan:g; Melissa:g; Ixia:g; Kimmy:g,m",
    5: "Angela:r; Estes:r; Rafaela:r; Floryn:r; Mathilda:r; Diggie:r; Carmilla:r; Kaja:r; "
       "Chip:r; Faramis:r,m",
}
sessions = {}


def rows_of(sql, *args):
    with db:
        return db.execute(sql, args).fetchall()


def execute(sql, *args):
    """Выполняет запрос и возвращает число затронутых строк."""
    with db:
        return db.execute(sql, args).rowcount


def seed_heroes():
    """Заполняет героев один раз; линии, заданные админом, не трогает."""
    done = run("SELECT value FROM meta WHERE key='roster'")
    if not done or done[0] != str(ROSTER_VERSION):
        for role, line in ROSTER.items():
            for item in line.split(";"):
                name, _, codes = item.strip().partition(":")
                lanes = "".join(str(LANE_CODES.index(c)) for c in codes.split(","))
                run("INSERT OR IGNORE INTO heroes(name, role, lanes) VALUES(?,?,?)",
                    name, role, lanes)
                run("UPDATE heroes SET lanes=? WHERE name=? AND (lanes IS NULL OR lanes='')",
                    lanes, name)
        run("INSERT OR REPLACE INTO meta VALUES('roster', ?)", str(ROSTER_VERSION))
    for role, lanes in ROLE_LANES.items():
        run("UPDATE heroes SET lanes=? WHERE role=? AND (lanes IS NULL OR lanes='')", lanes, role)


seed_heroes()


def cfg(chat, key):
    row = run("SELECT value FROM mlcfg WHERE chat=? AND key=?", chat, key)
    return row[0] if row else ML_SETTINGS.get(key, (1,))[0]


def set_cfg(chat, key, value):
    run("INSERT OR REPLACE INTO mlcfg VALUES(?,?,?)", chat, key, value)


def rank_of(stars):
    """Всего звёзд -> (номер ранга, подпись)."""
    for tier, (count, size) in enumerate(DIVISIONS):
        if stars < count * size:
            division, got = divmod(stars, size)
            return tier, f"{TIERS[tier]} {ROMAN[count - 1 - division]} · {got}/{size} ⭐"
        stars -= count * size
    tier = 6 + (stars >= 25) + (stars >= 50) + (stars >= 100)
    return tier, f"{TIERS[tier]} · {stars} ⭐"


def custom(char, emoji_id):
    return f'<tg-emoji emoji-id="{emoji_id}">{char}</tg-emoji>'


def badge(tier):
    row = run("SELECT char, id FROM rankemoji WHERE tier=?", tier)
    return custom(*row) if row else TIER_EMOJI[tier]


def lane_icon(lane):
    row = run("SELECT char, id FROM laneemoji WHERE lane=?", lane)
    return custom(*row) if row else LANES[lane][0]


def hero_face(name):
    row = run("SELECT char, id FROM heroicon WHERE name=?", name)
    return custom(*row) if row else "🦸"


def hero_label(name):
    return f"{hero_face(name)} <b>{escape(name)}</b>"


def hero_tag(name, faces=None):
    """Имя героя с его лицом (если оно назначено) — для списков и таблиц.
    faces — готовый словарь {имя: (символ, id)}, чтобы не ходить в базу на каждого."""
    if faces is None:
        row = run("SELECT char, id FROM heroicon WHERE name=?", name)
    else:
        row = faces.get(name)
    return f"{custom(*row)} {escape(name)}" if row else escape(name)


def all_heroes():
    """[(id, имя, роль, линии)] по алфавиту."""
    return sorted(rows_of("SELECT id, name, role, lanes FROM heroes"), key=lambda h: h[1].lower())


def lane_heroes(lane):
    """Герои, которые играют на этой линии: [(id, имя)]."""
    return [(h[0], h[1]) for h in all_heroes() if str(lane) in (h[3] or "")]


def find_name(text, names):
    """Номер имени из списка: точное совпадение или единственное по началу."""
    text = " ".join(text.lower().split())
    if not text:
        return None
    low = [n.lower() for n in names]
    if text in low:
        return low.index(text)
    hits = [i for i, n in enumerate(low) if n.startswith(text)]
    return hits[0] if len(hits) == 1 else None


def find_hero(text):
    heroes = all_heroes()
    index = find_name(text, [h[1] for h in heroes])
    return heroes[index] if index is not None else None


def find_lane(word):
    word = word.lower()
    for i, names in enumerate(LANE_WORDS):
        if word in names or word == LANE_CODES[i]:
            return i
    return None


def parse_lanes(text):
    out = ""
    for word in re.split(r"[\s,;]+", text.strip()):
        i = find_lane(word)
        if i is not None and str(i) not in out:
            out += str(i)
    return out


def lane_names(lanes):
    return ", ".join(f"{lane_icon(int(c))} {LANES[int(c)][1]}" for c in lanes)


def ranked_row(chat, user):
    run("INSERT OR IGNORE INTO ranked(chat,user) VALUES(?,?)", chat, user)
    return run("SELECT stars, wins, games, last FROM ranked WHERE chat=? AND user=?", chat, user)


def ml_stat(chat, user, key="mmr"):
    run("INSERT OR IGNORE INTO mlstats(chat,user) VALUES(?,?)", chat, user)
    return run(f"SELECT {key} FROM mlstats WHERE chat=? AND user=?", chat, user)[0]


def apply_decay(chat):
    """Сжигает MMR тем, кто давно не играл (но не ниже стартового)."""
    days, loss = cfg(chat, "decaydays"), cfg(chat, "decay")
    if not days or not loss:
        return
    now = time.time()
    for user, mmr, active in rows_of(
            "SELECT user, mmr, active FROM mlstats WHERE chat=? AND active>0", chat):
        periods = int((now - active) // 86400) - days
        if periods > 0:
            new = max(min(mmr, BASE_MMR), mmr - periods * loss)
            run("UPDATE mlstats SET mmr=?, active=? WHERE chat=? AND user=?",
                new, active + periods * 86400, chat, user)


def rank_line(chat, user):
    tier, label = rank_of(ranked_row(chat, user)[0])
    return f"{badge(tier)} <b>{label}</b> · MMR {ml_stat(chat, user)}"


def match_wait(chat, user):
    return int(ranked_row(chat, user)[3] + cfg(chat, "cooldown") - time.time())


def grid(items, width=2):
    return [items[i:i + width] for i in range(0, len(items), width)]


def lane_menu(uid):
    items = []
    for i, (emoji, name) in enumerate(LANES):
        row = run("SELECT id FROM laneemoji WHERE lane=?", i)
        # со своим значком текст кнопки без обычного эмодзи
        items.append((name, f"ml:{uid}:lane:{i}", row[0]) if row
                     else (f"{emoji} {name}", f"ml:{uid}:lane:{i}"))
    return buttons(*grid(items), [("✖️ Отмена", f"ml:{uid}:cancel:0")])


def hero_menu(uid, lane, page):
    heroes = lane_heroes(lane)
    pages = max(1, -(-len(heroes) // PAGE))
    page = min(max(page, 0), pages - 1)
    items = []
    for hero_id, name in heroes[page * PAGE:(page + 1) * PAGE]:
        row = run("SELECT id FROM heroicon WHERE name=?", name)
        items.append((name, f"ml:{uid}:hero:{hero_id}", row[0]) if row
                     else (name, f"ml:{uid}:hero:{hero_id}"))
    nav = []
    if page > 0:
        nav.append(("◀️", f"ml:{uid}:page:{page - 1}"))
    nav.append((f"{page + 1}/{pages}", f"ml:{uid}:page:{page}"))
    if page < pages - 1:
        nav.append(("▶️", f"ml:{uid}:page:{page + 1}"))
    return buttons(*grid(items, 3), nav,
                   [("🎲 Случайный", f"ml:{uid}:hero:0"), ("⬅️ Линии", f"ml:{uid}:back:0")])


def pick_team(mine=None, taken=()):
    """Состав на 5 линий: по герою на линию и каждый подходит своей линии."""
    used, team = set(taken), {}
    if mine:
        team[mine[0]] = mine[1]
        used.add(mine[1])
    everyone = [h[1] for h in all_heroes()]
    for lane in range(len(LANES)):
        if lane in team:
            continue
        pool = ([n for _, n in lane_heroes(lane) if n not in used]
                or [n for n in everyone if n not in used] or everyone)
        team[lane] = random.choice(pool)
        used.add(team[lane])
    return team


def roll_team(team, win):
    players = []
    for lane, hero in team.items():
        k = random.randint(2 if win else 0, 15)
        d = random.randint(0, 5 if win else 10)
        a = random.randint(1, 18)
        players.append({"lane": lane, "hero": hero, "k": k, "d": d, "a": a,
                        "score": k + a * 0.7 - d * 0.8 + random.random()})
    return players


def board(players, mine=None):
    lines = []
    for p in sorted(players, key=lambda p: p["lane"]):
        medal = MEDALS[p["medal"]].split()[0] + " " if "medal" in p else ""
        arrow = "➤ " if p["lane"] == mine else ""
        lines.append(f"{medal}{arrow}{lane_icon(p['lane'])} {hero_tag(p['hero'])} — "
                     f"{p['k']}/{p['d']}/{p['a']}")
    return "\n".join(lines)


def play_match(chat, user, mode, lane, hero_id):
    """Разыгрывает матч, сохраняет результат и возвращает текст карточки."""
    apply_decay(chat)
    name, role, lanes = run("SELECT name, role, lanes FROM heroes WHERE id=?", hero_id)
    stars, wins, games, _ = ranked_row(chat, user)
    run("INSERT OR IGNORE INTO heromm(chat,user,hero) VALUES(?,?,?)", chat, user, name)
    power, hero_games = run("SELECT power, games FROM heromm WHERE chat=? AND user=? AND hero=?",
                            chat, user, name)
    main_lane = (lanes or "")[:1] == str(lane)
    chance = min(cfg(chat, "winrate") + (5 if main_lane else 2) + min(hero_games // 10, 5), 80)
    win = random.random() * 100 < chance

    ally_team = pick_team((lane, name))
    enemy_team = pick_team(None, ally_team.values())
    ally, enemy = roll_team(ally_team, win), roll_team(enemy_team, not win)
    order = sorted(ally, key=lambda p: p["score"], reverse=True)
    medals = (("mvp", "gold", "silver", "bronze", "bronze") if win
              else ("gold", "silver", "bronze", "bronze", "bronze"))
    for player_row, medal in zip(order, medals):
        # игрок с «Маньяком» (и «Саважем») не может получить бронзу
        if medal == "bronze" and player_row["k"] >= MANIAC_KILLS:
            medal = "silver"
        player_row["medal"] = medal
    me = next(p for p in ally if p["lane"] == lane)
    medal, kills, deaths, assists = me["medal"], me["k"], me["d"], me["a"]

    ml_stat(chat, user)  # создаёт строку статистики, если её нет
    mmr, streak, best = run("SELECT mmr, streak, best FROM mlstats WHERE chat=? AND user=?",
                            chat, user)
    streak = streak + 1 if win else 0
    bonus_mmr = {"mvp": 10, "gold": 5, "silver": 2, "bronze": 0}[medal]
    new_mmr, new_stars = mmr, stars
    if mode == "ranked":
        if win:
            new_mmr += cfg(chat, "mmrwin") + bonus_mmr + min(streak, 5)
            new_stars += 1
        else:
            new_mmr = max(0, mmr - max(0, cfg(chat, "mmrloss") - bonus_mmr))
            new_stars -= rank_of(stars)[0] > 0
    reward = cfg(chat, "reward") if win else 0
    if mode != "ranked":
        reward //= 3
    reward += 20 if medal == "mvp" else 0
    gain = (20 + bonus_mmr) if win else -min(10, power)

    run("UPDATE ranked SET stars=?, wins=?, games=?, last=? WHERE chat=? AND user=?",
        new_stars, wins + win, games + 1, time.time(), chat, user)
    run(f"UPDATE mlstats SET mmr=?, streak=?, best=?, active=?, {medal}={medal}+1 "
        "WHERE chat=? AND user=?", new_mmr, streak, max(best, streak), time.time(), chat, user)
    run("UPDATE heromm SET power=?, games=games+1, wins=wins+? WHERE chat=? AND user=? AND hero=?",
        max(0, power + gain), int(win), chat, user, name)
    run("INSERT INTO matches VALUES(?,?,?,?,?,?,?,?,?)", chat, user, time.time(), mode, name,
        int(win), f"{kills}/{deaths}/{assists}", medal, new_mmr - mmr)
    add_coins(chat, user, reward)

    feat = ("🔥 SAVAGE!" if kills >= SAVAGE_KILLS
            else "⚡ МАНЬЯК!" if kills >= MANIAC_KILLS else "")
    old_tier, tier = rank_of(stars)[0], rank_of(new_stars)[0]
    news = "\n🎊 <b>Новый ранг!</b>" if tier > old_tier else \
        "\n📉 Ранг понижен" if tier < old_tier else ""
    progress = (f"📊 <b>MMR:</b> {mmr} → <b>{new_mmr}</b> ({new_mmr - mmr:+})\n"
                if mode == "ranked" else "")
    power_now = max(0, power + gain)
    return (
        f"<b>{'🏆 ПОБЕДА' if win else '💀 ПОРАЖЕНИЕ'}</b> · {MODES[mode]} · "
        f"{random.randint(9, 24)}:{random.randint(0, 59):02}\n"
        f"<blockquote>{hero_label(name)} · {ROLES[role][1]}\n"
        f"{lane_icon(lane)} {LANES[lane][1]}{' · ⭐ основная линия' if main_lane else ''}\n"
        f"⚔️ <b>{kills}/{deaths}/{assists}</b> · <b>{MEDALS[medal]}</b>"
        f"{' · ' + feat if feat else ''}</blockquote>\n"
        f"<blockquote expandable><b>Твоя команда</b>\n{board(ally, lane)}\n\n"
        f"<b>Соперники</b>\n{board(enemy)}</blockquote>\n"
        f"<blockquote>{progress}💥 <b>Сила героя:</b> {power_now} ({power_now - power:+})\n"
        f"{rank_line(chat, user)}{news}\n"
        f"{COIN} +{reward}" + (f" · 🔥 серия {streak}" if streak > 1 else "") + "</blockquote>")


@group.message(Command("ranked", "classic", "brawl"))
async def start_match(message: Message, command: CommandObject):
    if not (me := await player(message)):
        return
    chat, mode = message.chat.id, command.command
    left = match_wait(chat, me.id)
    if left > 0:
        return await say(message, "⏳ Поиск матча", f"Подожди {left + 1} сек.")
    if mode == "brawl":
        lane = random.randrange(len(LANES))
        pool = lane_heroes(lane) or [(h[0], h[1]) for h in all_heroes()]
        return await message.reply(play_match(chat, me.id, mode, lane, random.choice(pool)[0]))
    now = time.time()
    for key in [k for k, v in sessions.items() if now - v["ts"] > 600]:
        del sessions[key]  # забытые выборы
    sessions[(chat, me.id)] = {"mode": mode, "ts": now}
    await message.reply(card(f"🎮 {MODES[mode]} · выбери линию", mention(me.id, me.full_name)),
                        reply_markup=lane_menu(me.id))


async def ml_edit(call: CallbackQuery, text, markup=None):
    try:
        await call.message.edit_text(text, reply_markup=markup)
    except TelegramAPIError:
        pass  # то же сообщение или оно устарело


async def show_heroes(call: CallbackQuery, session, uid):
    lane, heroes = session["lane"], lane_heroes(session["lane"])
    pages = max(1, -(-len(heroes) // PAGE))
    session["page"] = page = min(max(session.get("page", 0), 0), pages - 1)
    body = (f"{lane_icon(lane)} <b>{LANES[lane][1]}</b>\n"
            f"Героев: {len(heroes)} · страница {page + 1}/{pages}")
    await ml_edit(call, card(f"🎮 {MODES[session['mode']]} · выбери героя", body),
                  hero_menu(uid, lane, page))


@group.callback_query(F.data.startswith("ml:"))
async def match_buttons(call: CallbackQuery):
    _, owner, step, raw = call.data.split(":")
    uid, chat, value = call.from_user.id, call.message.chat.id, int(raw)
    if uid != int(owner):
        return await call.answer("Это не твой матч", show_alert=True)
    session = sessions.get((chat, uid))
    if not session:
        return await call.answer("Матч устарел, начни заново")
    head = f"🎮 {MODES[session['mode']]}"
    if step == "cancel":
        del sessions[(chat, uid)]
        await ml_edit(call, card(head, "Поиск отменён."))
    elif step == "back":
        session.pop("lane", None)
        await ml_edit(call, card(f"{head} · выбери линию", "Куда идём?"), lane_menu(uid))
    elif step == "lane" and 0 <= value < len(LANES):
        session.update(lane=value, page=0)
        await show_heroes(call, session, uid)
    elif step == "page" and "lane" in session:
        session["page"] = value
        await show_heroes(call, session, uid)
    elif step == "hero" and "lane" in session:
        lane = session["lane"]
        if value:
            row = run("SELECT lanes FROM heroes WHERE id=?", value)
            if not row or str(lane) not in (row[0] or ""):
                return await call.answer("Этот герой не играет на этой линии", show_alert=True)
        else:
            pool = lane_heroes(lane)
            if not pool:
                return await call.answer("На этой линии нет героев", show_alert=True)
            value = random.choice(pool)[0]
        if match_wait(chat, uid) > 0:
            return await call.answer("Ещё идёт пауза между матчами", show_alert=True)
        del sessions[(chat, uid)]  # до await, чтобы двойной клик не сыграл дважды
        await ml_edit(call, play_match(chat, uid, session["mode"], lane, value))
    await call.answer()


@group.message(Command("rank", "mlprofile"))
async def my_rank(message: Message, command: CommandObject):
    if not (me := await player(message)):
        return
    chat = message.chat.id
    uid, name, _ = other_user(message, command.args) or (me.id, me.full_name, [])
    apply_decay(chat)
    _, wins, games, _ = ranked_row(chat, uid)
    ml_stat(chat, uid)
    mvp, gold, silver, bronze, best, champs = run(
        "SELECT mvp, gold, silver, bronze, best, champs FROM mlstats WHERE chat=? AND user=?",
        chat, uid)
    heroes = rows_of("SELECT hero, power, games, wins FROM heromm WHERE chat=? AND user=? "
                     "AND games>0 ORDER BY power DESC LIMIT 3", chat, uid)
    top3 = "\n".join(f"{hero_label(h)} — {p} 💥 · {g} игр · {round(w * 100 / g)}%"
                     for h, p, g, w in heroes) or "ещё не играл"
    rate = round(wins * 100 / games) if games else 0
    await message.reply(
        f"<b>🏆 Профиль бойца</b> {mention(uid, name)}\n"
        f"<blockquote>{rank_line(chat, uid)}\n🎮 <b>Матчей:</b> {games} · 📈 {rate}% побед\n"
        f"🔥 <b>Лучшая серия:</b> {best} · 🏆 <b>Кубков:</b> {champs}</blockquote>\n"
        f"<blockquote>🏅 MVP: <b>{mvp}</b>   🥇 {gold}   🥈 {silver}   🥉 {bronze}</blockquote>\n"
        f"<blockquote><b>Лучшие герои</b>\n{top3}</blockquote>")


TOPS = {"mmr": "📊 MMR", "stars": "⭐ Ранг", "mvp": "🏅 MVP", "wins": "📈 Победы",
        "power": "💥 Герои"}


def top_text(chat, kind):
    apply_decay(chat)
    join = "JOIN users u USING(chat, user) WHERE t.chat=?"
    if kind == "mmr":
        sql = f"SELECT u.name, t.mmr FROM mlstats t {join} AND t.active>0 ORDER BY t.mmr DESC"
    elif kind == "mvp":
        sql = f"SELECT u.name, t.mvp FROM mlstats t {join} AND t.mvp>0 ORDER BY t.mvp DESC"
    elif kind == "power":
        sql = (f"SELECT u.name || ' · ' || t.hero, t.power FROM heromm t {join} "
               "AND t.power>0 ORDER BY t.power DESC")
    else:
        sql = f"SELECT u.name, t.{kind} FROM ranked t {join} AND t.games>0 ORDER BY t.{kind} DESC"
    lines = []
    for i, (name, value) in enumerate(rows_of(sql + " LIMIT 10", chat), 1):
        place = ("🥇", "🥈", "🥉")[i - 1] if i <= 3 else f"<b>{i}.</b>"
        shown = f"{badge(rank_of(value)[0])} {rank_of(value)[1]}" if kind == "stars" else value
        if kind == "power":  # «Игрок · Герой»: герою добавляем лицо
            who, _, hero = name.rpartition(" · ")
            label = f"{escape(who)} · {hero_tag(hero)}"
        else:
            label = escape(name)
        lines.append(f"{place} {label} — {shown}")
    return (f"<b>👑 Топ · {TOPS[kind]}</b> · сезон {cfg(chat, 'season')}\n"
            f"<blockquote>{chr(10).join(lines) or 'Пока пусто.'}</blockquote>")


def top_menu():
    return buttons(*grid([(t, f"top:{k}") for k, t in TOPS.items()], 3))


@group.message(Command("mltop", "rtop"))
async def ml_top(message: Message):
    await message.reply(top_text(message.chat.id, "mmr"), reply_markup=top_menu())


@group.callback_query(F.data.startswith("top:"))
async def ml_top_switch(call: CallbackQuery):
    kind = call.data.split(":")[1]
    if kind in TOPS:
        try:
            await call.message.edit_text(top_text(call.message.chat.id, kind),
                                         reply_markup=top_menu())
        except TelegramAPIError:
            pass
    await call.answer()


@group.message(Command("matches"))
async def match_history(message: Message):
    if not (me := await player(message)):
        return
    rows = rows_of("SELECT mode, hero, win, kda, medal, delta FROM matches "
                   "WHERE chat=? AND user=? ORDER BY ts DESC LIMIT 10", message.chat.id, me.id)
    body = "\n".join(
        f"{'🟢' if w else '🔴'} {hero_tag(h)} {k} {MEDALS[m].split()[0]} · {MODES[mode].title()}"
        + (f" <b>{d:+}</b>" if mode == "ranked" else "") for mode, h, w, k, m, d in rows)
    await say(message, "📜 Последние матчи", body or "Матчей ещё не было.")


@group.message(Command("heroes"))
async def hero_list(message: Message, command: CommandObject = None):
    query = (command.args or "").strip() if command else ""
    if query:
        hero = find_hero(query)
        if not hero:
            return await say(message, "🦸 Не нашла героя", "Проверь имя: /heroes")
        _, name, role, lanes = hero
        extra = ""
        if not message.sender_chat:
            row = run("SELECT power, games, wins FROM heromm WHERE chat=? AND user=? AND hero=?",
                      message.chat.id, message.from_user.id, name)
            if row and row[1]:
                extra = (f"\n💥 <b>Твоя сила:</b> {row[0]} · {row[1]} игр · "
                         f"{round(row[2] * 100 / row[1])}% побед")
        return await message.reply(
            f"{hero_label(name)}\n<blockquote>{ROLES[role][0]} <b>Роль:</b> {ROLES[role][1]}\n"
            f"<b>Линии:</b> {lane_names(lanes)}{extra}</blockquote>")
    heroes, parts = all_heroes(), []
    faces = {n: (c, i) for n, c, i in rows_of("SELECT name, char, id FROM heroicon")}
    if faces:
        # с лицами — по сообщению на линию: в одном Telegram не показывает слишком много эмодзи
        await message.reply(f"<b>🦸 Герои · {len(heroes)}</b>\n<i>Карточка героя: /heroes Имя</i>")
        for lane, (_, title) in enumerate(LANES):
            names = ", ".join(hero_tag(h[1], faces) for h in heroes if str(lane) in (h[3] or ""))
            await message.answer(f"{lane_icon(lane)} <b>{title}</b>\n"
                                 f"<blockquote expandable>{names or '—'}</blockquote>")
        return
    for lane, (_, title) in enumerate(LANES):
        names = ", ".join(escape(h[1]) for h in heroes if str(lane) in (h[3] or ""))
        parts.append(f"{lane_icon(lane)} <b>{title}</b>\n{names or '—'}")
    await message.reply(f"<b>🦸 Герои · {len(heroes)}</b>\n"
                        f"<blockquote expandable>{chr(10).join(parts)}</blockquote>\n"
                        "<i>Карточка героя: /heroes Имя</i>")


@group.message(Command("addhero", "delhero", "herolane"))
async def edit_heroes(message: Message, command: CommandObject):
    if not await require(message, "can_promote_members"):
        return
    name_part, _, lane_part = (command.args or "").partition("|")
    lanes = parse_lanes(lane_part)
    if command.command == "herolane":
        hero = find_hero(name_part)
        if not hero or not lanes:
            return await say(message, "🧭 Линии героя",
                             "<code>/herolane Layla | золото лес</code>",
                             "Линии: золото, опыт, мид, лес, роум. Первая — основная")
        run("UPDATE heroes SET lanes=? WHERE id=?", lanes, hero[0])
        return await say(message, "✅ Линии обновлены", f"{hero_label(hero[1])}\n{lane_names(lanes)}")
    if command.command == "delhero":
        hero = find_hero(name_part)
        if not hero:
            return await say(message, "🗑 Кого убрать?", "<code>/delhero Имя</code>")
        if any(len(lane_heroes(int(c))) <= 1 for c in hero[3] or ""):
            return await say(message, "🙅 Нельзя", "На линии должен остаться хотя бы один герой.")
        run("DELETE FROM heroes WHERE id=?", hero[0])
        return await say(message, "🗑 Готово", f"{escape(hero[1])} убран. Список: /heroes")
    words = name_part.split()
    roles = {r.lower(): i for i, (_, r) in enumerate(ROLES)}
    if len(words) < 2 or words[0].lower() not in roles:
        return await say(message, "🦸 Новый герой", "<code>/addhero Маг Имя | мид роум</code>",
                         "Роли: Танк, Боец, Убийца, Маг, Стрелок, Поддержка. "
                         "Линии можно не указывать")
    role, name = roles[words[0].lower()], " ".join(words[1:])[:24]
    if any(h[1].lower() == name.lower() for h in all_heroes()):
        return await say(message, "🙅 Уже есть", escape(name))
    run("INSERT INTO heroes(name, role, lanes) VALUES(?,?,?)", name, role, lanes or ROLE_LANES[role])
    await say(message, "✅ Герой добавлен",
              f"{escape(name)} · {ROLES[role][1]}\n{lane_names(lanes or ROLE_LANES[role])}")


@group.message(Command("heroicon"))
async def hero_icon(message: Message):
    if not await require(message, "can_promote_members", True):
        return
    found, words = pick_emojis(message)
    hero = find_hero(" ".join(words))
    if not hero or not found:
        return await say(message, "🎭 Лицо героя", "<code>/heroicon Layla</code> + эмодзи",
                         "Или номер из пака: /heroicon Layla 12")
    run("INSERT OR REPLACE INTO heroicon VALUES(?,?,?)", hero[1], *found[0])
    await say(message, "✅ Сохранено", hero_label(hero[1]))


@group.message(Command("herofaces"))
async def hero_faces(message: Message):
    """Лица героям подряд (по алфавиту): с названного героя или с первого без лица."""
    if not await require(message, "can_promote_members", True):
        return
    found, words = pick_emojis(message)
    heroes = all_heroes()
    have = {n for (n,) in rows_of("SELECT name FROM heroicon")}
    if words:
        start_hero = find_hero(" ".join(words))
        if not start_hero:
            return await say(message, "🦸 Не нашла героя", "Проверь имя: /faces")
        start = heroes.index(start_hero)
    else:
        start = next((i for i, h in enumerate(heroes) if h[1] not in have), 0)
    if not found:
        return await say(message, "🎭 Лица героев",
                         "Отправь команду и эмодзи в одном сообщении.\n"
                         "<code>/herofaces Layla</code> + 20 эмодзи — Layla и следующие 19 по алфавиту.\n"
                         "Из пака: <code>/herofaces Layla 1-20</code>\n"
                         "Без имени — продолжу с первого героя без лица.",
                         "Порядок и кто уже готов: /faces")
    given = list(zip(heroes[start:], found))
    for hero, (char, emoji_id) in given:
        run("INSERT OR REPLACE INTO heroicon VALUES(?,?,?)", hero[1], char, emoji_id)
    nxt = heroes[start + len(given)][1] if start + len(given) < len(heroes) else None
    skipped = len(found) - len(given)
    await say(message, "✅ Лица назначены",
              f"С {escape(given[0][0][1])} по {escape(given[-1][0][1])}: <b>{len(given)}</b>"
              + (f"\nЛишних эмодзи: {skipped}" if skipped else "")
              + (f"\nДальше: <b>{escape(nxt)}</b> — команда /herofaces" if nxt else "\nГероев больше нет 🎉"))


@group.message(Command("faces", "delfaces"))
async def faces(message: Message, command: CommandObject):
    # /faces доступна и модераторам бота, а полный сброс /delfaces — только админам
    if not await require(message, "can_promote_members", command.command == "faces"):
        return
    if command.command == "delfaces":
        if (command.args or "").strip().lower() != "да":
            return await say(message, "⚠️ Сбросить все лица?", "Подтверди: <code>/delfaces да</code>")
        run("DELETE FROM heroicon")
        return await say(message, "🧽 Сброшено", "У героев снова обычные значки.")
    heroes = all_heroes()
    have = {n for (n,) in rows_of("SELECT name FROM heroicon")}
    lines = "\n".join(f"{'✅' if h[1] in have else '▫️'} {i}. {escape(h[1])}"
                      for i, h in enumerate(heroes, 1))
    ready = sum(h[1] in have for h in heroes)
    await message.reply(f"<b>🎭 Лица героев</b> · {ready}/{len(heroes)}\n"
                        f"<blockquote expandable>{lines}</blockquote>\n"
                        "<i>Назначить подряд: /herofaces</i>")


@group.message(Command("ranks"))
async def all_ranks(message: Message):
    body = "\n".join(f"{badge(i)} <b>{name}</b>" for i, name in enumerate(TIERS))
    await message.reply(f"<b>🗺 Ранги</b>\n<blockquote>{body}</blockquote>")


@group.message(Command("setrank"))
async def set_rank(message: Message):
    if not await require(message, "can_promote_members"):
        return
    found, words = pick_emojis(message)
    if not found:
        body = "\n".join(f"<b>{i}.</b> {name}" for i, name in enumerate(TIERS, 1))
        return await say(message, "🎨 Значки рангов", body,
                         "10 эмодзи по порядку или номера из пака: /setrank 1-10. "
                         "С середины: /setrank Эпик 12 13")
    start = 0
    if words and words[0].isdigit() and 1 <= int(words[0]) <= len(TIERS):
        start = int(words[0]) - 1
    elif (index := find_name(" ".join(words), TIERS)) is not None:
        start = index
    for tier, (char, emoji_id) in enumerate(found[:len(TIERS) - start], start):
        run("INSERT OR REPLACE INTO rankemoji VALUES(?,?,?)", tier, char, emoji_id)
    await all_ranks(message)


@group.message(Command("setlane", "dellane"))
async def set_lane(message: Message, command: CommandObject):
    if not await require(message, "can_promote_members"):
        return
    if command.command == "dellane":
        run("DELETE FROM laneemoji")
        return await say(message, "🧽 Сброшено", "Линии снова с обычными эмодзи.")
    found, words = pick_emojis(message)
    if not found:
        body = "\n".join(f"<b>{i}.</b> {lane_icon(i - 1)} {name}"
                         for i, (_, name) in enumerate(LANES, 1))
        return await say(message, "🎨 Значки линий", body,
                         "5 эмодзи по порядку или номера из пака: /setlane 3 5 7 9 11. "
                         "Одна линия: /setlane мид 12")
    start = find_lane(words[0]) if words else None
    start = start or 0
    for lane, (char, emoji_id) in enumerate(found[:len(LANES) - start], start):
        run("INSERT OR REPLACE INTO laneemoji VALUES(?,?,?)", lane, char, emoji_id)
    body = "\n".join(f"{lane_icon(i)} {name}" for i, (_, name) in enumerate(LANES))
    await say(message, "✅ Значки линий", body, "Появятся на кнопках выбора линии")


@group.message(Command("mlset"))
async def ml_settings(message: Message, command: CommandObject):
    if not await require(message, "can_promote_members"):
        return
    chat, words = message.chat.id, (command.args or "").split()
    if len(words) == 2 and words[0] in ML_SETTINGS and words[1].isascii() and words[1].isdigit():
        _, low, high, _ = ML_SETTINGS[words[0]]
        set_cfg(chat, words[0], min(max(int(words[1]), low), high))
    body = "\n".join(f"<code>{key}</code> = <b>{cfg(chat, key)}</b> — {info[3]}"
                     for key, info in ML_SETTINGS.items())
    await say(message, "⚙️ Настройки арены", body, "Изменить: /mlset cooldown 60")


@group.message(Command("season", "newseason"))
async def season(message: Message, command: CommandObject):
    chat = message.chat.id
    current = cfg(chat, "season")
    if command.command == "season":
        return await say(message, "🗓 Сезон", f"Идёт сезон <b>{current}</b>.")
    if not await require(message, "can_promote_members"):
        return
    if (command.args or "").strip().lower() != "да":
        return await say(message, "⚠️ Новый сезон",
                         "Звёзды уполовинятся, MMR приблизится к 1000.\n"
                         "Подтверди: <code>/newseason да</code>")
    final = top_text(chat, "mmr")
    run("UPDATE ranked SET stars=stars/2 WHERE chat=?", chat)
    run("UPDATE mlstats SET mmr=?+(mmr-?)/2, streak=0 WHERE chat=?", BASE_MMR, BASE_MMR, chat)
    set_cfg(chat, "season", current + 1)
    await message.answer(f"<b>🎆 Сезон {current} завершён!</b>\n{final}")


# ───────────────────────── Чемпионат ─────────────────────────
def champ_players(chat):
    return rows_of("SELECT user, name FROM champ_players WHERE chat=?", chat)


def champ_text(chat, fee):
    players = champ_players(chat)
    names = "\n".join(f"{i}. {escape(n)}" for i, (_, n) in enumerate(players, 1)) or "пока никого"
    prize = cfg(chat, "prize") if len(players) >= 4 else 0
    return (f"<b>🏟 ЧЕМПИОНАТ</b>\n<blockquote>🎟 <b>Взнос:</b> {fee} {COIN}\n"
            f"💰 <b>Фонд:</b> {fee * len(players) + prize} {COIN}</blockquote>\n"
            f"<blockquote><b>Участники ({len(players)}/16)</b>\n{names}</blockquote>\n"
            "<i>Старт и отмена — кнопками у админов</i>")


def champ_menu():
    return buttons([("⚔️ Участвовать", "champ:join")],
                   [("🚀 Старт", "champ:start"), ("✖️ Отменить", "champ:cancel")])


@group.message(Command("champ"))
async def champ(message: Message, command: CommandObject):
    if not await require(message, "can_change_info"):
        return
    chat = message.chat.id
    row = run("SELECT fee FROM champ WHERE chat=?", chat)
    if row:
        fee = row[0]
    else:
        arg = (command.args or "").strip()
        fee = number(arg) or 0
        run("INSERT INTO champ VALUES(?,?)", chat, fee)
    await message.answer(champ_text(chat, fee), reply_markup=champ_menu())


def run_bracket(chat, players):
    """Олимпийская система: шанс зависит от разницы MMR, серии до 2 побед."""
    alive = random.sample(players, len(players))
    log, round_no, runner = [], 1, None
    while len(alive) > 1:
        title = "Финал" if len(alive) == 2 else f"Раунд {round_no}"
        lines, winners = [], []
        for i in range(0, len(alive) - 1, 2):
            a, b = alive[i], alive[i + 1]
            chance = 1 / (1 + 10 ** ((ml_stat(chat, b[0]) - ml_stat(chat, a[0])) / 400))
            score = [0, 0]
            while max(score) < 2:
                score[0 if random.random() < chance else 1] += 1
            winner, loser = (a, b) if score[0] > score[1] else (b, a)
            winners.append(winner)
            runner = loser
            lines.append(f"{escape(a[1])} <b>{score[0]}:{score[1]}</b> {escape(b[1])}")
        if len(alive) % 2:
            winners.append(alive[-1])
            lines.append(f"{escape(alive[-1][1])} проходит без боя")
        log.append(f"<blockquote><b>{title}</b>\n" + "\n".join(lines) + "</blockquote>")
        alive, round_no = winners, round_no + 1
    return alive[0], runner, "\n".join(log)


@group.callback_query(F.data.startswith("champ:"))
async def champ_buttons(call: CallbackQuery):
    chat, user, step = call.message.chat.id, call.from_user, call.data.split(":")[1]
    if step != "join":
        member = await call.bot.get_chat_member(chat, user.id)
        if member.status not in ("creator", "administrator"):
            return await call.answer("Только для админов", show_alert=True)
    row = run("SELECT fee FROM champ WHERE chat=?", chat)  # читаем после await
    if not row:
        return await call.answer("Чемпионат уже закрыт")
    fee, players = row[0], champ_players(chat)
    if step == "join":
        if any(uid == user.id for uid, _ in players):
            return await call.answer("Ты уже в списке")
        if len(players) >= 16:
            return await call.answer("Мест нет", show_alert=True)
        if fee and not spend(chat, user.id, fee):
            return await call.answer("Не хватает монет на взнос", show_alert=True)
        run("INSERT INTO champ_players VALUES(?,?,?)", chat, user.id, user.full_name)
        await call.message.edit_text(champ_text(chat, fee), reply_markup=champ_menu())
        return await call.answer("Ты в игре!")
    if step == "start" and len(players) < 2:
        return await call.answer("Нужно минимум 2 участника", show_alert=True)
    run("DELETE FROM champ WHERE chat=?", chat)
    run("DELETE FROM champ_players WHERE chat=?", chat)
    if step == "cancel":
        for uid, _ in players:
            add_coins(chat, uid, fee)
        await call.message.edit_text(card("🏟 Чемпионат отменён", "Взносы возвращены."))
        return await call.answer()
    winner, runner, bracket = run_bracket(chat, players)
    pool = fee * len(players) + (cfg(chat, "prize") if len(players) >= 4 else 0)
    second = pool * 3 // 10
    add_coins(chat, winner[0], pool - second)
    add_coins(chat, runner[0], second)
    ml_stat(chat, winner[0])
    run("UPDATE mlstats SET champs=champs+1 WHERE chat=? AND user=?", chat, winner[0])
    run("INSERT INTO gifts VALUES(?,?,?,?)", chat, winner[0], "🏆", "Чемпионат")
    await call.message.edit_text(
        f"<b>🏟 Итоги чемпионата</b>\n{bracket}\n"
        f"<blockquote>👑 <b>Чемпион:</b> {mention(*winner)} — {pool - second} {COIN} и 🏆\n"
        f"🥈 <b>Финалист:</b> {mention(*runner)} — {second} {COIN}</blockquote>")
    await call.answer()


# ───────────────────────── Premium-эмодзи ─────────────────────────
PACKS = ["WinxML", "GameEmoji"]  # что грузит /loadpack без аргументов
EMOJI_RE = re.compile("[\U0001F000-\U0001FAFF\u2300-\u23FF\u25A0-\u25FF\u2600-\u27BF"
                      "\u2934\u2935\u2B00-\u2BFF\u2139\u21A9\u21AA\u3030\u303D\u3297\u3299]")


def entity_char(text, entity):
    """Символ(ы) под entity: смещения Telegram считаются в UTF-16."""
    data = text.encode("utf-16-le")
    return data[entity.offset * 2:(entity.offset + entity.length) * 2].decode("utf-16-le")


def strip_custom(text, entities):
    data, out, pos = text.encode("utf-16-le"), bytearray(), 0
    for entity in sorted(entities, key=lambda e: e.offset):
        out += data[pos * 2:entity.offset * 2]
        pos = entity.offset + entity.length
    out += data[pos * 2:]
    return out.decode("utf-16-le")


def message_entities(source):
    entities = getattr(source, "entities", None) or getattr(source, "caption_entities", None) or []
    return [e for e in entities if e.type == "custom_emoji"]


def custom_emojis(message: Message):
    """Premium-эмодзи из сообщения или из того, на которое ответили: [(символ, id)]."""
    for source in (message, message.reply_to_message):
        if source:
            text = getattr(source, "text", None) or getattr(source, "caption", None) or ""
            found = [(entity_char(text, e), e.custom_emoji_id) for e in message_entities(source)]
            if found:
                return found
    return []


def clean_args(message: Message):
    """Текст после команды без premium-эмодзи."""
    text = message.text or message.caption or ""
    entities = message_entities(message)
    if entities:
        text = strip_custom(text, entities)
    parts = text.split(None, 1)
    return parts[1] if len(parts) > 1 else ""


def pack_view(chat):
    return {i: (c, e) for i, c, e in rows_of("SELECT idx, char, id FROM packview WHERE chat=?", chat)}


def pick_emojis(message: Message):
    """-> ([(символ, id)], остальные слова). Эмодзи берутся из сообщения (или ответа),
    а если их нет — по номерам и диапазонам из последнего /pack."""
    found, args = custom_emojis(message), clean_args(message)
    if found:
        return found, args.split()
    view, words = pack_view(message.chat.id), []
    for word in args.replace(",", " ").split():
        match = re.fullmatch(r"(\d{1,3})(?:-(\d{1,3}))?", word)
        if match and view:
            low = int(match[1])
            high = int(match[2] or low)
            found += [view[i] for i in range(low, min(high, low + 199) + 1) if i in view]
        else:
            words.append(word)
    return found, words


def pack_names(text):
    """Имена паков из ссылок и слов: t.me/addemoji/Имя, @Имя, Имя."""
    names = []
    for token in re.split(r"[\s,;]+", text or ""):
        token = token.split("?")[0].rstrip("/").split("/")[-1].lstrip("@")
        if (re.fullmatch(r"[A-Za-z0-9_]{1,64}", token) and token.lower() not in ("replace", "all", "noai")
                and token not in names):
            names.append(token)
    return names


def emoji_table():
    return dict(rows_of("SELECT char, id FROM emoji"))


def emoji_pattern(table):
    keys = "|".join(re.escape(k) for k in sorted(table, key=len, reverse=True))
    return re.compile(rf"(?<!‍)({keys})️?(?!‍)")


def decorate(text):
    """Заменяет обычные эмодзи в HTML-тексте на сохранённые premium."""
    table = emoji_table()
    if not table:
        return text
    pattern = emoji_pattern(table)
    parts = re.split(r"(<code>.*?</code>|<tg-emoji[^>]*>.*?</tg-emoji>|<[^>]+>)", text, flags=re.S)
    for i in range(0, len(parts), 2):  # чётные части — текст вне тегов
        parts[i] = pattern.sub(lambda m: custom(m[0], table[m[1]]), parts[i])
    return "".join(parts)


def decorate_buttons(markup):
    """Ставит premium-значок на кнопки, которые начинаются с эмодзи."""
    table = emoji_table()
    if not table or not getattr(markup, "inline_keyboard", None):
        return markup
    pattern, changed, rows = emoji_pattern(table), False, []
    for row in markup.inline_keyboard:
        new_row = []
        for button in row:
            match = None if getattr(button, "icon_custom_emoji_id", None) else pattern.match(button.text)
            rest = button.text[match.end():].strip() if match else ""
            if rest:
                button = button.model_copy(
                    update={"text": rest, "icon_custom_emoji_id": table[match[1]]})
                changed = True
            new_row.append(button)
        rows.append(new_row)
    return markup.model_copy(update={"inline_keyboard": rows}) if changed else markup


def has_custom(method):
    if "<tg-emoji" in (method.text or ""):
        return True
    rows = getattr(getattr(method, "reply_markup", None), "inline_keyboard", None) or []
    return any(getattr(b, "icon_custom_emoji_id", None) for row in rows for b in row)


def plain_method(method):
    """Тот же запрос без premium: обычные эмодзи в тексте и без значков на кнопках."""
    update = {"text": re.sub(r"<tg-emoji[^>]*>(.*?)</tg-emoji>", r"\1", method.text, flags=re.S)}
    markup = getattr(method, "reply_markup", None)
    if getattr(markup, "inline_keyboard", None):
        rows = [[b.model_copy(update={"icon_custom_emoji_id": None})
                 if getattr(b, "icon_custom_emoji_id", None) else b for b in row]
                for row in markup.inline_keyboard]
        update["reply_markup"] = markup.model_copy(update={"inline_keyboard": rows})
    return method.model_copy(update=update)


async def premium(make_request, bot, method):
    if type(method).__name__ in ("SendMessage", "EditMessageText") and getattr(method, "text", None):
        update = {}
        if (new := decorate(method.text)) != method.text:
            update["text"] = new
        markup = getattr(method, "reply_markup", None)
        if markup is not None and (new_markup := decorate_buttons(markup)) is not markup:
            update["reply_markup"] = new_markup
        if update:
            method = method.model_copy(update=update)
        if has_custom(method):
            try:
                return await make_request(bot, method)
            except TelegramBadRequest as error:
                if "not modified" in str(error):
                    raise
                logging.warning("Premium-эмодзи не приняты (%s), отправляю обычные", error)
                return await make_request(bot, plain_method(method))
    return await make_request(bot, method)


def used_emojis():
    """Все эмодзи, которые встречаются в текстах бота."""
    with open(os.path.abspath(__file__), encoding="utf-8") as source:
        return sorted(set(EMOJI_RE.findall(source.read())))


# ───────────────────── ИИ (Gemini): лица героев из пака ─────────────────────
GEMINI_MODELS = (os.getenv("GEMINI_MODEL", "").strip() or "gemini-3.8-flash",
                 "gemini-3.7-flash", "gemini-3.5-flash-lite")  # если первой нет — пробуем дальше
GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/{}:generateContent"
AI_BATCH = 8            # картинок в одном запросе
AI_TIMEOUT = 90         # сколько секунд ждём один ответ Gemini
AI_MIN_CONF = 70        # герои, ранги, линии: ниже этой уверенности не назначаем
AI_EMOJI_CONF = 85      # замена обычных эмодзи — строже
AI_MAX_STICKERS = 300   # больше за один раз не смотрим
ai_pending = {}         # ключ -> {"uid": кто запустил, "job": что назначить}


def gemini_key():
    """Ключ Gemini: переменная GEMINI_API_KEY или файл gemini.txt рядом с bot.py."""
    key = os.getenv("GEMINI_API_KEY", "").strip()
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "gemini.txt")
    if not key and os.path.exists(path):
        with open(path, encoding="utf-8-sig") as f:
            key = f.read().strip()
    return key


def ai_prompt(heroes, emojis, count):
    tiers = "; ".join(f"{i} = {name}" for i, name in enumerate(TIERS))
    lanes = "; ".join(f"{i} = {name}" for i, (_, name) in enumerate(LANES))
    return (
        "Ты помогаешь боту по игре Mobile Legends: Bang Bang (MLBB) подобрать premium-эмодзи. "
        f"Дальше идут {count} маленьких картинок (эмодзи-стикеры), перед каждой указан её номер. "
        "Смотри на то, что НАРИСОВАНО, а не на подписи. Для каждой картинки выбери, чему она подходит:\n"
        "1) kind=hero — герой MLBB (лицо или портрет, возможно в аниме-стиле). "
        f"value — имя героя точно из списка: {', '.join(heroes)}.\n"
        f"2) kind=rank — значок ранга. Ранги от низшего к высшему: {tiers}. value — номер.\n"
        f"3) kind=lane — значок игровой линии: {lanes}. value — номер.\n"
        "4) kind=emoji — любая другая картинка, которая по смыслу совпадает с одним из обычных "
        f"эмодзи этого списка: {' '.join(emojis)}. value — один символ из списка.\n"
        "5) kind=none — ничего не подходит или ты не уверен.\n"
        'Ответь только JSON-массивом: [{"n": номер, "kind": "...", "value": "...", "conf": 0-100}]. '
        "conf — твоя уверенность. Не придумывай значений вне списков. "
        "Одно значение может встретиться на нескольких картинках.")


def parse_ai(text, count, canon, emojis):
    """Ответ модели -> {номер картинки: (слот, уверенность)}.
    Слот: ("hero", имя) | ("rank", номер) | ("lane", номер) | ("emoji", символ).
    canon: {имя героя в нижнем регистре: имя}; emojis: допустимые символы."""
    text = re.sub(r"^```(?:json)?|```$", "", (text or "").strip(), flags=re.M).strip()
    try:
        items = json.loads(text)
    except ValueError:
        return {}
    if isinstance(items, dict):
        items = items.get("items") or items.get("results") or [items]
    found = {}
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict):
            continue
        try:
            number, conf = int(item.get("n")), float(item.get("conf", 0))
        except (TypeError, ValueError):
            continue
        if not 1 <= number <= count:
            continue
        kind, value = str(item.get("kind") or "").lower(), item.get("value")
        slot = None
        if kind == "hero":
            hero = canon.get(" ".join(str(value or "").lower().split()))
            slot = ("hero", hero) if hero else None
        elif kind in ("rank", "lane"):
            limit = len(TIERS) if kind == "rank" else len(LANES)
            try:
                slot = (kind, int(value)) if 0 <= int(value) < limit else None
            except (TypeError, ValueError):
                slot = None
        elif kind == "emoji":
            char = str(value or "").replace("\ufe0f", "").strip()
            slot = ("emoji", char) if char in emojis else None
        if slot:
            found[number] = (slot, conf)
    return found


async def sticker_image(bot, sticker):
    """(mime, байты) для модели: статичные — сам стикер, анимированные — их превью."""
    file_id = sticker.file_id
    if sticker.is_animated or sticker.is_video:
        file_id = sticker.thumbnail.file_id if sticker.thumbnail else None
    if not file_id:
        return None
    try:
        data = (await bot.download(file_id)).read()
    except (TelegramAPIError, OSError, AttributeError):
        return None
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg", data
    if data[:4] == b"\x89PNG":
        return "image/png", data
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp", data
    return None


async def gemini_ask(session, key, parts):
    """Один запрос к Gemini -> текст ответа. 404 — следующая модель, 429/5xx — повтор."""
    body = {"contents": [{"parts": parts}],
            "generationConfig": {"responseMimeType": "application/json"}}
    error = "нет ответа"
    for model in dict.fromkeys(GEMINI_MODELS):
        for attempt in range(4):
            try:
                async with session.post(GEMINI_URL.format(model), json=body,
                                        headers={"x-goog-api-key": key}) as response:
                    data = await response.json(content_type=None)
                    data = data if isinstance(data, dict) else {}
                    if response.status == 200:
                        candidates = data.get("candidates") or []
                        content = (candidates[0].get("content") or {}) if candidates else {}
                        return "".join(p.get("text", "") for p in content.get("parts") or []
                                       if not p.get("thought"))
                    error = (f"{model}: {response.status} "
                             f"{(data.get('error') or {}).get('message', '')}")[:200]
            except asyncio.TimeoutError:
                # Gemini не ответил вовремя (или хостинг не достучался до Google) — пробуем ещё
                error = f"{model}: таймаут, Gemini не ответил за {AI_TIMEOUT} с"
                logging.warning(error)
                await asyncio.sleep(3)
                continue
            if response.status == 404:
                break
            if response.status != 429 and response.status < 500:
                raise RuntimeError(error)
            await asyncio.sleep(6 * (attempt + 1))
    raise RuntimeError(error)


async def ai_recognize(message: Message, stickers, status):
    """Просит Gemini определить, что нарисовано на стикерах.
    -> ({слот: (уверенность, символ, id, пак)}, сколько посмотрела, текст ошибки или None)."""
    key = gemini_key()
    heroes = [h[1] for h in all_heroes()]
    canon = {" ".join(n.lower().split()): n for n in heroes}
    emojis = used_emojis()
    stickers = stickers[:AI_MAX_STICKERS]
    best, seen, error = {}, 0, None
    timeout = aiohttp.ClientTimeout(total=AI_TIMEOUT, connect=15)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        for start in range(0, len(stickers), AI_BATCH):
            chunk = stickers[start:start + AI_BATCH]
            parts, used = [{"text": ai_prompt(heroes, emojis, len(chunk))}], set()
            for number, sticker in enumerate(chunk, 1):
                image = await sticker_image(message.bot, sticker)
                if image:
                    parts += [{"text": f"Картинка {number}:"},
                              {"inlineData": {"mimeType": image[0],
                                              "data": base64.b64encode(image[1]).decode()}}]
                    used.add(number)
            seen += len(chunk)
            if used:
                try:
                    answer = parse_ai(await gemini_ask(session, key, parts), len(chunk),
                                      canon, set(emojis))
                except (RuntimeError, aiohttp.ClientError, asyncio.TimeoutError) as exc:
                    error = str(exc) or type(exc).__name__
                    break
                for number, (slot, conf) in answer.items():
                    sticker = chunk[number - 1]
                    need = AI_EMOJI_CONF if slot[0] == "emoji" else AI_MIN_CONF
                    if number in used and conf >= need and (slot not in best or conf > best[slot][0]):
                        best[slot] = (conf, sticker.emoji or "🦸", sticker.custom_emoji_id,
                                      getattr(sticker, "set_name", None) or "ai")
            try:
                await status.edit_text(card("🤖 Смотрю пак", f"Просмотрено: <b>{seen}</b> из "
                                            f"<b>{len(stickers)}</b> · нашла подходящих: <b>{len(best)}</b>"))
            except TelegramAPIError:
                pass
    return best, seen, error


def ai_job(best, replace):
    """Что из найденного стоит назначить: {группа: {ключ: (символ, id, пак)}}.
    Героям, рангам и линиям не мешаем уже назначенное (без replace);
    обычные эмодзи меняем, если Gemini видит на стикере другое, чем стоит сейчас."""
    faces = {n for (n,) in rows_of("SELECT name FROM heroicon")}
    tiers = {t for (t,) in rows_of("SELECT tier FROM rankemoji")}
    lanes = {l for (l,) in rows_of("SELECT lane FROM laneemoji")}
    table = emoji_table()
    job = {"hero": {}, "rank": {}, "lane": {}, "emoji": {}}
    for (kind, key), (_, char, emoji_id, pack) in best.items():
        taken = {"hero": faces, "rank": tiers, "lane": lanes}.get(kind)
        if kind == "emoji":
            if table.get(key) != emoji_id:
                job["emoji"][key] = (char, emoji_id, pack)
        elif replace or key not in taken:
            job[kind][key] = (char, emoji_id, pack)
    return job


def ai_lines(job, table):
    """Строки предпросмотра по группам: [(заголовок, [строки])]."""
    groups = []
    if job["hero"]:
        groups.append(("🦸 Лица героев", [f"{custom(c, i)} {escape(h)}"
                                         for h, (c, i, _) in sorted(job["hero"].items())]))
    if job["rank"]:
        groups.append(("🏅 Значки рангов", [f"{custom(c, i)} {escape(TIERS[t])}"
                                           for t, (c, i, _) in sorted(job["rank"].items())]))
    if job["lane"]:
        groups.append(("🗺 Значки линий", [f"{custom(c, i)} {escape(LANES[l][1])}"
                                          for l, (c, i, _) in sorted(job["lane"].items())]))
    if job["emoji"]:
        rows = []
        for char, (c, i, _) in sorted(job["emoji"].items()):
            old = custom(char, table[char]) if char in table else escape(char)
            rows.append(f"{old} → {custom(c, i)}")
        groups.append(("🎨 Обычные эмодзи (было → станет)", rows))
    return groups


async def ai_fit(message: Message, stickers, replace):
    """После /loadpack: ИИ смотрит на картинки и предлагает, что куда поставить."""
    if not gemini_key():
        return await say(message, "🤖 ИИ не подключён",
                         "Чтобы эмодзи раскладывались сами, положи ключ Gemini в переменную "
                         "<code>GEMINI_API_KEY</code> (или в файл <code>gemini.txt</code> рядом с bot.py).",
                         "Загрузка без ИИ: /loadpack ссылка noai")
    status = await message.reply(card("🤖 Смотрю пак", "Разбираю картинки, это займёт пару минут…"))
    best, seen, error = await ai_recognize(message, stickers, status)
    job = ai_job(best, replace)
    total = sum(len(group) for group in job.values())
    note = f"\n⚠️ Остановилась из-за ошибки Gemini: {escape(error)}" if error else ""
    if not total:
        return await say(message, "🤖 Менять нечего",
                         f"Просмотрено стикеров: <b>{seen}</b>. Всё, что я узнала, уже стоит на месте "
                         f"или я не уверена.{note}", "Лица вручную: /herofaces")
    for title, lines in ai_lines(job, emoji_table()):
        for start in range(0, len(lines), 30):
            head = f"<b>{title} · {len(lines)}</b>\n" if start == 0 else ""
            await message.answer(f"{head}<blockquote expandable>"
                                 f"{chr(10).join(lines[start:start + 30])}</blockquote>")
    key = f"{message.chat.id}_{status.message_id}"
    while len(ai_pending) >= 20:
        ai_pending.pop(next(iter(ai_pending)))
    ai_pending[key] = {"uid": message.from_user.id, "job": job}
    await message.answer(
        card("Применить?", f"Изменений: <b>{total}</b>: героев {len(job['hero'])}, рангов "
             f"{len(job['rank'])}, линий {len(job['lane'])}, эмодзи {len(job['emoji'])}.{note}",
             "Ошибки потом можно поправить: /heroicon, /setrank, /setlane, /setemoji"),
        reply_markup=buttons([("✅ Применить", f"aifaces:yes:{key}"),
                              ("❌ Отмена", f"aifaces:no:{key}")]))


@group.callback_query(F.data.startswith("aifaces:"))
async def ai_fit_buttons(call: CallbackQuery):
    _, answer, key = call.data.split(":", 2)
    pending = ai_pending.get(key)
    if not pending:
        return await call.answer("Список устарел, запусти /loadpack заново", show_alert=True)
    if call.from_user.id != pending["uid"]:
        return await call.answer("Решает тот, кто запустил загрузку", show_alert=True)
    del ai_pending[key]
    if answer == "yes":
        job = pending["job"]
        with db:
            db.executemany("INSERT OR REPLACE INTO heroicon VALUES(?,?,?)",
                           [(k, c, i) for k, (c, i, _) in job["hero"].items()])
            db.executemany("INSERT OR REPLACE INTO rankemoji VALUES(?,?,?)",
                           [(k, c, i) for k, (c, i, _) in job["rank"].items()])
            db.executemany("INSERT OR REPLACE INTO laneemoji VALUES(?,?,?)",
                           [(k, c, i) for k, (c, i, _) in job["lane"].items()])
            db.executemany("INSERT OR REPLACE INTO emoji(char, id, src) VALUES(?,?,?)",
                           [(k, i, pack) for k, (_, i, pack) in job["emoji"].items()])
        text = card("✅ Применено", f"Героев: <b>{len(job['hero'])}</b> · рангов: "
                    f"<b>{len(job['rank'])}</b> · линий: <b>{len(job['lane'])}</b> · "
                    f"эмодзи: <b>{len(job['emoji'])}</b>", "Проверить: /faces, /ranks, /emojis")
    else:
        text = card("❌ Отменено", "Ничего не менялось.")
    await call.message.edit_text(text)
    await call.answer()


async def fetch_pack(message: Message, name):
    try:
        pack = await message.bot.get_sticker_set(name=name)
    except TelegramAPIError:
        return None, f"❌ {escape(name)}: не найден"
    stickers = [s for s in pack.stickers if getattr(s, "custom_emoji_id", None)]
    if not stickers:
        return None, f"⚠️ {escape(name)}: это не пак эмодзи"
    return (getattr(pack, "title", None) or name, stickers), None


@group.message(Command("loadpack"))
async def load_pack(message: Message, command: CommandObject):
    """Любой пак по ссылке: его эмодзи встают вместо обычных, которые использует бот."""
    if not await require(message, "can_promote_members"):
        return
    flags = {w.lower() for w in (command.args or "").split()}
    replace, every = bool(flags & {"replace", "заменить"}), bool(flags & {"all", "все", "всё"})
    no_ai = bool(flags & {"noai", "безии"}) or {"без", "ии"} <= flags
    names = pack_names(command.args) or PACKS
    wanted = None if every else set(used_emojis())
    report, loaded = [], []
    for name in names[:5]:
        found, error = await fetch_pack(message, name)
        if error:
            report.append(error)
            continue
        title, stickers = found
        loaded += stickers
        added = 0
        for sticker in stickers:
            char = (sticker.emoji or "").replace("️", "")
            if char and (wanted is None or char in wanted):
                added += execute(
                    f"INSERT OR {'REPLACE' if replace else 'IGNORE'} INTO emoji(char, id, src) "
                    "VALUES(?,?,?)", char, sticker.custom_emoji_id, name)
        run("INSERT OR REPLACE INTO packs VALUES(?,?,?,?,?)",
            name, title, len(stickers), added, time.time())
        report.append(f"✅ {escape(title)}: {len(stickers)} эмодзи, подошло {added}")
    used, table = used_emojis(), emoji_table()
    await say(message, "📦 Паки загружены", "\n".join(report),
              f"Покрыто эмодзи бота: {sum(c in table for c in used)} из {len(used)}. "
              "Выбрать вручную: /pack ссылка")
    if loaded and not no_ai:
        await ai_fit(message, loaded, replace)


@group.message(Command("pack"))
async def show_pack(message: Message, command: CommandObject):
    """Показывает пак с номерами; номера работают в /setrank, /setlane, /herofaces и др."""
    if not await require(message, "can_promote_members", True):
        return
    names = pack_names(command.args)
    if not names:
        return await say(message, "📦 Пак эмодзи",
                         "<code>/pack https://t.me/addemoji/Имя</code>",
                         "Покажу эмодзи с номерами. Загруженные: /packs")
    found, error = await fetch_pack(message, names[0])
    if error:
        return await say(message, "📦 Пак", error)
    title, stickers = found
    chat = message.chat.id
    with db:
        db.execute("DELETE FROM packview WHERE chat=?", (chat,))
        db.executemany("INSERT INTO packview VALUES(?,?,?,?,?)", [
            (chat, i, s.emoji or "⭐", s.custom_emoji_id, names[0])
            for i, s in enumerate(stickers, 1)])
    for start in range(0, len(stickers), 30):
        chunk, lines = stickers[start:start + 30], []
        for row in range(0, len(chunk), 6):
            lines.append("  ".join(
                f"<b>{start + row + j + 1}</b>{custom(s.emoji or '⭐', s.custom_emoji_id)}"
                for j, s in enumerate(chunk[row:row + 6])))
        head = f"<b>📦 {escape(title)}</b> · {len(stickers)}\n" if start == 0 else ""
        await message.answer(f"{head}<blockquote>{chr(10).join(lines)}</blockquote>")
    await say(message, "✅ Пак открыт", "Теперь используй номера:\n"
              "<code>/setrank 1-10</code>\n<code>/setlane 11 12 13 14 15</code>\n"
              "<code>/herofaces Aamon 20-60</code>\n<code>/setemoji 🏆 7</code>")


@group.message(Command("packs", "unloadpack"))
async def packs(message: Message, command: CommandObject):
    if not await require(message, "can_promote_members"):
        return
    if command.command == "unloadpack":
        for name in pack_names(command.args):
            run("DELETE FROM emoji WHERE src=?", name)
            run("DELETE FROM packs WHERE name=?", name)
        return await say(message, "🧽 Готово", "Замены из этого пака убраны. Список: /packs")
    rows = rows_of("SELECT name, title, total, used FROM packs ORDER BY ts DESC")
    body = "\n".join(f"📦 <b>{escape(t)}</b> (<code>{escape(n)}</code>) — {total} эмодзи, "
                     f"замен: {used}" for n, t, total, used in rows)
    await say(message, "📦 Загруженные паки", body or "Пока нет. /loadpack ссылка",
              "Убрать: /unloadpack Имя")


@group.message(Command("emojis"))
async def emoji_status(message: Message):
    if not await require(message, "can_promote_members"):
        return
    table = emoji_table()
    missing = " ".join(c for c in used_emojis() if c not in table)
    await message.reply(f"<b>🎨 Без premium-замены</b>\n<blockquote><code>{missing or '—'}</code>"
                        "</blockquote>\n<i>Заменить: /setemoji 🏆 12 (номер из /pack)</i>")


@group.message(Command("setemoji", "delemoji"))
async def set_emoji(message: Message, command: CommandObject):
    """Замена обычного эмодзи на premium: premium-эмодзи в сообщении или «🏆 12» из пака."""
    if not await require(message, "can_promote_members"):
        return
    if command.command == "delemoji":
        chars = [c.replace("️", "") for c in EMOJI_RE.findall(command.args or "")]
        if chars:
            for char in chars:
                run("DELETE FROM emoji WHERE char=?", char)
            return await say(message, "🧽 Сброшено", f"Убрано замен: {len(chars)}.")
        run("DELETE FROM emoji")
        return await say(message, "🧽 Сброшено", "Снова обычные эмодзи.")
    saved, entities = 0, custom_emojis(message)
    for char, emoji_id in entities:
        run("INSERT OR REPLACE INTO emoji(char, id) VALUES(?,?)", char.replace("️", ""), emoji_id)
        saved += 1
    if not entities:  # «🏆 12 💰 15» или «🏆=12»
        view, queue = pack_view(message.chat.id), []
        for word in clean_args(message).replace("=", " ").split():
            if word.isdigit():
                if queue and int(word) in view:
                    run("INSERT OR REPLACE INTO emoji(char, id) VALUES(?,?)",
                        queue.pop(0), view[int(word)][1])
                    saved += 1
            else:
                queue += [c.replace("️", "") for c in EMOJI_RE.findall(word)]
    if not saved:
        return await say(message, "❓ Не вижу premium-эмодзи",
                         "Напиши /setemoji и добавь premium-эмодзи в то же сообщение, "
                         "или номер из пака: <code>/setemoji 🏆 12</code>")
    await say(message, "✅ Сохранено", f"Замен: <b>{saved}</b>. Проверь: /help")


# ───────────────────────── Команды без слэша ─────────────────────────
# фраза: (функция, имя команды). Срабатывают только на сообщение целиком.
PHRASES = {
    "ап рейт": (start_match, "ranked"), "апрейт": (start_match, "ranked"),
    "ап ранг": (start_match, "ranked"), "классика": (start_match, "classic"),
    "бравл": (start_match, "brawl"), "мой ранг": (my_rank, "rank"),
    "топ арены": (ml_top, None), "матчи": (match_history, None), "герои": (hero_list, None),
    "ранги": (all_ranks, None), "бонус": (bonus, None), "работать": (work, None),
    "на работу": (work, None), "баланс": (balance, None), "профиль": (profile, "card"),
    "карточка": (profile, "card"), "магазин": (shop, None), "вакансии": (jobs, "jobs"),
    "богачи": (rich, None), "топ чата": (top, None), "правила": (rules, None),
    "меню": (start, None), "кубик": (dice, "dice"), "дартс": (dice, "dart"),
    "орел или решка": (coin, None), "викторина": (quiz, None), "угадайка": (guess, None),
    "кто админ": (staff, None), "репорт": (report, None),
}
# слово + числа: «слоты 50»
WITH_NUMBER = {
    "слоты": (casino, "slots"), "монетка": (casino, "flip"), "рулетка": (casino, "roulette"),
    "ставка кубик": (casino, "cube"), "дуэль": (duel, "duel"), "перевод": (pay, "pay"),
    "подарить": (gift, "gift"),
}
COLORS = {"красное": "red", "черное": "black", "зеленое": "green"}
# только админам и модераторам, только ответом на сообщение
MOD_WORDS = {
    "бан": (ban_mute, "ban"), "мут": (ban_mute, "mute"), "кик": (kick, "kick"),
    "варн": (warn, "warn"), "разбан": (unban_unmute, "unban"),
    "размут": (unban_unmute, "unmute"), "снять варн": (unwarn, "unwarn"),
}


def parse_phrase(text):
    """-> (функция, имя команды, аргументы, это модерация) или None."""
    head, _, reason = text.strip().partition("\n")  # причина — со второй строки
    head = " ".join(head.lower().replace("ё", "е").split())
    for word, (func, name) in MOD_WORDS.items():
        rest = head[len(word):].strip()
        # «бан его за это» не должно банить: после слова допустим только срок
        if head == word or (head.startswith(word + " ") and parse_duration(rest)):
            return func, name, f"{rest} {reason}".strip() or None, True
    if reason:
        return None
    if head in PHRASES:
        func, name = PHRASES[head]
        return func, name, None, False
    for word, (func, name) in WITH_NUMBER.items():
        if head.startswith(word + " "):
            args = [COLORS.get(a, a) for a in head[len(word):].split()]
            if args[0].isdigit() and all(a.isdigit() or a in COLORS.values() for a in args):
                return func, name, " ".join(args), False
    return None


@group.message(F.text, lambda m: parse_phrase(m.text) is not None)
async def phrase(message: Message):
    func, name, args, moderation = parse_phrase(message.text)
    if moderation and not (message.reply_to_message and await is_staff(message)):
        return
    if name is None:
        return await func(message)
    await func(message, CommandObject(command=name, args=args))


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
        ("work", "Поработать"), ("ranked", "Рейтинговый матч"), ("rank", "Профиль бойца"), ("mltop", "Топ арены"), ("bonus", "Бонус дня"), ("shop", "Подарки"),
        ("top", "Топ активных"), ("report", "Позвать админов"))])
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
