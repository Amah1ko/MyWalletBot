import logging
import sqlite3
import requests
from datetime import datetime, date
from calendar import monthrange
from dateutil.relativedelta import relativedelta
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup, ReplyKeyboardMarkup
from telegram.ext import (
    Application, CommandHandler, MessageHandler, CallbackQueryHandler,
    ConversationHandler, filters, ContextTypes
)
import os
from config import BOT_TOKEN, EXCHANGE_API_KEY

DB_PATH = os.path.join(os.environ.get("DATA_DIR", "."), "expenses.db")

logging.basicConfig(format='%(asctime)s - %(name)s - %(levelname)s - %(message)s', level=logging.INFO)
logger = logging.getLogger(__name__)

# Conversation states
(MAIN_MENU, ADD_EXPENSE_TYPE, ADD_EXPENSE_NAME, ADD_EXPENSE_AMOUNT, ADD_EXPENSE_CURRENCY,
 SET_LIMIT, STATS_PERIOD, CUSTOM_PERIOD_START, CUSTOM_PERIOD_END, DELETE_MENU) = range(10)

POCKET_MONEY = 'Карманные расходы'

CURRENCY_NAMES = {
    'KZT': 'Тенге 🇰🇿', 'KGS': 'Сом 🇰🇬', 'RUB': 'Рубль 🇷🇺',
    'USD': 'Доллар 🇺🇸', 'EUR': 'Евро 🇪🇺', 'UZS': 'Сум 🇺🇿',
    'TRY': 'Лира 🇹🇷', 'CNY': 'Юань 🇨🇳'
}


# ─── DATABASE ────────────────────────────────────────────────────────────────

def init_db():
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute('''CREATE TABLE IF NOT EXISTS expenses (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL,
        category TEXT NOT NULL,
        amount_kzt REAL NOT NULL,
        original_amount REAL NOT NULL,
        original_currency TEXT NOT NULL,
        date TEXT NOT NULL,
        created_at TEXT NOT NULL
    )''')
    c.execute('''CREATE TABLE IF NOT EXISTS limits (
        user_id INTEGER PRIMARY KEY,
        month TEXT NOT NULL,
        limit_amount REAL NOT NULL,
        warned_80 INTEGER DEFAULT 0,
        warned_100 INTEGER DEFAULT 0
    )''')
    conn.commit()
    conn.close()


def get_db():
    return sqlite3.connect(DB_PATH)


# ─── CURRENCY CONVERSION ─────────────────────────────────────────────────────

def convert_to_kzt(amount: float, currency: str) -> float:
    if currency == 'KZT':
        return amount
    try:
        url = f"https://api.exchangerate-api.com/v4/latest/{currency}"
        r = requests.get(url, timeout=5)
        data = r.json()
        rate = data['rates']['KZT']
        return round(amount * rate, 2)
    except Exception as e:
        logger.error(f"Currency conversion error: {e}")
        fallback = {
            'KGS': 13.5, 'RUB': 5.2, 'USD': 460, 'EUR': 500,
            'UZS': 0.037, 'TRY': 14.5, 'CNY': 63
        }
        return round(amount * fallback.get(currency, 1), 2)


# ─── LIMIT HELPERS ───────────────────────────────────────────────────────────

def get_current_limit(user_id: int):
    month = date.today().strftime('%Y-%m')
    conn = get_db()
    c = conn.cursor()
    c.execute('SELECT limit_amount, warned_80, warned_100 FROM limits WHERE user_id=? AND month=?',
              (user_id, month))
    row = c.fetchone()
    conn.close()
    return row


def get_month_total(user_id: int, month: str = None, category: str = None) -> float:
    if not month:
        month = date.today().strftime('%Y-%m')
    conn = get_db()
    c = conn.cursor()
    if category:
        c.execute("SELECT SUM(amount_kzt) FROM expenses WHERE user_id=? AND date LIKE ? AND category=?",
                  (user_id, f'{month}%', category))
    else:
        c.execute("SELECT SUM(amount_kzt) FROM expenses WHERE user_id=? AND date LIKE ?",
                  (user_id, f'{month}%'))
    total = c.fetchone()[0] or 0.0
    conn.close()
    return total


