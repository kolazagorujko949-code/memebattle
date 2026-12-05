# -*- coding: utf-8 -*-
"""
🎭 Мем-Батл — гра для групових чатів Telegram (aiogram 3.x)

Встановлення:   pip install "aiogram>=3.7"
Запуск:         python meme_battle_bot.py
Токен:          підстав у змінну TOKEN нижче АБО задай змінну оточення BOT_TOKEN.

Як це працює:
  /start (приват)  — вітання і правила
  /play  (група)   — лобі з кнопками «Приєднатися» / «Вийти» / «Почати гру»
  /top   (група)   — таблиця лідерів цього чату
  /cancel (група)  — скасувати  (організатор або адміністратор чату)
"""
from __future__ import annotations

import asyncio
import html
import logging
import os
import random
import sqlite3
import time
from contextlib import closing
from dataclasses import dataclass, field

from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ChatType, ParseMode
from aiogram.exceptions import (
    TelegramAPIError,
    TelegramBadRequest,
    TelegramForbiddenError,
)
from aiogram.filters import Command, CommandStart
from aiogram.types import BotCommand, CallbackQuery, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder

# ============================== НАЛАШТУВАННЯ ==============================

TOKEN = os.getenv("BOT_TOKEN", "9229736786:AAGN03VoTIEgqyRw0VHr626iZFvVYctLFog")  # <-- підстав свій токен від @BotFather

MIN_PLAYERS = 3          # мінімум гравців для старту
MAX_PLAYERS = 15         # максимум гравців у грі
LOBBY_GRACE_SECONDS = 20 # після набору мінімуму чекаємо стільки секунд, щоб могли долучитись інші
LOBBY_TIMEOUT = 300      # якщо за 5 хвилин не набралось людей — лобі закривається
WRITE_SECONDS = 60       # час на придумування підписів
VOTE_SECONDS = 60        # час на голосування
MAX_CAPTION_LEN = 200    # максимальна довжина підпису
WIN_BONUS = 3            # бонусні бали переможцю (плюс 1 бал за кожен отриманий голос)
USE_PHOTOS = False       # True — замість ситуацій надсилати випадкові фото з picsum.photos
                         # (якщо фото не завантажиться — бот автоматично візьме текстову ситуацію)
DB_PATH = "meme_battle.db"

# Абсурдні ситуації, до яких гравці придумують підписи
SITUATIONS = [
    "Кіт у костюмі юриста серйозно заперечує проти штрафу за паркування.",
    "Дідусь на електросамокаті обганяє маршрутку і махає всім рукою.",
    "Чоловік у лісі веде перемовини з білкою про оренду дупла.",
    "Пінгвін стоїть у черзі на пошті з великою посилкою.",
    "Бабця на концерті важкого металу тримає табличку «Я прийшла по доньку».",
    "Собака сидить за кермом, а господар нервово дивиться у навігатор.",
    "Ніндзя помилково прийшов на співбесіду і мовчки дивиться на HR.",
    "Коала обіймає банкомат, який видав не всю суму.",
    "Офісний працівник у понеділок о 9:01 дивиться на свою каву.",
    "Качка в капелюсі тихо стоїть посеред торгового центру.",
    "Двоє голубів ділять останній шматок піци на лавці.",
    "Хом'як на співбесіді розповідає, що його найбільша слабкість — насіння.",
    "Робот-пилосос застряг під диваном і дивиться вам прямо в душу.",
    "Лисиця в рожевому халаті робить маску для обличчя у дзеркало.",
    "Мужик у спортзалі з банкою огірків замість гантелі.",
    "Корова на даху авто фотографується для паспорта.",
    "Дитина в костюмі динозавра вирішує серйозне питання з охоронцем.",
    "Кіт, який щойно скинув чашку зі столу і дивиться вам в очі.",
    "Чайка забрала в туриста все морозиво і не збирається вибачатись.",
    "Бобер у касці будівельника проводить планерку.",
    "Таксист-ведмідь питає: «Вам з музикою чи з розмовами про життя?»",
    "Вчителька знайшла у класі кабана, який «просто зайшов на урок».",
    "Лебідь зі спокійним обличчям блокує вхід у супермаркет.",
    "Хлопець на побаченні дістає з кишені пачку чипсів і ділиться — наполовину.",
    "Мавпа в окулярах підписує важливий договір, не читаючи.",
]

