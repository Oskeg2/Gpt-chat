import os
import secrets
import sqlite3
import random
import logging
from pathlib import Path

from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup, BotCommand
from telegram.ext import (
    Application, CommandHandler, CallbackQueryHandler,
    MessageHandler, ContextTypes, filters,
)

TOKEN = os.getenv("BOT_TOKEN", "").strip()
DB_PATH = os.getenv("DB_PATH", "/var/data/secret_santa.sqlite3")
log = logging.getLogger("secret_santa")
rng = random.SystemRandom()


def db():
    Path(DB_PATH).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def init_db():
    with db() as c:
        c.executescript("""
        CREATE TABLE IF NOT EXISTS rooms (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            code TEXT NOT NULL UNIQUE,
            host_id INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'open',
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE IF NOT EXISTS participants (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            room_id INTEGER NOT NULL REFERENCES rooms(id) ON DELETE CASCADE,
            user_id INTEGER NOT NULL,
            name TEXT NOT NULL,
            UNIQUE(room_id, user_id)
        );
        CREATE TABLE IF NOT EXISTS pending (
            user_id INTEGER PRIMARY KEY,
            room_code TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS assignments (
            room_id INTEGER NOT NULL REFERENCES rooms(id) ON DELETE CASCADE,
            giver_id INTEGER NOT NULL,
            receiver_id INTEGER NOT NULL,
            PRIMARY KEY(room_id, giver_id)
        );
        """)


def room_by_code(code):
    with db() as c:
        return c.execute("SELECT * FROM rooms WHERE code=?", (code,)).fetchone()


def room_by_id(room_id):
    with db() as c:
        return c.execute("SELECT * FROM rooms WHERE id=?", (room_id,)).fetchone()


def participant_count(room_id):
    with db() as c:
        return c.execute("SELECT COUNT(*) n FROM participants WHERE room_id=?", (room_id,)).fetchone()["n"]


def keyboard(room_id):
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("👥 Участники", callback_data=f"list:{room_id}")],
        [InlineKeyboardButton("🎲 Запустить жеребьёвку", callback_data=f"draw:{room_id}")],
        [InlineKeyboardButton("🔒 Закрыть набор", callback_data=f"close:{room_id}")],
    ])


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if context.args and context.args[0].startswith("join_"):
        code = context.args[0][5:]
        room = room_by_code(code)
        if not room or room["status"] != "open":
            await update.message.reply_text("Эта ссылка недействительна или набор уже закрыт.")
            return
        with db() as c:
            c.execute("INSERT OR REPLACE INTO pending(user_id, room_code) VALUES(?,?)", (user.id, code))
        await update.message.reply_text(
            "🎄 Ты почти в игре «Тайный Санта»!\n\nНапиши своё имя и фамилию (или имя, по которому тебя узнают в классе)."
        )
        return
    await update.message.reply_text(
        "🎅 Привет! Я бот «Тайный Санта».\n\n"
        "Создай комнату командой /new, отправь приглашение одноклассникам, "
        "а когда все присоединятся — запусти жеребьёвку.\n\n"
        "Если ты участник, открой ссылку-приглашение и нажми Start.\n"
        "Команда /my покажет твоего получателя после жеребьёвки."
    )


async def new_room(update: Update, context: ContextTypes.DEFAULT_TYPE):
    code = secrets.token_urlsafe(6).replace("-", "A").replace("_", "B")[:8]
    with db() as c:
        c.execute("INSERT INTO rooms(code, host_id) VALUES(?,?)", (code, update.effective_user.id))
        room_id = c.execute("SELECT id FROM rooms WHERE code=?", (code,)).fetchone()["id"]
    me = await context.bot.get_me()
    link = f"https://t.me/{me.username}?start=join_{code}"
    await update.message.reply_text(
        f"🎄 Комната Тайного Санты создана!\n\n"
        f"Ссылка для класса:\n{link}\n\n"
        f"Участников: 0\n\n"
        "Отправь ссылку в классный чат. Когда все зайдут, открой управление ниже.",
        reply_markup=keyboard(room_id),
        disable_web_page_preview=True,
    )


