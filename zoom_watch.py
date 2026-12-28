"""Independent morning reconciliation. Read-only, no Apify, Docs or Deepgram credentials."""
import os
import sys
from datetime import datetime, timedelta, timezone

import requests

import zoom_transcribe as z


MSK = timezone(timedelta(hours=3))


def night_status(day):
    """A manual retry must not hide a missing night run."""
    repo = os.environ['GITHUB_REPOSITORY']
    start = datetime.combine(day, datetime.min.time(), tzinfo=MSK)
    until = start + timedelta(hours=5)
    utc = lambda dt: dt.astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
    res = requests.get(
        f'https://api.github.com/repos/{repo}/actions/workflows/zoom-transcribe.yml/runs',
        params={'branch': 'main', 'created': utc(start) + '..' + utc(until), 'per_page': 100},
        headers={'Authorization': 'Bearer ' + os.environ['GITHUB_TOKEN']}, timeout=30)
    res.raise_for_status()
    for run in res.json()['workflow_runs']:
        if run.get('display_title', '').startswith('Zoom · ручная'):
            continue
        return run.get('conclusion') or 'running'
    return 'missing'


def summarize(source, indexed, day):
    # Consider seven full Moscow days so that a later correction is visible
    # even if yesterday was a day without meetings.
    lower = int((day - timedelta(days=7)).strftime('%Y%m%d'))
    upper = int(day.strftime('%Y%m%d'))
    expected, visible = set(), set()
    for item in source:
        key = z.diag_sort_key(item.get('Дата Диагностика проведена'))
        if not lower <= key < upper or not z.parse_row(item):
            continue
        rid = z.deal_id(item.get('ID'))
        if not rid:
            raise RuntimeError('ZOOM_INVALID_ID')
        expected.add(rid)
        if z.has_result(item.get('Транскрибация')):
            visible.add(rid)
    stored = {rid for rid in expected if indexed.get(rid, (None, False))[1]}
    return len(expected), len(visible & stored), len(expected - stored), len(stored - visible)


def audit(day):
    sheets = z.google_sheets(readonly=True)
    source = z.source_rows(sheets)
    _, indexed = z.read_dpd(sheets)
    count, complete, missing, hidden = summarize(source, indexed, day)
    conflicts = z.review_ids(source, indexed)
    lower = int((day - timedelta(days=7)).strftime('%Y%m%d'))
    upper = int(day.strftime('%Y%m%d'))
    review = [i for i, item in enumerate(source, z.ZOOM_HEADER_ROW + 1)
              if lower <= z.diag_sort_key(item.get('Дата Диагностика проведена')) < upper
              and z.deal_id(item.get('ID')) in conflicts
              and not indexed.get(z.deal_id(item.get('ID')), (None, False))[1]
              and z.parse_row(item)]
    status = night_status(day)
    print(f'ZOOM_CHECK night={status} expected={count} complete={complete} '
          f'missing={missing} not_displayed={hidden}')
    if status == 'success' and missing == hidden == 0 and count:
        return ''
    lines = []
    if status != 'success':
        lines.append('Ночной запуск не найден.' if status == 'missing'
                     else f'Ночной запуск без подтверждения успеха ({status}).')
    if not count:
        lines.append('За 7 дней нет ссылок на записи. Проверьте загрузку исходных данных.')
    else:
        lines.append(f'За 7 полных дней: готово {complete} из {count}.')
        if missing:
            lines.append(f'Нет документа в «дпд»: {missing}.')
        if review:
            lines.append('Проверьте привязку записи Zoom, строки ' + ', '.join(map(str, review[:10])) + '.')
        if hidden:
            lines.append(f'В «дпд» есть документ, но его не видно в ZOOM!M: {hidden}.')
    red = status != 'success' or (count and not complete)
    return ('🔴' if red else '🟡') + ' Zoom · утренняя проверка\n' + '\n'.join(lines)


def main():
    try:
        warning = audit(datetime.now(MSK).date())
    except Exception as exc:
        print('ZOOM_CHECK failed', type(exc).__name__)
        warning = '🔴 Zoom · утренняя проверка не смогла сверить таблицу и ночной запуск.'
    if not warning:
        return 0
    # A manual preview is explicitly read-only, including Telegram.
    if os.getenv('PREVIEW_ONLY') == 'true':
        print('ZOOM_CHECK preview', warning)
        return 0
    z.send_telegram(warning + z.run_url_line())
    return 1


if __name__ == '__main__':
    sys.exit(main())
