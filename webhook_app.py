"""
WSGI entry point for PythonAnywhere.
Runs the Telegram bot in webhook mode instead of polling.
"""
import asyncio
import os
import threading

from flask import Flask, request
from telegram import Update

from bot import BOT_TOKEN, init_db, build_application

flask_app = Flask(__name__)

_loop = asyncio.new_event_loop()
asyncio.set_event_loop(_loop)
_lock = threading.Lock()

_ptb = build_application()
_loop.run_until_complete(_ptb.initialize())

init_db()

WEBHOOK_URL = os.environ.get('WEBHOOK_URL', '').rstrip('/')
if WEBHOOK_URL:
    _loop.run_until_complete(_ptb.bot.set_webhook(f"{WEBHOOK_URL}/telegram"))


@flask_app.route('/telegram', methods=['POST'])
def telegram():
    update = Update.de_json(request.get_json(force=True), _ptb.bot)
    with _lock:
        _loop.run_until_complete(_ptb.process_update(update))
    return 'ok', 200


# PythonAnywhere WSGI server looks for this name
application = flask_app