async def receive_name(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    name = " ".join((update.message.text or "").split()).strip()
    with db() as c:
        pending = c.execute("SELECT room_code FROM pending WHERE user_id=?", (user.id,)).fetchone()
    if not pending:
        await update.message.reply_text("Чтобы вступить в игру, сначала открой ссылку-приглашение от организатора.")
        return
    if len(name) < 2 or len(name) > 40:
        await update.message.reply_text("Имя должно быть от 2 до 40 символов. Попробуй ещё раз.")
        return
    room = room_by_code(pending["room_code"])
    if not room or room["status"] != "open":
        with db() as c:
            c.execute("DELETE FROM pending WHERE user_id=?", (user.id,))
        await update.message.reply_text("Набор в эту комнату уже закрыт.")
        return
    with db() as c:
        duplicate = c.execute(
            "SELECT 1 FROM participants WHERE room_id=? AND lower(name)=lower(?) AND user_id<>?",
            (room["id"], name, user.id),
        ).fetchone()
        if duplicate:
            await update.message.reply_text("Такое имя уже есть в списке. Добавь фамилию, чтобы вас различать.")
            return
        c.execute(
            "INSERT INTO participants(room_id,user_id,name) VALUES(?,?,?) "
            "ON CONFLICT(room_id,user_id) DO UPDATE SET name=excluded.name",
            (room["id"], user.id, name),
        )
        c.execute("DELETE FROM pending WHERE user_id=?", (user.id,))
        count = c.execute("SELECT COUNT(*) n FROM participants WHERE room_id=?", (room["id"],)).fetchone()["n"]
    await update.message.reply_text(
        f"✅ Готово, {name}! Ты участвуешь.\n"
        f"Сейчас в комнате {count} участник(ов).\n\n"
        "Когда организатор запустит жеребьёвку, я пришлю тебе результат сюда. "
        "Не удаляй этот чат с ботом."
    )
    try:
        await context.bot.send_message(
            room["host_id"],
            f"➕ {name} присоединился(ась). Всего участников: {count}.",
        )
    except Exception:
        log.info("Could not notify room host %s", room["host_id"])


async def my_result(update: Update, context: ContextTypes.DEFAULT_TYPE):
    with db() as c:
        rows = c.execute(
            "SELECT r.id, r.status, p.name, target.name AS target_name "
            "FROM participants p JOIN rooms r ON r.id=p.room_id "
            "LEFT JOIN assignments a ON a.room_id=r.id AND a.giver_id=p.user_id "
            "LEFT JOIN participants target ON target.room_id=a.room_id AND target.user_id=a.receiver_id "
            "WHERE p.user_id=? ORDER BY r.id DESC",
            (update.effective_user.id,),
        ).fetchall()
    result = [row for row in rows if row["target_name"]]
    if not result:
        await update.message.reply_text("Пока для тебя нет результата. Дождись, пока организатор проведёт жеребьёвку.")
        return
    latest = result[0]
    await update.message.reply_text(f"🎁 Ты даришь подарок: {latest['target_name']}!\n\nТсс… это секрет 🤫")


async def room_action(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    action, room_id_text = q.data.split(":", 1)
    room_id = int(room_id_text)
    room = room_by_id(room_id)
    if not room or room["host_id"] != q.from_user.id:
        await q.message.reply_text("Управлять этой комнатой может только её организатор.")
        return
    if action == "list":
        with db() as c:
            people = c.execute(
                "SELECT name FROM participants WHERE room_id=? ORDER BY id", (room_id,)
            ).fetchall()
        names = "\n".join(f"• {p['name']}" for p in people) or "Пока никого нет."
        await q.message.reply_text(f"👥 Участники ({len(people)}):\n{names}")
        return
    if action == "close":
        if room["status"] != "open":
            await q.message.reply_text("Набор уже закрыт.")
            return
        with db() as c:
            c.execute("UPDATE rooms SET status='closed' WHERE id=?", (room_id,))
        await q.message.reply_text("🔒 Набор закрыт. Теперь можно запускать жеребьёвку.")
        return
    if action == "draw":
        if room["status"] == "drawn":
            await q.message.reply_text("Жеребьёвка уже проведена. Повторно перемешать пары нельзя.")
            return
        with db() as c:
            people = c.execute(
                "SELECT user_id,name FROM participants WHERE room_id=? ORDER BY id", (room_id,)
            ).fetchall()
        if len(people) < 2:
            await q.message.reply_text("Нужно хотя бы 2 участника.")
            return
        receivers = list(people)
        # A derangement: nobody is assigned to themselves.
        for _ in range(10000):
            rng.shuffle(receivers)
            if all(p["user_id"] != receivers[i]["user_id"] for i, p in enumerate(people)):
                break
        else:
            await q.message.reply_text("Не получилось перемешать пары. Попробуй ещё раз.")
            return
        with db() as c:
            c.execute("DELETE FROM assignments WHERE room_id=?", (room_id,))
            c.executemany(
                "INSERT INTO assignments(room_id,giver_id,receiver_id) VALUES(?,?,?)",
                [(room_id, giver["user_id"], receivers[i]["user_id"]) for i, giver in enumerate(people)],
            )
            c.execute("UPDATE rooms SET status='drawn' WHERE id=?", (room_id,))
        sent = 0
        failed = 0
        for i, giver in enumerate(people):
            try:
                await context.bot.send_message(
                    giver["user_id"],
                    f"🎁 Жеребьёвка состоялась!\n\nТы даришь подарок: {receivers[i]['name']}.\n\n"
                    "Никому не раскрывай свой результат 🤫",
                )
                sent += 1
            except Exception:
                failed += 1
                log.exception("Failed to deliver assignment to user %s", giver["user_id"])
        await q.message.reply_text(
            f"🎉 Жеребьёвка завершена!\nУчастников: {len(people)}\n"
            f"Личные сообщения отправлены: {sent}\n"
            f"Не удалось отправить: {failed}\n\n"
            "Пары скрыты от организатора. Если кто-то не получил сообщение, пусть откроет бота и отправит /my."
        )


async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "/new — создать комнату и получить ссылку\n"
        "/my — посмотреть своего получателя после жеребьёвки\n"
        "/help — помощь\n\n"
        "Организатор управляет комнатой кнопками под сообщением о создании."
    )


async def post_init(app: Application):
    await app.bot.set_my_commands([
        BotCommand("new", "Создать комнату Тайного Санты"),
        BotCommand("my", "Мой результат жеребьёвки"),
        BotCommand("help", "Помощь"),
    ])


def main():
    if not TOKEN:
        raise RuntimeError("Set BOT_TOKEN environment variable")
    logging.basicConfig(
        level=os.getenv("LOG_LEVEL", "INFO"),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    init_db()
    app = Application.builder().token(TOKEN).post_init(post_init).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("new", new_room))
    app.add_handler(CommandHandler("my", my_result))
    app.add_handler(CommandHandler("help", help_command))
    app.add_handler(CallbackQueryHandler(room_action, pattern=r"^(list|draw|close):\d+$"))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, receive_name))
    log.info("Secret Santa bot is starting")
    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
