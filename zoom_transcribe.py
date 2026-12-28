#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Транскрибация записей Zoom → Google Docs, ссылка в лист «дпд».
Замена n8n-воркфлоу «Транскрибация зумов (G/H, по расписанию)» (onAVa33RGViML8Ey).

Ночная очередь:
  1. Читает лист «ZOOM» (заголовки в строке 1931), лист «дпд».
  2. Берёт строки, которых ещё нет в «дпд» с заполненным transcribation.
  3. Для каждой: чистит ссылку Zoom и код доступа (из ссылки, иначе из «Код доступа»).
  4. Apify-задача достаёт аудио записи → скачиваем только аудио → Deepgram (рус.) расшифровывает.
  5. Создаёт Google Doc с текстом, пишет ссылку на док в «дпд» (upsert по ID).

Запуск по расписанию (внешний триггер cron-job.org → GitHub API), 01:20 МСК.

15.10.2026: расшифровка общая с разбором встречи Штаба (shtab/collector/debrief.py). Перед Apify/Deepgram спрашиваем Штаб
(/api/transcript по ID сделки) — если днём запись уже расшифровал разбор, док делаем из готового текста. Свою расшифровку
отдаём в Штаб. Deepgram теперь с разметкой говорящих (diarize) — разбору и ОКК она нужна; в док идёт сплошной текст, как раньше.
"""

import os
import re
import sys
import time
import tempfile
from pathlib import Path
from collections import defaultdict
from urllib.parse import urlsplit, unquote
from zoom_guard import StopGuard, report

import requests
from google.oauth2.service_account import Credentials
from google.oauth2.credentials import Credentials as UserCredentials
from googleapiclient.discovery import build

# ============================================================
#  НАСТРОЙКИ
# ============================================================

MARKETING_SHEET_ID = "1gbj-FGKRnc5Cm4s5_qFfHpx-gHqL3Bn37FQbR8gTpuY"  # таблица «маркетинг»
ZOOM_TAB = "ZOOM"
ZOOM_HEADER_ROW = 1931          # заголовки листа ZOOM в этой строке, данные — ниже
DPD_TAB = "дпд"
DOCS_FOLDER_ID = "1F_SdcscyOKhXUe79Va65m18d9ScfviVj"   # папка Google Drive для доков

APIFY_TASK = "gyglem~my-actor-1-task"
DEEPGRAM_URL = "https://api.deepgram.com/v1/listen?model=nova-3&language=ru&smart_format=true&diarize=true&utterances=true"
SHTAB_URL = (os.environ.get("SHTAB_URL") or "https://shtab-20v.pages.dev").rstrip("/")
SHTAB_TOKEN = os.environ.get("SHTAB_TOKEN", "").strip()
USER_AGENT = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36")

POLL_INTERVAL = 10      # пауза между опросами статуса Apify, сек
MAX_POLLS = 65          # задача на 10 минут плюс запас для получения результата
MAX_PER_RUN = int(os.environ.get("MAX_PER_RUN") or "21")  # максимум записей за прогон (≈2 дневные нормы);
                        # берём НОВЕЙШИЕ по «Дата Диагностика проведена», старый бэклог не грызём.
                        # Можно переопределить через ручной запуск (поле limit) для теста.
ONLY_DEAL = os.environ.get("ONLY_DEAL", "").strip()  # точечная проверка/восстановление, пусто = обычная очередь

# ---- Секреты из окружения ----
APIFY_TOKEN = os.environ.get("APIFY_TOKEN", "").strip()
DEEPGRAM_TOKEN = os.environ.get("DEEPGRAM_TOKEN", "").strip()
GOOGLE_SA_JSON = os.environ.get("GOOGLE_SERVICE_ACCOUNT_JSON", "").strip()
# OAuth реального пользователя (gitelmanteam1) — для СОЗДАНИЯ Google Docs (у сервис-аккаунта нет Drive)
GOOGLE_OAUTH_CLIENT_ID = os.environ.get("GOOGLE_OAUTH_CLIENT_ID", "").strip()
GOOGLE_OAUTH_CLIENT_SECRET = os.environ.get("GOOGLE_OAUTH_CLIENT_SECRET", "").strip()
GOOGLE_OAUTH_REFRESH_TOKEN = os.environ.get("GOOGLE_OAUTH_REFRESH_TOKEN", "").strip()
TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "").strip()

# ============================================================
#  Хелперы
# ============================================================

def deal_id(value):
    text = str(value if value is not None else '').strip()
    return text if re.fullmatch(r'(?:[0-9]+|crmika:[1-9][0-9]*)', text) else ''


def dpd_id_cell(rid):
    # Existing amo lookups use numeric IDs. CRMika IDs and noncanonical IDs stay text.
    if re.fullmatch(r'0|[1-9][0-9]{0,14}', rid):
        return int(rid)
    return rid


def col_letter(idx0):
    """0-based индекс колонки -> буква (0->A)."""
    s, n = '', idx0 + 1
    while n > 0:
        n, r = divmod(n - 1, 26)
        s = chr(65 + r) + s
    return s


def strip_code_prefix(s):
    if s is None:
        return ''
    s = str(s).strip()
    if s.startswith(('=', '+', '-', '@')):
        return s
    s = re.sub(r'^.*?(?:секретн\w*\s*код|код\s*доступа|passcode|password|пароль|код)\s*[:\-–—]?\s*',
              '', s, count=1, flags=re.I)
    s = s.strip()
    if s.startswith(('=', '+', '-', '@')):
        return s
    s = re.sub(r'^[:\-–—\s]+', '', s)
    s = re.sub(r"[)\]'»]+$", '', s)
    return s.strip()


def diag_sort_key(s):
    """Дата вида dd.mm.yy(yy) -> целое yyyymmdd для сортировки (0 если не распарсилось)."""
    m = re.search(r'(\d{1,2})[.\-/](\d{1,2})[.\-/](\d{2,4})', str(s or ''))
    if not m:
        return 0
    d, mo, y = int(m.group(1)), int(m.group(2)), m.group(3)
    y = int('20' + y) if len(y) == 2 else int(y)
    return y * 10000 + mo * 100 + d


def parse_row(zoom_row):
    """Из строки листа ZOOM достаёт shareUrl + passcode (порт JS-ноды)."""
    g = str(zoom_row.get('Ссылка zoom запись') or '').strip()
    h = zoom_row.get('Код доступа')

    m = re.search(r"""https?://(?:[a-z0-9-]+\.)*zoom\.(?:us|com)/[^\s'"<>]+""", g, re.I)
    if not m:
        return None
    if not recording_key(m.group(0)):
        return None
    # The CRM exports the signed URL and a literal code in two separate cells.
    # Do not strip punctuation, a numeric prefix or '=' from an opaque token.
    if deal_id(zoom_row.get('ID')).startswith('crmika:') and m.group(0) == g:
        value = str(h if h is not None else '').strip()
        value = re.sub(r'^(?:секретный код|код доступа(?: к записи)?|код|пароль|(?:access |recording )?passcode|password)\s*[:：]\s*', '', value, count=1, flags=re.I)
        return {'share_url': g, 'passcode': value}
    share_url = re.sub(r"[)\]'».,;]+$", '', m.group(0))

    code_from_g = None
    tail = g[m.end():].strip()
    if tail:
        kw = re.search(r"(?:секретн\w*\s*код|код\s*доступа|passcode|password|пароль|код)\s*[:\-–—]?\s*([^\s\r\n]+)",
                       tail, re.I)
        code_from_g = kw.group(1) if kw else tail.split()[-1]
        if code_from_g and not code_from_g.startswith(('=', '+', '-', '@')):
            code_from_g = re.sub(r"[)\]'»]+$", '', code_from_g)
    if code_from_g and not re.search(r'[A-Za-z0-9]', code_from_g):
        code_from_g = None

    code_from_h = strip_code_prefix(h)
    if code_from_h and not re.search(r'[A-Za-z0-9]', code_from_h):
        code_from_h = ''

    passcode = (code_from_g.strip() if code_from_g else '') or (code_from_h.strip() if code_from_h else '')
    return {'share_url': share_url, 'passcode': passcode}


