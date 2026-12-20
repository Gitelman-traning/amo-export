#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Публикация отчётов в Telegram.
Замена n8n-воркфлоу «публикация отчет в ТГ» (AnNwBhY4WYl1n1NO).

Читает включённые строки tg_reports. Перед отправкой сверяет обе выгрузки
и подставляет общий результат первой линии так же, как утренняя рассылка.

DRY_RUN=1 — ничего не отправляет, только печатает, что отправил бы (для проверки).
"""

import os
import sys
import time

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
import hashlib
import requests
from combined_reports import combine, RANGES, NotReady
from google.oauth2.service_account import Credentials
from googleapiclient.discovery import build

# ============================================================
#  НАСТРОЙКИ
# ============================================================

SPREADSHEET_ID = os.environ.get("SPREADSHEET_ID", "").strip() or "1GyCp56dqcAMykbNUjU64gd40ZYZ4aNXgVsjCfcBTFzk"
TELEGRAM_MAX_LENGTH = 3800            # макс. длина одной части сообщения

# ---- Секреты / режим ----
GOOGLE_SA_JSON = os.environ.get("GOOGLE_SERVICE_ACCOUNT_JSON", "").strip()
TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
DRY_RUN = os.environ.get("DRY_RUN", "").strip().lower() in ("1", "true", "yes")
# Пауза перед чтением: даём таблице пересчитать формулы после выгрузки amoCRM.
# Отчёт запускается сразу после выгрузки, а формулам нужно время. По умолчанию 4 мин.
START_DELAY = int(os.environ.get("REPORT_START_DELAY", "240"))


def split_message(text, max_len=TELEGRAM_MAX_LENGTH):
    """Режет текст по строкам так, чтобы каждая часть была <= max_len."""
    lines = str(text or "").split("\n")
    chunks, current = [], ""
    for line in lines:
        nxt = f"{current}\n{line}" if current else line
        if len(nxt) > max_len:
            if current:
                chunks.append(current)
            current = line
        else:
            current = nxt
    if current:
        chunks.append(current)
    return chunks


def read_reports(day, timeout=0):
    info = __import__('json').loads(GOOGLE_SA_JSON)
    creds = Credentials.from_service_account_info(
        info, scopes=['https://www.googleapis.com/auth/spreadsheets.readonly'])
    values = build('sheets', 'v4', credentials=creds, cache_discovery=False).spreadsheets().values()
    deadline = time.monotonic() + timeout
    while True:
        resp = values.batchGet(spreadsheetId=SPREADSHEET_ID, ranges=RANGES,
                               valueRenderOption="UNFORMATTED_VALUE",
                               dateTimeRenderOption="SERIAL_NUMBER").execute(num_retries=2)
        try:
            return combine(day, [item.get("values", []) for item in resp["valueRanges"]])
        except NotReady as error:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise
            print(error, flush=True)
            time.sleep(min(45, remaining))


def send_telegram(chat_id, text):
    r = requests.post(
        f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage",
        json={"chat_id": chat_id, "text": text, "disable_web_page_preview": True},
        timeout=30,
    )
    if r.status_code != 200:
        print(f"  Telegram не отправлен в {chat_id} ({r.status_code}): {r.text[:200]}")
        return False
    return True


def main():
    if not GOOGLE_SA_JSON:
        print("ОШИБКА: нет GOOGLE_SERVICE_ACCOUNT_JSON")
        sys.exit(1)
    if not DRY_RUN and not TELEGRAM_BOT_TOKEN:
        print("ОШИБКА: нет TELEGRAM_BOT_TOKEN (или включите DRY_RUN=1)")
        sys.exit(1)

    # Не публикуем отчёт из таблицы прошлого месяца (если забыли переключить SPREADSHEET_ID)
    ref = datetime.now(ZoneInfo("Europe/Moscow")) - timedelta(days=1)
    if not DRY_RUN:
        import month_guard

        def _tg(text):
            if TELEGRAM_BOT_TOKEN:
                chat = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
                if chat:
                    send_telegram(chat, text)

        month_guard.guard_or_exit("Публикация отчётов", SPREADSHEET_ID, ref, GOOGLE_SA_JSON, _tg)

    if START_DELAY and not DRY_RUN:
        print(f"Жду {START_DELAY}с, чтобы таблица пересчитала формулы после выгрузки...")
        time.sleep(START_DELAY)

    rows = read_reports(ref.date(), timeout=0 if DRY_RUN else 30*60)
    print(f"Включённых отчётов: {len(rows)}" + (" [DRY_RUN — без отправки]" if DRY_RUN else ""))

    sent = 0
    for row in rows:
        chat_id = str(row.get("chat_id") or "").strip()
        text = str(row.get("message_text") or "").strip()
        key = row.get("report_key") or ""
        if not chat_id or not text:
            continue
        chunks = split_message(text)
        for i, chunk in enumerate(chunks):
            body = f"{chunk}\n\n{i + 1}/{len(chunks)}" if len(chunks) > 1 else chunk
            if DRY_RUN:
                print(f"  [{key}] часть {i + 1}/{len(chunks)}, {len(body)} симв., {hashlib.sha256(body.encode()).hexdigest()[:16]}")
            else:
                if send_telegram(chat_id, body):
                    sent += 1
    print(f"ГОТОВО. {'Проверено (dry-run)' if DRY_RUN else 'Отправлено сообщений: ' + str(sent)}.")


if __name__ == "__main__":
    main()