async def check_limit_warnings(user_id: int, context: ContextTypes.DEFAULT_TYPE):
    limit_row = get_current_limit(user_id)
    if not limit_row:
        return
    limit, warned_80, warned_100 = limit_row
    total = get_month_total(user_id, category=POCKET_MONEY)
    percent = (total / limit) * 100
    month = date.today().strftime('%Y-%m')

    conn = get_db()
    c = conn.cursor()

    if percent >= 100 and not warned_100:
        await context.bot.send_message(
            user_id,
            f"🚨 *ЛИМИТ КАРМАННЫХ РАСХОДОВ ДОСТИГНУТ!*\n\n"
            f"Ты потратил *{total:,.0f} ₸* из *{limit:,.0f} ₸*\n"
            f"Стоп, хватит тратить карманные деньги! 🛑",
            parse_mode='Markdown'
        )
        c.execute('UPDATE limits SET warned_100=1 WHERE user_id=? AND month=?', (user_id, month))

    elif percent >= 80 and not warned_80:
        remaining = limit - total
        await context.bot.send_message(
            user_id,
            f"⚠️ *Внимание! 80% лимита карманных расходов использовано*\n\n"
            f"Потрачено: *{total:,.0f} ₸* из *{limit:,.0f} ₸*\n"
            f"Осталось: *{remaining:,.0f} ₸*",
            parse_mode='Markdown'
        )
        c.execute('UPDATE limits SET warned_80=1 WHERE user_id=? AND month=?', (user_id, month))

    conn.commit()
    conn.close()


# ─── KEYBOARDS ───────────────────────────────────────────────────────────────

def main_menu_keyboard():
    return ReplyKeyboardMarkup([
        ['💸 Добавить расход'],
        ['📊 Статистика', '📋 Последние расходы'],
        ['🎯 Установить лимит', '💰 Текущий лимит'],
        ['🗑 Удалить расход'],
    ], resize_keyboard=True)


def expense_type_keyboard():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton('💵 Карманные расходы', callback_data='type_pocket')],
        [InlineKeyboardButton('✏️ Ввести своё название', callback_data='type_custom')],
    ])


def currency_keyboard():
    buttons = [
        [InlineKeyboardButton('🇰🇿 Тенге (KZT)', callback_data='cur_KZT'),
         InlineKeyboardButton('🇰🇬 Сом (KGS)', callback_data='cur_KGS')],
        [InlineKeyboardButton('🇷🇺 Рубль (RUB)', callback_data='cur_RUB'),
         InlineKeyboardButton('🇺🇸 Доллар (USD)', callback_data='cur_USD')],
        [InlineKeyboardButton('🇪🇺 Евро (EUR)', callback_data='cur_EUR'),
         InlineKeyboardButton('🇺🇿 Сум (UZS)', callback_data='cur_UZS')],
        [InlineKeyboardButton('🇹🇷 Лира (TRY)', callback_data='cur_TRY'),
         InlineKeyboardButton('🇨🇳 Юань (CNY)', callback_data='cur_CNY')],
    ]
    return InlineKeyboardMarkup(buttons)


def stats_period_keyboard():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton('📅 Этот месяц', callback_data='period_this_month')],
        [InlineKeyboardButton('📅 Прошлый месяц', callback_data='period_last_month')],
        [InlineKeyboardButton('📅 3 месяца', callback_data='period_3months')],
        [InlineKeyboardButton('📅 6 месяцев', callback_data='period_6months')],
        [InlineKeyboardButton('📅 Этот год', callback_data='period_year')],
        [InlineKeyboardButton('📅 Всё время', callback_data='period_all')],
        [InlineKeyboardButton('🗓 Свой период', callback_data='period_custom')],
    ])