def send_telegram(text):
    """Telegram must confirm delivery. Never expose the token in exception URLs."""
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        raise RuntimeError('TELEGRAM_NOT_CONFIGURED')
    try:
        res = requests.post(f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage",
                            json={"chat_id": TELEGRAM_CHAT_ID, "text": text, "disable_web_page_preview": True},
                            timeout=30)
        if res.ok and res.json().get('ok') is True:
            return
    except (requests.RequestException, ValueError):
        pass
    raise RuntimeError('TELEGRAM_DELIVERY_FAILED')


def run_url_line():
    server = os.environ.get("GITHUB_SERVER_URL", "")
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    run_id = os.environ.get("GITHUB_RUN_ID", "")
    return f"\nЛог: {server}/{repo}/actions/runs/{run_id}" if (server and repo and run_id) else ""


# ============================================================
#  Apify
# ============================================================

def apify_start(share_url, passcode):
    r = requests.post(f"https://api.apify.com/v2/actor-tasks/{APIFY_TASK}/runs",
                      params={'timeout': 600}, headers={'Authorization': 'Bearer ' + APIFY_TOKEN},
                      json={'shareUrl': share_url, 'passcode': passcode}, timeout=60)
    r.raise_for_status()
    return r.json()['data']['id']


def apify_wait(run_id):
    """Опрашивает статус раз в POLL_INTERVAL. Возвращает финальный статус (SUCCEEDED и т.п.)."""
    for _ in range(MAX_POLLS):
        time.sleep(POLL_INTERVAL)
        r = requests.get(f"https://api.apify.com/v2/actor-runs/{run_id}",
                         headers={'Authorization': 'Bearer ' + APIFY_TOKEN}, timeout=60)
        r.raise_for_status()
        st = r.json()['data']['status']
        if st in ('READY', 'RUNNING', 'TIMING-OUT'):
            continue
        return st
    return 'TIMEOUT'


