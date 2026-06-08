from flask import Flask, render_template, request, redirect
import sqlite3
import os
import requests as http
from datetime import datetime, date

app = Flask(__name__)

_data_dir = os.environ.get('DATA_DIR', os.path.dirname(os.path.abspath(__file__)))
DB_PATH = os.path.join(_data_dir, "expenses.db")
POCKET_MONEY = 'Карманные расходы'
CURRENCIES = ['KZT', 'KGS', 'RUB', 'USD', 'EUR', 'UZS', 'TRY', 'CNY']
USER_ID = 0  # fixed id for web app


def get_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    conn = get_db()
    conn.execute('''CREATE TABLE IF NOT EXISTS expenses (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL DEFAULT 0,
        category TEXT NOT NULL,
        amount_kzt REAL NOT NULL,
        original_amount REAL NOT NULL,
        original_currency TEXT NOT NULL,
        date TEXT NOT NULL,
        created_at TEXT NOT NULL
    )''')
    conn.execute('''CREATE TABLE IF NOT EXISTS limits (
        user_id INTEGER PRIMARY KEY,
        month TEXT NOT NULL,
        limit_amount REAL NOT NULL,
        warned_80 INTEGER DEFAULT 0,
        warned_100 INTEGER DEFAULT 0
    )''')
    conn.commit()
    conn.close()


def convert_to_kzt(amount, currency):
    if currency == 'KZT':
        return amount
    try:
        r = http.get(f"https://api.exchangerate-api.com/v4/latest/{currency}", timeout=5)
        rate = r.json()['rates']['KZT']
        return round(amount * rate, 2)
    except Exception:
        fallback = {'KGS': 13.5, 'RUB': 5.2, 'USD': 460, 'EUR': 500,
                    'UZS': 0.037, 'TRY': 14.5, 'CNY': 63}
        return round(amount * fallback.get(currency, 1), 2)


def get_limit():
    month = date.today().strftime('%Y-%m')
    conn = get_db()
    row = conn.execute('SELECT limit_amount FROM limits WHERE user_id=? AND month=?',
                       (USER_ID, month)).fetchone()
    conn.close()
    return row['limit_amount'] if row else None


def get_total(category=None):
    month = date.today().strftime('%Y-%m')
    conn = get_db()
    if category:
        val = conn.execute(
            "SELECT SUM(amount_kzt) FROM expenses WHERE date LIKE ? AND category=?",
            (f'{month}%', category)
        ).fetchone()[0]
    else:
        val = conn.execute(
            "SELECT SUM(amount_kzt) FROM expenses WHERE date LIKE ?",
            (f'{month}%',)
        ).fetchone()[0]
    conn.close()
    return val or 0.0


@app.route('/')
def index():
    month = date.today().strftime('%Y-%m')
    conn = get_db()
    recent = conn.execute(
        'SELECT * FROM expenses ORDER BY created_at DESC LIMIT 50'
    ).fetchall()
    stats = conn.execute(
        '''SELECT category, SUM(amount_kzt) as total, COUNT(*) as cnt
           FROM expenses WHERE date LIKE ?
           GROUP BY category ORDER BY total DESC''',
        (f'{month}%',)
    ).fetchall()
    conn.close()

    total_month = get_total()
    pocket_total = get_total(category=POCKET_MONEY)
    limit_amount = get_limit()
    limit_percent = min(int((pocket_total / limit_amount) * 100), 100) if limit_amount else None

    return render_template('index.html',
        recent=recent,
        stats=stats,
        total_month=total_month,
        pocket_total=pocket_total,
        limit_amount=limit_amount,
        limit_percent=limit_percent,
        currencies=CURRENCIES,
        today=date.today().strftime('%d.%m.%Y'),
        pocket_money=POCKET_MONEY,
    )


@app.route('/add', methods=['POST'])
def add():
    category = request.form.get('category', '').strip()
    currency = request.form.get('currency', 'KZT')
    try:
        amount = float(request.form.get('amount', 0))
    except ValueError:
        return redirect('/')
    if not category or amount <= 0:
        return redirect('/')

    amount_kzt = convert_to_kzt(amount, currency)
    conn = get_db()
    conn.execute(
        'INSERT INTO expenses (user_id, category, amount_kzt, original_amount, original_currency, date, created_at) '
        'VALUES (?,?,?,?,?,?,?)',
        (USER_ID, category, amount_kzt, amount, currency,
         date.today().strftime('%Y-%m-%d'), datetime.now().strftime('%Y-%m-%d %H:%M:%S'))
    )
    conn.commit()
    conn.close()
    return redirect('/')


@app.route('/delete/<int:eid>', methods=['POST'])
def delete(eid):
    conn = get_db()
    conn.execute('DELETE FROM expenses WHERE id=?', (eid,))
    conn.commit()
    conn.close()
    return redirect('/')


@app.route('/delete-all', methods=['POST'])
def delete_all():
    conn = get_db()
    conn.execute('DELETE FROM expenses')
    conn.commit()
    conn.close()
    return redirect('/')


@app.route('/set-limit', methods=['POST'])
def set_limit():
    try:
        limit = float(request.form.get('limit', 0))
    except ValueError:
        return redirect('/')
    if limit <= 0:
        return redirect('/')
    month = date.today().strftime('%Y-%m')
    conn = get_db()
    conn.execute(
        'INSERT OR REPLACE INTO limits (user_id, month, limit_amount, warned_80, warned_100) VALUES (?,?,?,0,0)',
        (USER_ID, month, limit)
    )
    conn.commit()
    conn.close()
    return redirect('/')


@app.route('/remove-limit', methods=['POST'])
def remove_limit():
    month = date.today().strftime('%Y-%m')
    conn = get_db()
    conn.execute('DELETE FROM limits WHERE user_id=? AND month=?', (USER_ID, month))
    conn.commit()
    conn.close()
    return redirect('/')


init_db()

if __name__ == '__main__':
    port = int(os.environ.get('PORT', 5000))
    print("\n✅  MyWallet запущен!")
    print(f"👉  Открой браузер: http://localhost:{port}\n")
    app.run(debug=False, host='0.0.0.0', port=port)