def delete_list_keyboard(user_id: int):
    conn = get_db()
    c = conn.cursor()
    c.execute('''SELECT id, category, amount_kzt, original_amount, original_currency, date
                 FROM expenses WHERE user_id=?
                 ORDER BY created_at DESC LIMIT 10''', (user_id,))
    rows = c.fetchall()
    conn.close()

    if not rows:
        return None, "📋 Расходов нет — нечего удалять."

    buttons = []
    for expense_id, cat, amt_kzt, orig_amt, orig_cur, dt in rows:
        date_fmt = datetime.strptime(dt, '%Y-%m-%d').strftime('%d.%m')
        if orig_cur != 'KZT':
            label = f"❌ {cat} — {amt_kzt:,.0f}₸ ({orig_amt:,.0f} {orig_cur}) {date_fmt}"
        else:
            label = f"❌ {cat} — {amt_kzt:,.0f}₸ — {date_fmt}"
        buttons.append([InlineKeyboardButton(label, callback_data=f'del_{expense_id}')])

    buttons.append([InlineKeyboardButton('🗑 Очистить всё', callback_data='wipe_all')])
    buttons.append([InlineKeyboardButton('◀️ Назад в меню', callback_data='back_to_menu')])
    return InlineKeyboardMarkup(buttons), "🗑 *Выбери расход для удаления:*\n_(последние 10)_"


# ─── STATS HELPERS ───────────────────────────────────────────────────────────

def get_expenses_for_period(user_id: int, start: str, end: str):
    conn = get_db()
    c = conn.cursor()
    c.execute('''SELECT category, SUM(amount_kzt), COUNT(*)
                 FROM expenses
                 WHERE user_id=? AND date >= ? AND date <= ?
                 GROUP BY category ORDER BY SUM(amount_kzt) DESC''',
              (user_id, start, end))
    rows = c.fetchall()
    c.execute('SELECT SUM(amount_kzt) FROM expenses WHERE user_id=? AND date >= ? AND date <= ?',
              (user_id, start, end))
    total = c.fetchone()[0] or 0
    conn.close()
    return rows, total


def format_stats(rows, total, period_label: str) -> str:
    if not rows or total == 0:
        return f"📊 *{period_label}*\n\nРасходов пока нет 🤷"

    text = f"📊 *{period_label}*\n\n"
    text += f"💰 *Итого: {total:,.0f} ₸*\n\n"
    text += "━━━━━━━━━━━━━━━\n"

    for cat, amount, count in rows:
        pct = (amount / total) * 100
        bar = '█' * int(pct / 10) + '░' * (10 - int(pct / 10))
        text += f"\n*{cat}*\n`{bar}` {pct:.0f}%\n{amount:,.0f} ₸ • {count} операций\n"

    return text


# ─── HANDLERS ────────────────────────────────────────────────────────────────

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    await update.message.reply_text(
        f"Привет, *{user.first_name}!* 👋\n\n"
        f"Я помогу тебе следить за расходами 💸\n\n"
        f"Все суммы сохраняются в *тенге (₸)*.\n"
        f"Если потратил в другой валюте — просто выбери её, я сам переведу!\n\n"
        f"Выбери действие 👇",
        parse_mode='Markdown',
        reply_markup=main_menu_keyboard()
    )
    return MAIN_MENU


async def main_menu_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = update.message.text

    if text == '💸 Добавить расход':
        await update.message.reply_text(
            "Выбери тип расхода 👇",
            reply_markup=expense_type_keyboard()
        )
        return ADD_EXPENSE_TYPE

    elif text == '📊 Статистика':
        await update.message.reply_text(
            "За какой период показать статистику?",
            reply_markup=stats_period_keyboard()
        )
        return STATS_PERIOD

    elif text == '📋 Последние расходы':
        await show_recent_expenses(update, context)
        return MAIN_MENU

    elif text == '🎯 Установить лимит':
        month = date.today().strftime('%Y-%m')
        existing = get_current_limit(update.effective_user.id)
        if existing:
            await update.message.reply_text(
                f"⛔ Лимит карманных расходов на *{month}* уже установлен: *{existing[0]:,.0f} ₸*\n\n"
                f"Изменить лимит нельзя до начала следующего месяца.",
                parse_mode='Markdown'
            )
        else:
            await update.message.reply_text(
                f"🎯 Установи лимит *карманных расходов* на *{month}*\n\n"
                f"Напиши сумму в тенге (например: `50000`):\n\n"
                f"⚠️ *Внимание:* лимит нельзя будет изменить до следующего месяца!",
                parse_mode='Markdown'
            )
            return SET_LIMIT

    elif text == '💰 Текущий лимит':
        await show_current_limit(update, context)
        return MAIN_MENU

    elif text == '🗑 Удалить расход':
        keyboard, msg = delete_list_keyboard(update.effective_user.id)
        if keyboard is None:
            await update.message.reply_text(msg)
            return MAIN_MENU
        await update.message.reply_text(msg, parse_mode='Markdown', reply_markup=keyboard)
        return DELETE_MENU

    return MAIN_MENU