def apify_result(run_id):
    r = requests.get(f"https://api.apify.com/v2/actor-runs/{run_id}/dataset/items",
                     headers={'Authorization': 'Bearer ' + APIFY_TOKEN}, params={'clean': 'true'}, timeout=120)
    r.raise_for_status()
    items = r.json()
    return items[0] if items else {}


def download_audio(url, referer, cookie, filename):
    headers = {
        'Referer': referer or '',
        'Cookie': cookie or '',
        'Origin': 'https://us06web.zoom.us',
        'User-Agent': USER_AGENT,
        'Content-Disposition': f'attachment; filename="{filename}"',
    }
    with requests.get(url, headers=headers, stream=True, timeout=600) as r:
        r.raise_for_status()
        if r.headers.get('content-type', '').lower().startswith(('text/', 'application/json')):
            raise ValueError('NOT_AUDIO')
        tmp = tempfile.NamedTemporaryFile(delete=False, suffix='.m4a')
        try:
            with tmp:
                for chunk in r.iter_content(1 << 20):
                    tmp.write(chunk)
                if not tmp.tell():
                    raise ValueError('EMPTY_AUDIO')
            return tmp.name
        except Exception:
            Path(tmp.name).unlink(missing_ok=True)
            raise


def deepgram_ok():
    """Перед Apify: полсекунды тишины в Deepgram (доли копейки). 402 — баланса нет: не тратим Apify на записи, которые не расшифруются."""
    import io as _io, wave as _wave
    buf = _io.BytesIO()
    w = _wave.open(buf, 'wb'); w.setnchannels(1); w.setsampwidth(2); w.setframerate(8000); w.writeframes(bytes(8000)); w.close()
    try:
        r = requests.post("https://api.deepgram.com/v1/listen?model=nova-3&language=ru",
                          headers={'Content-Type': 'audio/wav', 'Authorization': f'Token {DEEPGRAM_TOKEN}'}, data=buf.getvalue(), timeout=60)
    except requests.RequestException:
        raise RuntimeError('DEEPGRAM_UNAVAILABLE') from None
    if r.status_code == 402:
        return False
    if not r.ok:
        raise RuntimeError('DEEPGRAM_HTTP_' + str(r.status_code))
    return True


