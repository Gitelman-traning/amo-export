import os
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import date
from io import StringIO
from pathlib import Path
from unittest.mock import Mock, patch

import zoom_transcribe as z
import zoom_backfill as backfill
import zoom_watch as watch
from test_zoom_backfill import FakeSheets
from test_zoom_monitor import config, row


def conflict():
    old = row('crmika:609', result='doc')
    other = row('crmika:614')
    other['Ссылка zoom запись'] = old['Ссылка zoom запись'].replace('example.', 'us06web.') + '?pwd=signed'
    return old, other


class Selection(unittest.TestCase):
    def test_review_before_filter_does_not_use_limit_or_recognize_twice(self):
        old, other = conflict()
        ready = {old['ID']: (10, True)}
        with config(), patch.object(z, 'ONLY_DEAL', other['ID']):
            held = set()
            self.assertEqual(z.pending_rows([old, other], ready, review=held), [])
            self.assertEqual(held, {z.ZOOM_HEADER_ROW + 2})
        old['Транскрибация'] = ''
        with config():
            self.assertEqual([r['ID'] for r in z.pending_rows([old, other, row(7)], {})], ['7'])
            other['Ссылка zoom запись'] = 'https://zoom.us/rec/share/NEW'
            self.assertEqual([r['ID'] for r in z.pending_rows([old, other], ready)], [other['ID']])

    def test_ready_owner_only_in_dpd(self):
        old, other = conflict()
        sheets = FakeSheets()
        sheets.rows.append([old['ID'], '', old['Ссылка zoom запись'], 'password', 'link'])
        _, index = z.read_dpd(sheets)
        self.assertEqual(z.pending_rows([other], index), [])

    def test_multiple_links_for_one_id_and_non_recordings(self):
        one, two = row(8), row(9)
        one['ID'] = two['ID']
        self.assertEqual(z.pending_rows([one, two], {}), [])
        self.assertIsNone(z.parse_row({'Ссылка zoom запись': 'https://zoom.us/j/12345678'}))

    def test_manual_recovery_checks_all_ids_and_visible_results(self):
        old, other = conflict()
        env = {name: 'test' for name in ('APIFY_TOKEN', 'DEEPGRAM_TOKEN', 'GOOGLE_SERVICE_ACCOUNT_JSON',
                 'GOOGLE_OAUTH_CLIENT_ID', 'GOOGLE_OAUTH_CLIENT_SECRET', 'GOOGLE_OAUTH_REFRESH_TOKEN')}
        env.update(BACKFILL_MODE='all', BACKFILL_DEALS='crmika:614,crmika:609')
        with tempfile.TemporaryDirectory() as d, config(), patch.dict(os.environ, env), \
                patch.object(z, 'source_rows', return_value=[old, other]), \
                patch.object(backfill, 'JOURNAL', Path(d)/'result.json'), patch.object(z, 'prepare') as prepare, \
                patch.object(z, 'deepgram_ok') as billing, redirect_stdout(StringIO()) as log:
            self.assertEqual(backfill.main(), 1)
            self.assertIn('RECORDING_CONFLICT', log.getvalue())
            self.assertIn('already_ready', log.getvalue())
            self.assertNotIn('signed', log.getvalue())
            billing.assert_not_called()
            prepare.assert_not_called()

    def test_link_change_while_processing_prevents_doc_creation(self):
        item = row(30)
        [plan] = z.pending_rows([item], {})
        item['Ссылка zoom запись'] = 'https://zoom.us/rec/share/replaced'
        with config(), patch.object(z, 'source_rows', return_value=[item]), patch.object(z, 'create_doc') as save:
            result = z.persist(None, None, None, plan, {'text':'test'})
            self.assertEqual(result['reason'], 'RECORDING_CHANGED')
            save.assert_not_called()

    def test_preview_never_opens_writers_or_calls_paid_services(self):
        with config(), patch.dict(os.environ, {'PREVIEW_ONLY':'true'}), patch.object(z, 'google_sheets') as sheets, \
                patch.object(z, 'source_rows', return_value=[*conflict(), row(7)]), \
                patch.object(z, 'google_clients') as write, patch.object(z, 'send_telegram') as send, \
                patch.object(z, 'prepare') as prepare, patch.object(z, 'deepgram_ok') as billing, \
                redirect_stdout(StringIO()) as log:
            self.assertEqual(z.main(), 0)
            self.assertIn('review=1', log.getvalue())
            self.assertIn('would_process=1', log.getvalue())
            sheets.assert_called_once_with(readonly=True)
            for fn in [write, send, prepare, billing]:
                fn.assert_not_called()

    def test_watch_reports_conflict_without_secrets(self):
        old, other = conflict()
        with patch.multiple(z, google_sheets=lambda readonly: None, source_rows=lambda _: [old, other],
                            read_dpd=lambda _: ([], {old['ID']:(3, True)})), \
                patch.object(watch, 'night_status', return_value='success'):
            warning = watch.audit(date(2026,12,15))
            self.assertIn(str(z.ZOOM_HEADER_ROW + 2), warning)
            self.assertNotIn('pwd', warning)


class Audio(unittest.TestCase):
    def test_only_picker_failure_can_fall_back_once_and_only_before_billing(self):
        for rid, error in [('11', False), ('crmika:11', True)]:
            with self.subTest(rid=rid), tempfile.TemporaryDirectory() as d:
                file = Path(d)/'track.m4a'
                file.write_bytes(b'fake')
                dg = Mock(side_effect=ValueError() if error else None,
                          return_value={'results': {'channels': [{'alternatives': [{'transcript':'sample'}]}]}})
                with patch.multiple(z, shtab_transcript=lambda _: None, apify_start=lambda *_: 'run',
                                    apify_wait=lambda _: 'SUCCEEDED', shtab_share=Mock(), deepgram_transcribe=dg), \
                        patch('zoom_audio_direct.download', return_value=str(file)) as fallback, \
                        patch.object(z,'apify_result',return_value={'audioError':'AUDIO_PICKER_FAILED'}) as result:
                    data = {'ID':rid, **z.parse_row(row(rid))}
                    self.assertEqual(z.prepare(data,False).get('text'), None if error else 'sample')
                    self.assertFalse(file.exists())
                    result.return_value = {'error':'WRONG_PASSCODE'}
                    self.assertEqual(z.prepare(data,False)['reason'], 'WRONG_PASSCODE')
                    fallback.assert_called_once()
                    dg.assert_called_once()