async def show_current_limit(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    limit_row = get_current_limit(user_id)
    month = date.today().strftime('%Y-%m')
    total = get_month_total(user_id, category=POCKET_MONEY)

    if not limit_row:
        await update.message.reply_text(
            f"📅 *{month}*\n\nЛимит карманных расходов не установлен.\nНажми *🎯 Установить лимит* чтобы задать.",
            parse_mode='Markdown'
        )
        return

    limit = limit_row[0]
    remaining = limit - total
    percent = min((total / limit) * 100, 100)
    bar_filled = int(percent / 10)
    bar = '🟥' * bar_filled + '⬜' * (10 - bar_filled)
    status = "✅ В норме" if percent < 80 else ("⚠️ Осторожно!" if percent < 100 else "🚨 Превышен!")

    await update.message.reply_text(
        f"💰 *Лимит карманных расходов на {month}*\n\n"
        f"{bar} {percent:.0f}%\n\n"
        f"Лимит: *{limit:,.0f} ₸*\n"
        f"Потрачено: *{total:,.0f} ₸*\n"
        f"Осталось: *{max(remaining, 0):,.0f} ₸*\n\n"
        f"Статус: {status}",
        parse_mode='Markdown'
    )


async def show_recent_expenses(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    conn = get_db()
    c = conn.cursor()
    c.execute('''SELECT category, amount_kzt, original_amount, original_currency, date
                 FROM expenses WHERE user_id=?
                 ORDER BY created_at DESC LIMIT 10''', (user_id,))
    rows = c.fetchall()
    conn.close()

    if not rows:
        await update.message.reply_text("📋 Расходов пока нет. Добавь первый! 💸")
        return

    text = "📋 *Последние 10 расходов:*\n\n"
    for cat, amt_kzt, orig_amt, orig_cur, dt in rows:
        date_fmt = datetime.strptime(dt, '%Y-%m-%d').strftime('%d.%m.%Y')
        if orig_cur != 'KZT':
            text += f"• *{cat}* — {amt_kzt:,.0f} ₸ ({orig_amt:,.0f} {orig_cur}) — {date_fmt}\n"
        else:
            text += f"• *{cat}* — {amt_kzt:,.0f} ₸ — {date_fmt}\n"

    await update.message.reply_text(text, parse_mode='Markdown')


# ─── DELETE FLOW ──────────────────────────────────────────────────────────────

async def delete_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    user_id = query.from_user.id
    data = query.data

    if data == 'back_to_menu':
        await query.edit_message_text("Главное меню 👇")
        return MAIN_MENU

    elif data.startswith('del_'):
        expense_id = int(data.replace('del_', ''))
        conn = get_db()
        c = conn.cursor()
        c.execute('SELECT category, amount_kzt, date FROM expenses WHERE id=? AND user_id=?',
                  (expense_id, user_id))
        row = c.fetchone()
        conn.close()

        if not row:
            await query.edit_message_text("❌ Расход не найден.")
            return DELETE_MENU

        cat, amt_kzt, dt = row
        date_fmt = datetime.strptime(dt, '%Y-%m-%d').strftime('%d.%m.%Y')
        confirm_keyboard = InlineKeyboardMarkup([
            [InlineKeyboardButton('✅ Да, удалить', callback_data=f'confirm_del_{expense_id}'),
             InlineKeyboardButton('❌ Отмена', callback_data='cancel_del')],
        ])
        await query.edit_message_text(
            f"⚠️ Удалить этот расход?\n\n*{cat}* — {amt_kzt:,.0f} ₸ — {date_fmt}",
            parse_mode='Markdown',
            reply_markup=confirm_keyboard
        )
        return DELETE_MENU

    elif data.startswith('confirm_del_'):
        expense_id = int(data.replace('confirm_del_', ''))
        conn = get_db()
        c = conn.cursor()
        c.execute('DELETE FROM expenses WHERE id=? AND user_id=?', (expense_id, user_id))
        conn.commit()
        conn.close()

        keyboard, msg = delete_list_keyboard(user_id)
        if keyboard is None:
            await query.edit_message_text("✅ Удалено! Расходов больше нет.")
            return MAIN_MENU
        await query.edit_message_text(f"✅ Удалено!\n\n{msg}", parse_mode='Markdown', reply_markup=keyboard)
        return DELETE_MENU

    elif data == 'cancel_del':
        keyboard, msg = delete_list_keyboard(user_id)
        await query.edit_message_text(msg, parse_mode='Markdown', reply_markup=keyboard)
        return DELETE_MENU

    elif data == 'wipe_all':
        confirm_keyboard = InlineKeyboardMarkup([
            [InlineKeyboardButton('✅ Да, удалить всё', callback_data='wipe_yes'),
             InlineKeyboardButton('❌ Отмена', callback_data='cancel_del')],
        ])
        await query.edit_message_text(
            "⚠️ *Удалить ВСЕ расходы?*\n\nЭто действие нельзя отменить!",
            parse_mode='Markdown',
            reply_markup=confirm_keyboard
        )
        return DELETE_MENU

    elif data == 'wipe_yes':
        conn = get_db()
        c = conn.cursor()
        c.execute('DELETE FROM expenses WHERE user_id=?', (user_id,))
        conn.commit()
        conn.close()
        await query.edit_message_text("✅ Все расходы удалены.\n\nГлавное меню 👇")
        return MAIN_MENU

    return DELETE_MENU


# ─── ADD EXPENSE FLOW ─────────────────────────────────────────────────────────

async def expense_type_chosen(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    if query.data == 'type_pocket':
        context.user_data['category'] = POCKET_MONEY
        await query.edit_message_text(
            f"💵 *Карманные расходы*\n\nВведи сумму (только цифры):",
            parse_mode='Markdown'
        )
        return ADD_EXPENSE_AMOUNT

    elif query.data == 'type_custom':
        await query.edit_message_text(
            "✏️ Введи *название* расхода:\n\nНапример: `Кофе`, `Такси`, `Книга`",
            parse_mode='Markdown'
        )
        return ADD_EXPENSE_NAME


async def expense_name_entered(update: Update, context: ContextTypes.DEFAULT_TYPE):
    name = update.message.text.strip()
    if not name:
        await update.message.reply_text("❌ Название не может быть пустым. Попробуй ещё раз:")
        return ADD_EXPENSE_NAME

    context.user_data['category'] = name
    await update.message.reply_text(
        f"📝 Расход: *{name}*\n\nВведи сумму (только цифры):",
        parse_mode='Markdown'
    )
    return ADD_EXPENSE_AMOUNT


async def expense_amount_entered(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = update.message.text.strip().replace(',', '.').replace(' ', '')
    try:
        amount = float(text)
        if amount <= 0:
            raise ValueError
    except ValueError:
        await update.message.reply_text(
            "❌ Введи корректную сумму (например: `1500` или `2500.50`)", parse_mode='Markdown'
        )
        return ADD_EXPENSE_AMOUNT

    context.user_data['amount'] = amount
    await update.message.reply_text(
        f"💵 Сумма: *{amount:,.2f}*\n\nВ какой валюте?",
        parse_mode='Markdown',
        reply_markup=currency_keyboard()
    )
    return ADD_EXPENSE_CURRENCY


async def currency_chosen(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    currency = query.data.replace('cur_', '')
    user_id = query.from_user.id

    amount = context.user_data['amount']
    category = context.user_data['category']
    today = date.today().strftime('%Y-%m-%d')
    now = datetime.now().strftime('%Y-%m-%d %H:%M:%S')

    if currency == 'KZT':
        amount_kzt = amount
        conversion_text = ""
    else:
        await query.edit_message_text("⏳ Конвертирую валюту...")
        amount_kzt = convert_to_kzt(amount, currency)
        conversion_text = f"\n🔄 {amount:,.2f} {currency} → *{amount_kzt:,.0f} ₸*"

    conn = get_db()
    c = conn.cursor()
    c.execute(
        '''INSERT INTO expenses (user_id, category, amount_kzt, original_amount, original_currency, date, created_at)
           VALUES (?, ?, ?, ?, ?, ?, ?)''',
        (user_id, category, amount_kzt, amount, currency, today, now)
    )
    conn.commit()
    conn.close()

    await query.edit_message_text(
        f"✅ *Расход добавлен!*\n\n"
        f"📝 {category}\n"
        f"💰 *{amount_kzt:,.0f} ₸*{conversion_text}\n"
        f"📅 {datetime.now().strftime('%d.%m.%Y')}\n\n"
        f"Используй меню для дальнейших действий 👇",
        parse_mode='Markdown'
    )

    if category == POCKET_MONEY:
        await check_limit_warnings(user_id, context)
    return MAIN_MENU


# ─── LIMIT FLOW ───────────────────────────────────────────────────────────────

async def set_limit_amount(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = update.message.text.strip().replace(',', '.').replace(' ', '')
    try:
        limit = float(text)
        if limit <= 0:
            raise ValueError
    except ValueError:
        await update.message.reply_text("❌ Введи корректную сумму в тенге:", parse_mode='Markdown')
        return SET_LIMIT

    user_id = update.effective_user.id
    month = date.today().strftime('%Y-%m')

    conn = get_db()
    c = conn.cursor()
    c.execute(
        'INSERT OR REPLACE INTO limits (user_id, month, limit_amount, warned_80, warned_100) VALUES (?,?,?,0,0)',
        (user_id, month, limit)
    )
    conn.commit()
    conn.close()

    await update.message.reply_text(
        f"✅ *Лимит установлен!*\n\n"
        f"📅 Месяц: *{month}*\n"
        f"🎯 Лимит карманных расходов: *{limit:,.0f} ₸*\n\n"
        f"Я уведомлю тебя когда карманные расходы достигнут 80% и 100% лимита.",
        parse_mode='Markdown',
        reply_markup=main_menu_keyboard()
    )
    return MAIN_MENU


# ─── STATS FLOW ───────────────────────────────────────────────────────────────

async def stats_period_chosen(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    user_id = query.from_user.id
    data = query.data

    today = date.today()

    if data == 'period_this_month':
        start = today.strftime('%Y-%m-01')
        end = today.strftime('%Y-%m-%d')
        label = f"Этот месяц ({today.strftime('%B %Y')})"

    elif data == 'period_last_month':
        first = today.replace(day=1)
        last_month = first - relativedelta(months=1)
        days = monthrange(last_month.year, last_month.month)[1]
        start = last_month.strftime('%Y-%m-01')
        end = last_month.strftime(f'%Y-%m-{days}')
        label = f"Прошлый месяц ({last_month.strftime('%B %Y')})"

    elif data == 'period_3months':
        start = (today - relativedelta(months=3)).strftime('%Y-%m-%d')
        end = today.strftime('%Y-%m-%d')
        label = "Последние 3 месяца"

    elif data == 'period_6months':
        start = (today - relativedelta(months=6)).strftime('%Y-%m-%d')
        end = today.strftime('%Y-%m-%d')
        label = "Последние 6 месяцев"

    elif data == 'period_year':
        start = today.strftime('%Y-01-01')
        end = today.strftime('%Y-%m-%d')
        label = f"Этот год ({today.year})"

    elif data == 'period_all':
        start = '2000-01-01'
        end = today.strftime('%Y-%m-%d')
        label = "Всё время"

    elif data == 'period_custom':
        await query.edit_message_text(
            "Введи начальную дату в формате *ДД.ММ.ГГГГ*\nНапример: `01.01.2025`",
            parse_mode='Markdown'
        )
        return CUSTOM_PERIOD_START

    else:
        return MAIN_MENU

    rows, total = get_expenses_for_period(user_id, start, end)
    text = format_stats(rows, total, label)
    await query.edit_message_text(text, parse_mode='Markdown')
    return MAIN_MENU


async def custom_period_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = update.message.text.strip()
    try:
        d = datetime.strptime(text, '%d.%m.%Y')
        context.user_data['period_start'] = d.strftime('%Y-%m-%d')
        await update.message.reply_text(
            "Теперь введи конечную дату в формате *ДД.ММ.ГГГГ*\nНапример: `31.01.2025`",
            parse_mode='Markdown'
        )
        return CUSTOM_PERIOD_END
    except ValueError:
        await update.message.reply_text("❌ Неверный формат. Введи дату как `ДД.ММ.ГГГГ`", parse_mode='Markdown')
        return CUSTOM_PERIOD_START


async def custom_period_end(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = update.message.text.strip()
    try:
        d = datetime.strptime(text, '%d.%m.%Y')
        end = d.strftime('%Y-%m-%d')
        start = context.user_data['period_start']
        user_id = update.effective_user.id

        start_fmt = datetime.strptime(start, '%Y-%m-%d').strftime('%d.%m.%Y')
        end_fmt = d.strftime('%d.%m.%Y')
        label = f"{start_fmt} — {end_fmt}"

        rows, total = get_expenses_for_period(user_id, start, end)
        result = format_stats(rows, total, label)
        await update.message.reply_text(result, parse_mode='Markdown', reply_markup=main_menu_keyboard())
        return MAIN_MENU
    except ValueError:
        await update.message.reply_text("❌ Неверный формат. Введи дату как `ДД.ММ.ГГГГ`", parse_mode='Markdown')
        return CUSTOM_PERIOD_END


async def cancel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("Отменено ✅", reply_markup=main_menu_keyboard())
    return MAIN_MENU


# ─── MAIN ─────────────────────────────────────────────────────────────────────

def build_application() -> Application:
    app = Application.builder().token(BOT_TOKEN).build()
    conv = ConversationHandler(
        entry_points=[CommandHandler('start', start), CommandHandler('menu', start)],
        states={
            MAIN_MENU: [MessageHandler(filters.TEXT & ~filters.COMMAND, main_menu_handler)],
            ADD_EXPENSE_TYPE: [CallbackQueryHandler(expense_type_chosen, pattern='^type_')],
            ADD_EXPENSE_NAME: [MessageHandler(filters.TEXT & ~filters.COMMAND, expense_name_entered)],
            ADD_EXPENSE_AMOUNT: [MessageHandler(filters.TEXT & ~filters.COMMAND, expense_amount_entered)],
            ADD_EXPENSE_CURRENCY: [CallbackQueryHandler(currency_chosen, pattern='^cur_')],
            SET_LIMIT: [MessageHandler(filters.TEXT & ~filters.COMMAND, set_limit_amount)],
            STATS_PERIOD: [CallbackQueryHandler(stats_period_chosen, pattern='^period_')],
            CUSTOM_PERIOD_START: [MessageHandler(filters.TEXT & ~filters.COMMAND, custom_period_start)],
            CUSTOM_PERIOD_END: [MessageHandler(filters.TEXT & ~filters.COMMAND, custom_period_end)],
            DELETE_MENU: [CallbackQueryHandler(delete_callback)],
        },
        fallbacks=[CommandHandler('cancel', cancel)],
        allow_reentry=True,
    )
    app.add_handler(conv)
    return app


def main():
    init_db()
    app = build_application()
    logger.info("Бот запущен! 🚀")
    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == '__main__':
    main()