def deepgram_transcribe(path):
    with open(path, 'rb') as f:
        r = requests.post(DEEPGRAM_URL,
                          headers={'Content-Type': 'audio/mp4', 'Authorization': f'Token {DEEPGRAM_TOKEN}'},
                          data=f, timeout=1800)
    r.raise_for_status()
    return r.json()


def shtab_transcript(deal):
    """Готовый сплошной текст расшифровки из Штаба (сделал разбор встречи) или None."""
    if not (SHTAB_TOKEN and str(deal).isdigit()):
        return None
    try:
        r = requests.get(SHTAB_URL + "/api/transcript", params={'deal': deal},
                         headers={'Authorization': 'Bearer ' + SHTAB_TOKEN}, timeout=60)
        row = r.json().get('row') if r.ok else None
        return (row or {}).get('text') or None
    except Exception as ex:
        print(f"Штаб недоступен ({type(ex).__name__}) — расшифрую сам")
        return None


def shtab_share(deal, dg, share_url):
    """Отдать расшифровку в Штаб (сплошной текст + реплики с говорящими) — разбор встречи возьмёт её оттуда."""
    if not (SHTAB_TOKEN and str(deal).isdigit()):
        return
    res = dg.get('results') or {}
    utt = [[u.get('speaker', 0), round(float(u.get('start', 0)), 1), round(float(u.get('end', 0)), 1), u.get('transcript') or '']
           for u in res.get('utterances') or []]
    try:
        requests.post(SHTAB_URL + "/api/transcript", headers={'Authorization': 'Bearer ' + SHTAB_TOKEN}, timeout=120,
                      json={'deal': int(deal), 'text': res['channels'][0]['alternatives'][0]['transcript'], 'utt': utt,
                            'minutes': round(float((dg.get('metadata') or {}).get('duration') or 0) / 60, 1),
                            'source': 'zoom-transcribe', 'share_url': share_url})
    except Exception as ex:
        print(f"расшифровка в Штаб не ушла: {type(ex).__name__}")


# ============================================================
#  Google
# ============================================================

def google_sheets(readonly=False):
    import json
    # таблицы — сервис-аккаунт (у него есть доступ к «маркетинг»)
    sa = Credentials.from_service_account_info(
        json.loads(GOOGLE_SA_JSON), scopes=['https://www.googleapis.com/auth/spreadsheets' + ('.readonly' if readonly else '')])
    return build('sheets', 'v4', credentials=sa, cache_discovery=False).spreadsheets().values()


def google_clients():
    sheets = google_sheets()
    # доки — OAuth реального пользователя (у сервис-аккаунта нет Drive для создания файлов)
    oauth = UserCredentials(
        None, refresh_token=GOOGLE_OAUTH_REFRESH_TOKEN,
        client_id=GOOGLE_OAUTH_CLIENT_ID, client_secret=GOOGLE_OAUTH_CLIENT_SECRET,
        token_uri='https://oauth2.googleapis.com/token',
        scopes=['https://www.googleapis.com/auth/documents', 'https://www.googleapis.com/auth/drive.file'])
    docs = build('docs', 'v1', credentials=oauth, cache_discovery=False)
    drive = build('drive', 'v3', credentials=oauth, cache_discovery=False)
    return sheets, docs, drive


def read_tab(values, tab, header_row=1):
    resp = values.get(spreadsheetId=MARKETING_SHEET_ID,
                      range=f"'{tab}'!{header_row}:100000",
                      valueRenderOption='FORMATTED_VALUE').execute()
    data = resp.get('values', [])
    if not data:
        return [], []
    headers = data[0]
    rows = [{headers[i]: (r[i] if i < len(r) else '') for i in range(len(headers))} for r in data[1:]]
    return headers, rows


def create_doc(docs, drive, title, text):
    meta = drive.files().create(
        body={'name': title, 'mimeType': 'application/vnd.google-apps.document', 'parents': [DOCS_FOLDER_ID]},
        fields='id', supportsAllDrives=True).execute()
    doc_id = meta['id']
    if text:
        docs.documents().batchUpdate(
            documentId=doc_id,
            body={'requests': [{'insertText': {'location': {'index': 1}, 'text': text}}]}).execute()
    return doc_id


