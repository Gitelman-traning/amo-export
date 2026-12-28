#!/usr/bin/env python3
"""One-off Zoom recovery: two recognition workers, one Google Sheets writer."""
import concurrent.futures
import json
import os
from datetime import date
from pathlib import Path

import zoom_transcribe as z
from zoom_guard import StopGuard

JOURNAL = Path('zoom-backfill-results.json')


def parse_ids(value):
    parts = [p.strip() for p in value.split(',') if p.strip()]
    if not parts or len(parts) > 200 or any(not z.deal_id(p) for p in parts):
        raise ValueError('Provide 1–200 amo or crmika:<ID> deal IDs separated by commas')
    return list(dict.fromkeys(parts))


def main():
    selection = os.environ.get('BACKFILL_DEALS', '').strip()
    window = '..' in selection
    mode = os.environ.get('BACKFILL_MODE') or 'all'
    if mode not in ('check', 'sample', 'all'):
        raise ValueError('Invalid recovery mode')
    if window:
        start, end = [date.fromisoformat(value) for value in selection.split('..')]
        if end < start:
            raise ValueError('Invalid recovery date range')
        lower, upper = (int(day.strftime('%Y%m%d')) for day in (start, end))
        wanted = []
    else:
        wanted = parse_ids(selection)
    for name in ('APIFY_TOKEN', 'DEEPGRAM_TOKEN', 'GOOGLE_SERVICE_ACCOUNT_JSON',
                 'GOOGLE_OAUTH_CLIENT_ID', 'GOOGLE_OAUTH_CLIENT_SECRET', 'GOOGLE_OAUTH_REFRESH_TOKEN'):
        if not os.environ.get(name):
            raise ValueError('Missing ' + name)
    sheets, docs, drive = z.google_clients()
    source = z.source_rows(sheets)
    _, existing = z.read_dpd(sheets)
    conflicts = z.review_ids(source, existing)
    by_id = {}
    visible = {z.deal_id(item.get('ID')) for item in source if z.has_result(item.get('Транскрибация'))}
    positions = {}
    for num, item in enumerate(source, z.ZOOM_HEADER_ROW + 1):
        rid = z.deal_id(item.get('ID'))
        parsed = z.parse_row(item)
        if window:
            if not rid or not parsed or not lower <= z.diag_sort_key(item.get('Дата Диагностика проведена')) <= upper:
                continue
            if rid not in by_id:
                wanted.append(rid)
        if rid in wanted and parsed and rid not in by_id:
            positions[rid] = num
            by_id[rid] = {'ID': rid, 'first_name': item.get('Основной контакт') or '', 'num': num, **parsed}
    if window:
        visible.intersection_update(wanted)
        missing = [rid for rid in wanted if rid not in visible and not existing.get(rid, (None, False))[1]]
        print(f'WINDOW candidates={len(wanted)} visible={len(visible)} missing={len(missing)} '
              f'not_displayed={len(wanted)-len(visible)-len(missing)}', flush=True)
        if len(missing) > 200 or not wanted:
            raise ValueError('Check recovery window')
        wanted = list(reversed(missing))
    if mode == 'check':
        review = [positions[rid] for rid in wanted if rid in positions and rid in conflicts
                  and rid not in visible and not existing.get(rid, (None, False))[1]]
        print(f'REVIEW count={len(review)} rows={sorted(review)[:10]}', flush=True)
        return 0
    if mode == 'sample':
        wanted = [rid for rid in wanted if rid not in visible and rid not in conflicts
                  and not existing.get(rid, (None, False))[1]][:1]
        if not wanted:
            raise ValueError('No pending recording to sample')
    results, pending = [], []
    guard = StopGuard()

    def record(result):
        # Full recognition text stays in memory / approved destinations, not in artifacts.
        clean = {k: v for k, v in result.items() if k in ('status', 'source', 'reason', 'minutes', 'chars')}
        clean['row'] = positions.get(result['deal'])
        guard.observe(clean.get('reason', ''))
        results.append(clean)
        temporary = JOURNAL.with_suffix('.tmp')
        temporary.write_text(json.dumps({'requested': len(wanted), 'results': results}, ensure_ascii=False, indent=2), encoding='utf-8')
        temporary.replace(JOURNAL)
        print(json.dumps(clean, ensure_ascii=False), flush=True)

    for rid in wanted:
        if rid in visible or existing.get(rid, (None, False))[1]:
            record({'deal': rid, 'status': 'already_ready'})
        elif rid in conflicts:
            record({'deal': rid, 'status': 'error', 'reason': 'RECORDING_CONFLICT'})
        elif rid not in by_id:
            record({'deal': rid, 'status': 'error', 'reason': 'NO_ZOOM_LINK'})
        else:
            pending.append(by_id[rid])
    print(f'BACKFILL requested={len(wanted)} pending={len(pending)} workers=2', flush=True)
    nofunds = not z.deepgram_ok() if pending else False
    if nofunds:
        print('DEEPGRAM_NO_BALANCE', flush=True)
        return 1
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        jobs = {}
        remaining = iter(pending)
        while True:
            while not guard.stopped and len(jobs) < 2:
                row = next(remaining, None)
                if row is None:
                    break
                jobs[pool.submit(z.prepare, row, nofunds)] = row
            if not jobs:
                break
            future = next(concurrent.futures.as_completed(jobs))
            row, result = jobs.pop(future), future.result()
            if 'text' not in result:
                record(result)
                continue
            result = z.persist(sheets, docs, drive, row, result)
            record(result)
    if guard.stopped:
        print(f'AUTO_STOP {guard.stopped}, not started: {len(wanted)-len(results)}', flush=True)
    totals = {key: sum(r['status'] == key for r in results) for key in ('ready', 'already_ready', 'error')}
    print('BACKFILL_DONE ' + json.dumps(totals), flush=True)
    return 1 if totals['error'] else 0


if __name__ == '__main__':
    raise SystemExit(main())