# ============================== БАЗА ДАНИХ (SQLite) ==============================
# Усі виклики БД виконуються в окремому потоці (asyncio.to_thread), щоб не блокувати бота.


def db_init() -> None:
    """Створює таблицю лідерів, якщо її ще немає."""
    with closing(sqlite3.connect(DB_PATH, timeout=10)) as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS scores (
                chat_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                name    TEXT    NOT NULL,
                points  INTEGER NOT NULL DEFAULT 0,
                wins    INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (chat_id, user_id)
            )
            """
        )
        conn.commit()


def db_add_points(chat_id: int, rows: list[tuple[int, str, int, int]]) -> None:
    """rows: список (user_id, ім'я, бали, перемоги). Додає значення до наявних."""
    with closing(sqlite3.connect(DB_PATH, timeout=10)) as conn:
        conn.executemany(
            """
            INSERT INTO scores (chat_id, user_id, name, points, wins)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(chat_id, user_id) DO UPDATE SET
                name   = excluded.name,
                points = scores.points + excluded.points,
                wins   = scores.wins + excluded.wins
            """,
            [(chat_id, uid, name, pts, wins) for uid, name, pts, wins in rows],
        )
        conn.commit()


def db_top(chat_id: int, limit: int) -> list[tuple[str, int, int]]:
    """Повертає топ гравців чату: (ім'я, бали, перемоги)."""
    with closing(sqlite3.connect(DB_PATH, timeout=10)) as conn:
        cur = conn.execute(
            "SELECT name, points, wins FROM scores WHERE chat_id = ? "
            "ORDER BY points DESC, wins DESC LIMIT ?",
            (chat_id, limit),
        )
        return cur.fetchall()


# ============================== ДОПОМІЖНІ ФУНКЦІЇ ==============================


def esc(text: str) -> str:
    """Екранує текст для HTML-розмітки Telegram."""
    return html.escape(text, quote=False)


def mention(user_id: int, name: str) -> str:
    """Клікабельна згадка користувача."""
    return f'<a href="tg://user?id={user_id}">{esc(name)}</a>'


def plural(n: int, one: str, few: str, many: str) -> str:
    """Українська множина: 1 голос, 2 голоси, 5 голосів."""
    n10, n100 = n % 10, n % 100
    if n10 == 1 and n100 != 11:
        return one
    if 2 <= n10 <= 4 and not 12 <= n100 <= 14:
        return few
    return many


async def format_leaderboard(chat_id: int, limit: int = 10) -> str:
    """Формує текст таблиці лідерів чату."""
    rows = await asyncio.to_thread(db_top, chat_id, limit)
    if not rows:
        return "📊 <b>Таблиця лідерів</b>\n\nПоки що порожньо. Зіграйте першу гру: /play"
    medals = ["🥇", "🥈", "🥉"]
    lines = ["📊 <b>Таблиця лідерів</b>", ""]
    for i, (name, points, wins) in enumerate(rows):
        place = medals[i] if i < 3 else f"{i + 1}."
        lines.append(f"{place} {esc(name)} — {points} {plural(points, 'бал', 'бали', 'балів')} (🏆 {wins})")
    return "\n".join(lines)


# ============================== СТАН ГРИ ==============================


@dataclass
class Game:
    bot: Bot
    chat_id: int
    chat_title: str
    host_id: int
    host_name: str
    players: dict[int, str] = field(default_factory=dict)      # user_id -> ім'я
    state: str = "lobby"  # lobby -> starting -> writing -> voting -> finished
    lobby_message_id: int | None = None
    start_event: asyncio.Event = field(default_factory=asyncio.Event)
    grace_task: asyncio.Task | None = None
    task: asyncio.Task | None = None
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    cancel_reason: str = ""
    situation: str = ""
    photo_url: str | None = None
    captions: dict[int, str] = field(default_factory=dict)     # user_id -> підпис
    options: list[tuple[int, str]] = field(default_factory=list)  # (user_id, підпис) у випадковому порядку
    votes: dict[int, int] = field(default_factory=dict)        # голосуючий -> індекс варіанта
    voting_message_id: int | None = None
    rendered_votes: int = -1


games: dict[int, Game] = {}      # chat_id -> активна гра
user_game: dict[int, int] = {}   # user_id -> chat_id гри, у якій він бере участь
BOT_USERNAME = ""

router = Router()
GROUP_TYPES = {ChatType.GROUP, ChatType.SUPERGROUP}


# ============================== ВІДПРАВКА ПОВІДОМЛЕНЬ ==============================


async def send_dm(bot: Bot, user_id: int, text: str) -> bool:
    """Надсилає особисте повідомлення. False — якщо гравець не відкривав бота або заблокував його."""
    try:
        await bot.send_message(user_id, text)
        return True
    except TelegramAPIError:
        return False


async def safe_send(bot: Bot, chat_id: int, text: str, **kwargs) -> Message | None:
    """Надсилає повідомлення в чат, ігноруючи помилки Telegram."""
    try:
        return await bot.send_message(chat_id, text, **kwargs)
    except TelegramAPIError as e:
        logging.warning("Не вдалося надіслати повідомлення в %s: %s", chat_id, e)
        return None


async def send_task(bot: Bot, chat_id: int, game: Game, header: str, footer: str) -> bool:
    """
    Надсилає завдання (ситуацію або картинку) в чат/приват.
    Якщо фото не завантажилось — автоматично переходить на текстову ситуацію.
    """
    if game.photo_url:
        caption = f"{header}\n\n🖼 <b>Придумай підпис до цієї картинки</b>\n\n{footer}"
        try:
            await bot.send_photo(chat_id, game.photo_url, caption=caption)
            return True
        except TelegramForbiddenError:
            return False
        except TelegramAPIError:
            game.photo_url = None  # фото не спрацювало — далі працюємо з текстом
    text = f"{header}\n\n🎬 <b>Ситуація:</b> {esc(game.situation)}\n\n{footer}"
    try:
        await bot.send_message(chat_id, text)
        return True
    except TelegramAPIError:
        return False


# ============================== ЛОБІ ==============================


def lobby_text(game: Game) -> str:
    names = [f"{i}. {esc(n)}" for i, n in enumerate(game.players.values(), 1)]
    text = (
        "🎭 <b>Мем-Батл — набір гравців</b>\n\n"
        f"Організатор: {esc(game.host_name)}\n"
        f"Гравці ({len(game.players)}/{MAX_PLAYERS}):\n"
        + ("\n".join(names) if names else "—")
        + "\n\n"
    )
    if len(game.players) >= MIN_PLAYERS:
        text += (
            f"✅ Гравців достатньо! Гра стартує автоматично приблизно через {LOBBY_GRACE_SECONDS} с "
            "після набору мінімуму, або організатор може почати зараз кнопкою нижче."
        )
    else:
        need = MIN_PLAYERS - len(game.players)
        text += f"Потрібно щонайменше {MIN_PLAYERS} гравці — ще {need}. Тисни «Приєднатися»!"
    return text


def lobby_keyboard():
    kb = InlineKeyboardBuilder()
    kb.button(text="✅ Приєднатися", callback_data="join")
    kb.button(text="🚪 Вийти", callback_data="leave")
    kb.button(text="▶️ Почати гру", callback_data="start")
    kb.adjust(2, 1)
    return kb.as_markup()


async def refresh_lobby(game: Game) -> None:
    """Оновлює повідомлення лобі (список учасників у реальному часі)."""
    if game.lobby_message_id is None:
        return
    async with game.lock:  # серіалізуємо оновлення, щоб не переплутати порядок
        if game.state != "lobby":
            return
        try:
            await game.bot.edit_message_text(
                lobby_text(game),
                chat_id=game.chat_id,
                message_id=game.lobby_message_id,
                reply_markup=lobby_keyboard(),
            )
        except TelegramBadRequest:
            pass  # «message is not modified» та подібне — ігноруємо
        except TelegramAPIError as e:
            logging.warning("Не вдалося оновити лобі: %s", e)


def begin_game(game: Game) -> None:
    """Переводить гру зі стану лобі в запуск (рівно один раз)."""
    if game.state != "lobby" or len(game.players) < MIN_PLAYERS:
        return
    game.state = "starting"
    game.start_event.set()


async def grace_worker(game: Game) -> None:
    """Після набору мінімуму чекає кілька секунд і автоматично стартує гру."""
    await asyncio.sleep(LOBBY_GRACE_SECONDS)
    begin_game(game)


def maybe_start_grace(game: Game) -> None:
    """Запускає таймер автостарту, коли набралось достатньо гравців."""
    if game.state == "lobby" and len(game.players) >= MIN_PLAYERS and game.grace_task is None:
        game.grace_task = asyncio.create_task(grace_worker(game))


def cleanup(game: Game) -> None:
    """Звільняє всі ресурси гри."""
    if games.get(game.chat_id) is game:
        del games[game.chat_id]
    for uid in list(game.players):
        if user_game.get(uid) == game.chat_id:
            del user_game[uid]
    if game.grace_task and not game.grace_task.done():
        game.grace_task.cancel()


# ============================== ПЕРЕБІГ ГРИ ==============================


async def game_flow(game: Game) -> None:
    """Головний сценарій гри: лобі -> написання підписів -> голосування -> підсумки."""
    try:
        try:
            await asyncio.wait_for(game.start_event.wait(), timeout=LOBBY_TIMEOUT)
        except asyncio.TimeoutError:
            game.state = "finished"
            if game.lobby_message_id:
                try:
                    await game.bot.edit_message_text(
                        "⌛ Лобі закрито: за 5 хвилин не набралось достатньо гравців.",
                        chat_id=game.chat_id,
                        message_id=game.lobby_message_id,
                    )
                except TelegramAPIError:
                    pass
            return
        await run_round(game)
    except asyncio.CancelledError:
        # Гру скасували (/cancel або всі вийшли з лобі)
        game.state = "finished"
        await safe_send(game.bot, game.chat_id, game.cancel_reason or "🛑 Гру скасовано.")
    except Exception:
        logging.exception("Помилка під час гри в чаті %s", game.chat_id)
        game.state = "finished"
        await safe_send(game.bot, game.chat_id, "⚠️ Сталася помилка, гру перервано. Спробуйте ще раз: /play")
    finally:
        cleanup(game)


async def run_round(game: Game) -> None:
    bot = game.bot

    # --- 1. Старт раунду ---
    game.state = "writing"
    game.situation = random.choice(SITUATIONS)
    if USE_PHOTOS:
        game.photo_url = f"https://picsum.photos/seed/{random.randint(1, 10**6)}/800/600"

    if game.lobby_message_id:
        players_list = "\n".join(f"• {esc(n)}" for n in game.players.values())
        try:
            await bot.edit_message_text(
                f"🎭 <b>Мем-Батл — гру розпочато!</b>\n\nУчасники:\n{players_list}",
                chat_id=game.chat_id,
                message_id=game.lobby_message_id,
            )
        except TelegramAPIError:
            pass

    # Спершу показуємо завдання в групі (тут же перевіряється, чи спрацює фото)
    await send_task(
        bot, game.chat_id, game,
        header="🎭 <b>Раунд розпочався!</b>",
        footer=(
            f"✍️ Учасники, перевірте особисті повідомлення від бота — "
            f"у вас <b>{WRITE_SECONDS} с</b>, щоб придумати найсмішніший підпис."
        ),
    )

    # --- 2. Розсилаємо завдання в особисті ---
    async def deliver(uid: int) -> tuple[int, bool]:
        ok = await send_task(
            bot, uid, game,
            header=f"🎭 <b>Мем-Батл</b> (чат: {esc(game.chat_title)})",
            footer=(
                f"✍️ Надішли мені <b>одним повідомленням</b> свій найсмішніший підпис.\n"
                f"⏱ Час: {WRITE_SECONDS} с. Можна надіслати кілька разів — зарахується останній."
            ),
        )
        return uid, ok

    results = await asyncio.gather(*(deliver(uid) for uid in list(game.players)))
    for uid, ok in results:
        if not ok:
            name = game.players.pop(uid, "гравець")
            if user_game.get(uid) == game.chat_id:
                del user_game[uid]
            await safe_send(bot, game.chat_id, f"⚠️ Не вдалося написати гравцю {esc(name)} — його виключено з раунду.")
    if len(game.players) < 2:
        await safe_send(bot, game.chat_id, "😕 Замало гравців для раунду. Спробуйте ще раз: /play")
        game.state = "finished"
        return

    # --- 3. Час на підписи (з нагадуванням за 15 с до кінця) ---
    if WRITE_SECONDS > 20:
        await asyncio.sleep(WRITE_SECONDS - 15)
        for uid in list(game.players):
            if uid not in game.captions:
                await send_dm(bot, uid, "⏳ Лишилось 15 секунд! Надішли свій підпис.")
        await asyncio.sleep(15)
    else:
        await asyncio.sleep(WRITE_SECONDS)

    # --- 4. Закриваємо збір підписів і готуємо голосування ---
    game.state = "voting"
    for uid in list(game.players):
        await send_dm(bot, uid, "⏰ Час вийшов! Голосування — у груповому чаті.")

    if len(game.captions) < 2:
        await safe_send(
            bot, game.chat_id,
            "😕 Надіслано менше двох підписів — голосувати нема за що. Спробуйте ще раз: /play",
        )
        game.state = "finished"
        return

    game.options = list(game.captions.items())
    random.shuffle(game.options)  # випадковий порядок, щоб номер не видавав автора

    msg = await safe_send(bot, game.chat_id, voting_text(game), reply_markup=voting_keyboard(game))
    if msg is None:
        game.state = "finished"
        return
    game.voting_message_id = msg.message_id
    game.rendered_votes = 0

    # --- 5. Час на голосування ---
    await asyncio.sleep(VOTE_SECONDS)
    game.state = "finished"  # голосування закрито
    try:
        await bot.edit_message_reply_markup(
            chat_id=game.chat_id, message_id=game.voting_message_id, reply_markup=None
        )
    except TelegramAPIError:
        pass

    # --- 6. Підрахунок і оголошення переможця ---
    await announce_results(game)


def voting_text(game: Game) -> str:
    body = "🖼 Картинка — вище." if game.photo_url else f"🎬 <b>Ситуація:</b> {esc(game.situation)}"
    lines = [
        "🗳 <b>Голосування!</b>",
        "",
        body,
        "",
        "<b>Підписи:</b>",
    ]
    for i, (_, caption) in enumerate(game.options, 1):
        lines.append(f"<b>{i}.</b> {esc(caption)}")
    lines += [
        "",
        f"Натисни номер найсмішнішого підпису. За свій голосувати не можна. "
        f"Голосують лише учасники гри. Є <b>{VOTE_SECONDS} с</b> (голос можна змінити).",
        f"Проголосувало: {len(game.votes)}/{len(game.players)}",
    ]
    return "\n".join(lines)


def voting_keyboard(game: Game):
    kb = InlineKeyboardBuilder()
    for i in range(len(game.options)):
        kb.button(text=str(i + 1), callback_data=f"vote:{i}")
    kb.adjust(5)
    return kb.as_markup()


async def announce_results(game: Game) -> None:
    options = game.options
    counts = [0] * len(options)
    for idx in game.votes.values():
        counts[idx] += 1
    max_votes = max(counts) if counts else 0

    order = sorted(range(len(options)), key=lambda i: counts[i], reverse=True)
    lines = ["🏁 <b>Голосування завершено!</b>", "", "<b>Результати (автори розкриті):</b>"]
    for i in order:
        uid, caption = options[i]
        lines.append(
            f"<b>№{i + 1}</b> — {esc(game.players.get(uid, 'гравець'))}: «{esc(caption)}» — "
            f"{counts[i]} {plural(counts[i], 'голос', 'голоси', 'голосів')}"
        )
    lines.append("")

    if max_votes == 0:
        lines.append("😅 Ніхто не проголосував — переможця немає, бали не нараховано.")
    else:
        winners = [i for i in range(len(options)) if counts[i] == max_votes]
        db_rows: list[tuple[int, str, int, int]] = []
        for i, (uid, _) in enumerate(options):
            points = counts[i] + (WIN_BONUS if i in winners else 0)
            if points > 0:
                db_rows.append((uid, game.players.get(uid, "гравець"), points, 1 if i in winners else 0))
        await asyncio.to_thread(db_add_points, game.chat_id, db_rows)

        if len(winners) == 1:
            uid, caption = options[winners[0]]
            lines.append(f"🏆 <b>Переможець:</b> {mention(uid, game.players.get(uid, 'гравець'))} із підписом «{esc(caption)}»!")
        else:
            who = ", ".join(mention(options[i][0], game.players.get(options[i][0], "гравець")) for i in winners)
            lines.append(f"🏆 <b>Нічия! Переможці:</b> {who}")
        lines.append(
            f"💰 Бали: +1 за кожен голос, переможцю ще +{WIN_BONUS}."
        )

    lines.append("")
    lines.append(await format_leaderboard(game.chat_id, limit=5))
    lines.append("")
    lines.append("Ще раунд? Пишіть /play 🎉")
    await safe_send(game.bot, game.chat_id, "\n".join(lines))


# ============================== ХЕНДЛЕРИ: ПРИВАТНІ ПОВІДОМЛЕННЯ ==============================


@router.message(CommandStart(), F.chat.type == ChatType.PRIVATE)
async def cmd_start_private(message: Message) -> None:
    name = esc(message.from_user.first_name or "друже")
    await message.answer(
        f"👋 Привіт, {name}! Я бот для гри <b>«Мем-Батл»</b> 🎭\n\n"
        "<b>Правила:</b>\n"
        f"1️⃣ Додай мене в груповий чат і напиши там /play — з'явиться лобі.\n"
        f"2️⃣ Натискайте «Приєднатися». Потрібно мінімум {MIN_PLAYERS} гравці. "
        "Гра стартує автоматично, або організатор натисне «Почати гру».\n"
        f"3️⃣ Я надішлю кожному в особисті абсурдну ситуацію (або картинку). "
        f"У тебе <b>{WRITE_SECONDS} с</b>, щоб придумати найсмішніший підпис — просто відповідай мені повідомленням.\n"
        f"4️⃣ Потім у групі з'являться всі підписи <b>анонімно</b> під номерами. "
        f"Голосуй кнопками (за свій підпис голосувати не можна). Є {VOTE_SECONDS} с.\n"
        f"5️⃣ Переможець отримує +{WIN_BONUS} бали, а ще +1 бал за кожен голос.\n\n"
        "📊 Таблиця лідерів чату: /top\n"
        "🛑 Скасувати гру: /cancel (організатор або адмін)\n\n"
        "❗️ <b>Важливо:</b> щоб я міг писати тобі в особисті, ти мав хоч раз натиснути тут Start — "
        "тож ти вже на правильному шляху! Тепер іди в груповий чат 😉"
    )


@router.message(CommandStart(), F.chat.type.in_(GROUP_TYPES))
async def cmd_start_group(message: Message) -> None:
    await message.answer("🎭 Щоб почати гру, напиши /play. Правила — у мене в особистих: /start")


@router.message(F.chat.type == ChatType.PRIVATE, F.text, ~F.text.startswith("/"))
async def on_private_text(message: Message) -> None:
    """Приймає підписи від гравців у приваті."""
    uid = message.from_user.id
    chat_id = user_game.get(uid)
    game = games.get(chat_id) if chat_id is not None else None

    if game is None:
        await message.answer("Зараз ти не береш участі в грі. Напиши /play у груповому чаті, щоб почати 🎭")
        return
    if game.state != "writing":
        if game.state in ("lobby", "starting"):
            await message.answer("⏳ Гра ще не почалась — зачекай на завдання.")
        else:
            await message.answer("⏰ Час на підписи вже вийшов.")
        return

    caption = message.text.strip()[:MAX_CAPTION_LEN]
    if not caption:
        return
    game.captions[uid] = caption
    await message.answer("✅ Підпис прийнято! Можеш надіслати інший — зарахується останній.")


# ============================== ХЕНДЛЕРИ: ГРУПА ==============================


@router.message(Command("play"), F.chat.type.in_(GROUP_TYPES))
async def cmd_play(message: Message) -> None:
    chat_id = message.chat.id
    user = message.from_user
    bot = message.bot

    if chat_id in games:
        await message.reply("⚠️ У цьому чаті вже є активна гра. Приєднуйтесь або скасуйте її командою /cancel.")
        return
    if user.id in user_game:
        await message.reply("⚠️ Ти вже береш участь в іншій грі.")
        return

    # Організатор теж гравець — перевіряємо, що бот може йому писати
    ok = await send_dm(bot, user.id, "✅ Ти організуєш гру «Мем-Батл»! Чекай на завдання тут, коли гра почнеться.")
    if not ok:
        await message.reply(
            f"👋 {esc(user.full_name)}, спершу відкрий мене в особистих і натисни Start: "
            f"@{BOT_USERNAME} — і повтори /play.\n"
            f"(Інакше я не зможу надіслати тобі завдання.)"
        )
        return

    game = Game(
        bot=bot,
        chat_id=chat_id,
        chat_title=message.chat.title or "група",
        host_id=user.id,
        host_name=user.full_name,
    )
    game.players[user.id] = user.full_name
    games[chat_id] = game
    user_game[user.id] = chat_id

    msg = await message.answer(lobby_text(game), reply_markup=lobby_keyboard())
    game.lobby_message_id = msg.message_id
    game.task = asyncio.create_task(game_flow(game))


@router.callback_query(F.data == "join")
async def on_join(cb: CallbackQuery) -> None:
    if cb.message is None:
        await cb.answer()
        return
    game = games.get(cb.message.chat.id)
    if game is None or game.state != "lobby":
        await cb.answer("Лобі вже закрито.", show_alert=True)
        return

    user = cb.from_user
    if user.id in game.players:
        await cb.answer("Ти вже в грі 😉")
        return
    if len(game.players) >= MAX_PLAYERS:
        await cb.answer("Лобі заповнене.", show_alert=True)
        return
    if user.id in user_game:
        await cb.answer("Ти вже береш участь в іншій грі.", show_alert=True)
        return

    # Перевіряємо, що бот зможе написати гравцю в особисті
    ok = await send_dm(cb.bot, user.id, f"✅ Ти в грі «Мем-Батл» (чат: {esc(game.chat_title)})! Чекай на завдання тут.")
    if not ok:
        await cb.answer(
            f"Спершу відкрий @{BOT_USERNAME} в особистих і натисни Start, потім знову тисни «Приєднатися».",
            show_alert=True,
        )
        return

    async with game.lock:
        # Повторна перевірка: поки чекали відповідь Telegram, стан міг змінитись
        if game.state != "lobby" or user.id in game.players or len(game.players) >= MAX_PLAYERS:
            await cb.answer("Не вдалося приєднатися — лобі змінилось.", show_alert=True)
            return
        game.players[user.id] = user.full_name
        user_game[user.id] = game.chat_id

    await cb.answer("Ти в грі! 🎉")
    maybe_start_grace(game)
    await refresh_lobby(game)


@router.callback_query(F.data == "leave")
async def on_leave(cb: CallbackQuery) -> None:
    if cb.message is None:
        await cb.answer()
        return
    game = games.get(cb.message.chat.id)
    if game is None or game.state != "lobby":
        await cb.answer("Лобі вже закрито.", show_alert=True)
        return
    user = cb.from_user
    if user.id not in game.players:
        await cb.answer("Тебе немає в списку.")
        return

    async with game.lock:
        game.players.pop(user.id, None)
        if user_game.get(user.id) == game.chat_id:
            del user_game[user.id]

    await cb.answer("Ти вийшов з лобі.")

    # Якщо всі вийшли — скасовуємо гру
    if not game.players:
        game.cancel_reason = "🛑 Усі гравці вийшли — лобі закрито."
        if game.task:
            game.task.cancel()
        return
    # Якщо гравців стало менше мінімуму — зупиняємо автостарт
    if len(game.players) < MIN_PLAYERS and game.grace_task:
        game.grace_task.cancel()
        game.grace_task = None
    await refresh_lobby(game)


@router.callback_query(F.data == "start")
async def on_start_button(cb: CallbackQuery) -> None:
    if cb.message is None:
        await cb.answer()
        return
    game = games.get(cb.message.chat.id)
    if game is None or game.state != "lobby":
        await cb.answer("Лобі вже закрито.", show_alert=True)
        return
    if cb.from_user.id != game.host_id:
        await cb.answer("Почати гру може лише організатор.", show_alert=True)
        return
    if len(game.players) < MIN_PLAYERS:
        await cb.answer(f"Потрібно щонайменше {MIN_PLAYERS} гравці (зараз {len(game.players)}).", show_alert=True)
        return
    begin_game(game)
    await cb.answer("Поїхали! 🚀")


@router.callback_query(F.data.startswith("vote:"))
async def on_vote(cb: CallbackQuery) -> None:
    if cb.message is None:
        await cb.answer()
        return
    game = games.get(cb.message.chat.id)
    if game is None or game.state != "voting" or cb.message.message_id != game.voting_message_id:
        await cb.answer("Голосування вже закрито.", show_alert=True)
        return

    user = cb.from_user
    if user.id not in game.players:
        await cb.answer("Голосують лише учасники гри.", show_alert=True)
        return

    try:
        idx = int(cb.data.split(":", 1)[1])
        author_id, _ = game.options[idx]
    except (ValueError, IndexError):
        await cb.answer("Невірний варіант.", show_alert=True)
        return

    if author_id == user.id:
        await cb.answer("За свій підпис голосувати не можна 😄", show_alert=True)
        return

    game.votes[user.id] = idx
    await cb.answer(f"Твій голос за №{idx + 1} зараховано (можна змінити).")

    # Оновлюємо лічильник проголосувавших, лише якщо він змінився
    if len(game.votes) != game.rendered_votes:
        game.rendered_votes = len(game.votes)
        try:
            await cb.bot.edit_message_text(
                voting_text(game),
                chat_id=game.chat_id,
                message_id=game.voting_message_id,
                reply_markup=voting_keyboard(game),
            )
        except TelegramAPIError:
            pass


@router.message(Command("top"), F.chat.type.in_(GROUP_TYPES))
async def cmd_top(message: Message) -> None:
    await message.answer(await format_leaderboard(message.chat.id, limit=10))


@router.message(Command("top"), F.chat.type == ChatType.PRIVATE)
async def cmd_top_private(message: Message) -> None:
    await message.answer("📊 Таблиця лідерів окрема для кожного групового чату — напиши /top у групі.")


@router.message(Command("play"), F.chat.type == ChatType.PRIVATE)
async def cmd_play_private(message: Message) -> None:
    await message.answer("🎭 Гру можна запустити лише в груповому чаті. Додай мене в групу і напиши там /play.")


@router.message(Command("cancel"), F.chat.type.in_(GROUP_TYPES))
async def cmd_cancel(message: Message) -> None:
    game = games.get(message.chat.id)
    if game is None:
        await message.reply("Активної гри немає.")
        return

    user_id = message.from_user.id
    allowed = user_id == game.host_id
    if not allowed:
        try:
            member = await message.bot.get_chat_member(message.chat.id, user_id)
            allowed = member.status in ("administrator", "creator")
        except TelegramAPIError:
            allowed = False
    if not allowed:
        await message.reply("Скасувати гру може лише організатор або адміністратор чату.")
        return

    game.cancel_reason = "🛑 Гру скасовано."
    if game.task:
        game.task.cancel()


# ============================== ЗАПУСК ==============================


async def main() -> None:
    global BOT_USERNAME
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    if not TOKEN or "ВАШ_TOKEN" in TOKEN:
        raise SystemExit("❌ Вкажи токен бота у змінній TOKEN (або у змінній оточення BOT_TOKEN).")

    await asyncio.to_thread(db_init)

    bot = Bot(token=TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    BOT_USERNAME = (await bot.get_me()).username or ""

    dp = Dispatcher()
    dp.include_router(router)

    await bot.set_my_commands(
        [
            BotCommand(command="start", description="Правила гри"),
            BotCommand(command="play", description="Створити лобі гри (у групі)"),
            BotCommand(command="top", description="Таблиця лідерів чату"),
            BotCommand(command="cancel", description="Скасувати гру"),
        ]
    )

    logging.info("Бот @%s запущено", BOT_USERNAME)
    await bot.delete_webhook(drop_pending_updates=True)
    await dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types())


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except (KeyboardInterrupt, SystemExit):
        pass