# ============================================================
#  Основная логика
# ============================================================

def has_result(value):
    # Sheets displays a Google Drive smart chip as its title (usually the deal ID).
    text = str(value or '').strip()
    return bool(text and not text.startswith('#'))


def recording_key(url):
    """Compare the recording, not a signed query, region or access code."""
    try:
        link = urlsplit(str(url or '').strip())
    except ValueError:
        return ''
    if not re.fullmatch(r'(?:[a-z0-9-]+\.)*zoom\.(?:us|com)', link.hostname or ''):
        return ''
    path = unquote(link.path).rstrip('/')
    return path if re.fullmatch(r'/rec/(?:share|play)/[^/\s]+', path) else ''


class DpdIndex(dict):
    def __init__(self):
        super().__init__()
        self.recordings = defaultdict(set)


def review_ids(source, existing):
    """Find conflicts globally, even for a single-ID retry or a narrow date range."""
    owners = defaultdict(set)
    for key, ids in getattr(existing, 'recordings', {}).items():
        owners[key].update(ids)
    keys = defaultdict(set)
    for item in source:
        rid = deal_id(item.get('ID'))
        parsed = parse_row(item)
        key = recording_key(parsed['share_url']) if parsed else ''
        if key:
            owners[key].add(rid)
            if rid:
                keys[rid].add(key)
    return {rid for rid, records in keys.items()
            if len(records) > 1 or any(len(owners[key]) > 1 for key in records)}


def read_dpd(sheets):
    rows = sheets.get(spreadsheetId=MARKETING_SHEET_ID,
                      range=f"'{DPD_TAB}'!1:100000").execute().get('values', [])
    headers = rows[0]
    id_col, tr_col = headers.index('ID'), headers.index('transcribation')
    indexed = DpdIndex()
    url_col = headers.index('zoom_share_url') if 'zoom_share_url' in headers else None
    for num, row in enumerate(rows[1:], 2):
        rid = deal_id(row[id_col]) if id_col < len(row) else ''
        if url_col is not None and url_col < len(row):
            key = recording_key(row[url_col])
            if key:
                indexed.recordings[key].add(rid)
        if not rid:
            continue
        ready = tr_col < len(row) and has_result(row[tr_col])
        if rid not in indexed or ready:
            indexed[rid] = (num, ready)
    return headers, indexed


def save_result(sheets, headers, indexed, row, doc_url):
    rid = row['ID']
    values = {'ID': dpd_id_cell(rid), 'first_name': str(row['first_name'] or ''),
              'zoom_share_url': row['share_url'], 'zoom_passcode': row['passcode'],
              'transcribation': doc_url}
    if rid in indexed:
        num = indexed[rid][0]
        data = [{'range': f"'{DPD_TAB}'!{col_letter(headers.index(k))}{num}",
                 'values': [[v]]} for k, v in values.items() if k in headers]
        sheets.batchUpdate(spreadsheetId=MARKETING_SHEET_ID,
                           body={'valueInputOption': 'RAW', 'data': data}).execute()
    else:
        cells = [''] * len(headers)
        for key, value in values.items():
            if key in headers:
                cells[headers.index(key)] = value
        sheets.append(spreadsheetId=MARKETING_SHEET_ID, range=f"'{DPD_TAB}'!A1",
                      valueInputOption='RAW', insertDataOption='INSERT_ROWS',
                      body={'values': [cells]}).execute()


def prepare(row, nofunds):
    rid = row['ID']
    audio_path = None
    stage = "SHTAB"
    result = {'deal': rid}
    try:
        transcript = shtab_transcript(rid)
        if transcript and transcript.strip():
            return {**result, 'text': transcript, 'source': 'shtab'}
        if nofunds:
            return {**result, 'status': 'error', 'reason': 'DEEPGRAM_NO_BALANCE'}
        stage = 'APIFY'
        run = apify_start(row['share_url'], row['passcode'])
        status = apify_wait(run)
        if status != 'SUCCEEDED':
            return {**result, 'status': 'error', 'reason': 'APIFY_' + status}
        item = apify_result(run)
        if item.get('audio_url'):
            stage = 'DOWNLOAD'
            audio_path = download_audio(item['audio_url'], item.get('finalUrl'), item.get('cookieHeader'), rid)
        else:
            reason = str(item.get('audioError') or item.get('error') or 'NO_AUDIO_URL')
            if reason != 'AUDIO_PICKER_FAILED' or not recording_key(row['share_url']).startswith('/rec/share/'):
                reason = reason if re.fullmatch(r'[A-Z_0-9-]{1,100}', reason) else 'NO_AUDIO_URL'
                return {**result, 'status': 'error', 'reason': reason}
            # Only retry file selection. Never retry paid transcription or a rejected passcode.
            stage = 'ZOOM_FILE_MENU'
            from zoom_audio_direct import download
            audio_path = download(row['share_url'], row['passcode'])
            print("ZOOM audio=audio_only_fallback", flush=True)
        stage = 'DEEPGRAM'
        dg = deepgram_transcribe(audio_path)
        transcript = dg['results']['channels'][0]['alternatives'][0]['transcript']
        if not transcript.strip():
            return {**result, 'status': 'error', 'reason': 'EMPTY_TRANSCRIPT'}
        shtab_share(rid, dg, row['share_url'])
        minutes = round(float((dg.get('metadata') or {}).get('duration') or 0) / 60, 1)
        return {**result, 'text': transcript, 'source': 'deepgram', 'minutes': minutes}
    except Exception as exc:
        code = getattr(getattr(exc, 'response', None), 'status_code', None)
        if stage == 'DEEPGRAM' and code == 402:
            return {**result, 'status': 'error', 'reason': 'DEEPGRAM_NO_BALANCE'}
        reason = stage + '_' + ('HTTP_' + str(code) if code else type(exc).__name__)
        return {**result, 'status': 'error', 'reason': reason}
    finally:
        if audio_path:
            Path(audio_path).unlink(missing_ok=True)


def persist(sheets, docs, drive, row, result):
    """Only the writer calls this. Appends can shift existing row numbers."""
    text = result.pop('text')
    rid = row['ID']
    try:
        headers, current = read_dpd(sheets)
        if current.get(rid, (None, False))[1]:
            return {'deal': rid, 'status': 'already_ready'}
        if 'num' in row:
            fresh = source_rows(sheets)
            if any(deal_id(item.get('ID')) == rid and has_result(item.get('Транскрибация')) for item in fresh):
                return {'deal': rid, 'status': 'already_ready'}
            matches = [parse_row(item) for item in fresh if deal_id(item.get('ID')) == rid]
            if rid in review_ids(fresh, current) or not any(
                    match and match['share_url'] == row['share_url'] for match in matches):
                return {'deal': rid, 'status': 'error', 'reason': 'RECORDING_CHANGED'}
        doc_id = create_doc(docs, drive, rid, text)
        url = f'https://docs.google.com/document/d/{doc_id}/edit'
        save_result(sheets, headers, current, row, url)
        _, verified = read_dpd(sheets)
        if not verified.get(rid, (None, False))[1]:
            return {'deal': rid, 'status': 'error', 'reason': 'GOOGLE_LINK_NOT_SAVED'}
        return {**result, 'chars': len(text), 'status': 'ready'}
    except Exception as exc:
        code = getattr(getattr(exc, 'resp', None), 'status', None)
        return {'deal': rid, 'status': 'error', 'reason': 'GOOGLE_' + (str(code) if code else type(exc).__name__)}


def source_rows(sheets):
    headers, source = read_tab(sheets, ZOOM_TAB, ZOOM_HEADER_ROW)
    required = {'ID', 'Ссылка zoom запись', 'Дата Диагностика проведена', 'Код доступа', 'Транскрибация'}
    if not required.issubset(headers) or not source:
        raise RuntimeError('ZOOM_TABLE_SCHEMA')
    return source


def pending_rows(source, existing, *, review=None):
    pending = {}
    conflicts = review_ids(source, existing)
    shown = {deal_id(item.get('ID')) for item in source if has_result(item.get('Транскрибация'))}
    for num, item in enumerate(source, ZOOM_HEADER_ROW + 1):
        rid = deal_id(item.get('ID'))
        if not rid or (ONLY_DEAL and rid != ONLY_DEAL):
            continue
        if existing.get(rid, (None, False))[1] or rid in shown:
            continue
        parsed = parse_row(item)
        if not parsed:
            continue
        if rid in conflicts:
            if review is not None:
                review.add(num)
            continue
        date_key = diag_sort_key(item.get('Дата Диагностика проведена'))
        if rid not in pending or date_key > pending[rid]['date']:
            pending[rid] = {'ID': rid, 'first_name': item.get('Основной контакт') or '',
                            'date': date_key, 'num': num, **parsed}
    return sorted(pending.values(), key=lambda row: row['date'], reverse=True)


def main():
    if ONLY_DEAL and not deal_id(ONLY_DEAL):
        raise ValueError('INVALID_DEAL')
    if MAX_PER_RUN < 1:
        raise ValueError('INVALID_LIMIT')
    preview = os.getenv('PREVIEW_ONLY') == 'true'
    if not preview and not all([APIFY_TOKEN, DEEPGRAM_TOKEN, GOOGLE_SA_JSON, GOOGLE_OAUTH_CLIENT_ID,
                GOOGLE_OAUTH_CLIENT_SECRET, GOOGLE_OAUTH_REFRESH_TOKEN]):
        raise RuntimeError('MISSING_CONFIGURATION')
    if preview:
        sheets = google_sheets(readonly=True)
    else:
        sheets, docs, drive = google_clients()
    source = source_rows(sheets)
    _, existing = read_dpd(sheets)
    review = set()
    pending = pending_rows(source, existing, review=review)
    print(f'ZOOM rows={len(source)} queue={len(pending)} limit={MAX_PER_RUN}', flush=True)
    warning = ''
    if review:
        lines = ', '.join(map(str, sorted(review)[:10]))
        warning = f'\nНа сверку — {len(review)} стр. ZOOM с неоднозначной записью ({lines}).'
        print(f'ZOOM review={len(review)} rows={lines}', flush=True)
    if preview:
        print(f'ZOOM preview only, would_process={min(len(pending), MAX_PER_RUN)}', flush=True)
        return 0
    if not pending:
        if not ONLY_DEAL:
            message = "🟡 Zoom · нужна сверка" + warning if review else "🟢 Zoom · очередь пуста, новых записей для обработки нет."
            send_telegram(message + run_url_line())
        return 0

    guard = StopGuard()
    done = reused = 0
    nofunds = not deepgram_ok()
    for row in pending[:MAX_PER_RUN]:
        result = prepare(row, nofunds)
        if 'text' in result:
            result = persist(sheets, docs, drive, row, result)
        reason = result.get('reason', '')
        print(f"ZOOM row={row['num']} status={result['status']} code={reason}", flush=True)
        guard.observe(reason)
        if not reason:
            done += 1
            reused += int(result.get('source') == 'shtab')
        if guard.stopped:
            break
    failed = sum(guard.errors.values())
    skipped = len(pending) - failed - done
    message = report(done, len(pending), skipped, guard, reused)
    if review:
        message = message.replace('🟢 Zoom · расшифровки готовы', '🟡 Zoom · нужна сверка') + warning
    print(message)
    send_telegram(message + run_url_line())
    return 1 if guard.stopped or (failed and not done) else 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except Exception as exc:
        # Exceptions from the providers can contain signed links and secrets.
        code = str(exc) if isinstance(exc, RuntimeError) and re.fullmatch(r'[A-Z_0-9]{1,64}', str(exc)) else type(exc).__name__
        print('ZOOM_FATAL ' + code)
        if os.getenv('PREVIEW_ONLY') != 'true' and not code.startswith('TELEGRAM_'):
            send_telegram('🔴 Zoom · ночная обработка прервалась. Ошибка ' + code + run_url_line())
        sys.exit(1)
