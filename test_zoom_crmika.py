import io
import os
import unittest
from contextlib import redirect_stdout
from datetime import date
from unittest.mock import Mock, patch

import zoom_backfill as backfill
import zoom_transcribe as zoom
import zoom_watch as watch
from test_zoom_backfill import FakeSheets
from test_zoom_monitor import config, row


class CRMikaZoomTests(unittest.TestCase):
    def test_two_crm_cells_are_literal_and_require_zoom_host(self):
        for password in ('00bA])', 'a.password.X', '!@#)', '+0003', '=SUM(1,2)', '00'):
            url = 'https://us06web.zoom.us/rec/share/t?pwd=x%2Ba%3D'
            data = {'ID': 'crmika:123', 'Код доступа': password, 'Ссылка zoom запись': url}
            self.assertEqual(zoom.parse_row(data), {'share_url': url, 'passcode': password})
            data['Ссылка zoom запись'] = url.replace('zoom.us/', 'zoom.us.example.test/')
            self.assertIsNone(zoom.parse_row(data))

    def test_night_queue_persists_eight_crmika_deals_without_touching_ready_amo(self):
        sheets = FakeSheets()
        ready_amo = [42, 'Existing', 'old-url', 'old-code', 'ready doc']
        sheets.rows = [sheets.rows[0], ready_amo.copy()]
        sheets.append = Mock(wraps=sheets.append)
        source = [row(n) for n in ('42', 'CRMika:42', 'crmika:0')]
        source.extend(row(f'crmika:{i}') for i in range(42, 50))
        source[3].update({'Код доступа': '00042', 'Основной контакт': '=1+1'})
        source[4].update({'Код доступа': 'Код доступа: +00043'})
        source[5].update({'Код доступа': '=SUM(1,2)'})
        prepare = Mock(side_effect=lambda item, _: {'deal': item['ID'], 'text': 'synthetic', 'source': 'test'})
        create = Mock(side_effect=lambda _docs, _drive, title, _text: 'doc-' + title.replace(':', '-'))
        read_dpd = zoom.read_dpd

        with config(), patch.multiple(zoom, google_clients=lambda: (sheets, None, None), read_dpd=read_dpd,
                                      source_rows=lambda _: source, prepare=prepare, create_doc=create,
                                      send_telegram=Mock()), redirect_stdout(io.StringIO()):
            self.assertEqual(zoom.main(), 0)
            self.assertEqual(zoom.main(), 0)  # Rerun sees the stored links and does not create new Docs.

        self.assertEqual(create.call_count, 8)
        indexed = {str(r[0]): r for r in sheets.rows[1:]}
        self.assertEqual(indexed['42'], ready_amo)
        self.assertEqual(set(indexed), {'42', *(f'crmika:{i}' for i in range(42, 50))})
        self.assertEqual(indexed['crmika:42'][1], '=1+1')
        self.assertEqual([indexed[f'crmika:{i}'][3] for i in range(42, 45)], ['00042', '+00043', '=SUM(1,2)'])
        self.assertTrue(all(c.kwargs['valueInputOption'] == 'RAW' for c in sheets.append.call_args_list))

    def test_update_existing_crmika_row_preserves_literal_passcode(self):
        sheets = FakeSheets()
        sheets.rows.append(['crmika:2', '', '', '', '#REF!'])
        sheets.batchUpdate = Mock(wraps=sheets.batchUpdate)
        item = {'ID': 'crmika:2', 'first_name': '@Display', 'share_url': 'zoom-test', 'passcode': '+0001'}
        with patch.object(zoom, 'create_doc', return_value='synthetic'):
            result = zoom.persist(sheets, None, None, item, {'text': 'synthetic', 'source': 'test'})
        self.assertEqual(result['status'], 'ready')
        self.assertEqual(sheets.batchUpdate.call_args.kwargs['body']['valueInputOption'], 'RAW')
        self.assertEqual(sheets.rows[1], ['2', 'second', 'url2', '', ''])
        self.assertEqual(sheets.rows[2][1:4], ['@Display', 'zoom-test', '+0001'])

    def test_formatted_source_and_inline_codes_are_kept(self):
        sheets = Mock()
        sheets.get.return_value.execute.return_value = {'values': [
            ['ID', 'Код доступа', 'Ссылка zoom запись', 'Транскрибация', 'Дата Диагностика проведена'],
            ['crmika:1', '00042', 'https://example.zoom.us/rec/share/a', '', '14.12.26'],
            ['crmika:2', 'not-used', 'https://example.zoom.us/rec/share/b Код доступа: =SUM(1,2)', '', '14.12.26'],
        ]}
        source = zoom.source_rows(sheets)
        self.assertEqual(sheets.get.call_args.kwargs['valueRenderOption'], 'FORMATTED_VALUE')
        self.assertEqual([zoom.parse_row(item)['passcode'] for item in source], ['00042', '=SUM(1,2)'])

    def test_targeted_run_and_projection_keep_the_namespaces_separate(self):
        source = [row('8'), row('crmika:8', result='crmika:8'), row('crmika:9'), row('crmika:9', '13.12.26')]
        ready = {'crmika:8': (2, True)}
        with patch.object(zoom, 'ONLY_DEAL', '8'):
            self.assertEqual([r['ID'] for r in zoom.pending_rows(source, ready)], ['8'])
        with patch.object(zoom, 'ONLY_DEAL', 'crmika:9'):
            self.assertEqual([r['ID'] for r in zoom.pending_rows(source, ready)], ['crmika:9'])
        self.assertEqual(watch.summarize(source, ready, date(2026, 12, 15)), (3, 1, 2, 0))
        self.assertEqual(backfill.parse_ids('8, crmika:8, 8'), ['8', 'crmika:8'])
        with self.assertRaises(ValueError):
            backfill.parse_ids('8,crmika:+1')

    def test_backfill_window_counts_crmika_without_starting_transcription(self):
        env = {name: 'test' for name in ('APIFY_TOKEN', 'DEEPGRAM_TOKEN', 'GOOGLE_SERVICE_ACCOUNT_JSON',
               'GOOGLE_OAUTH_CLIENT_ID', 'GOOGLE_OAUTH_CLIENT_SECRET', 'GOOGLE_OAUTH_REFRESH_TOKEN')}
        env.update(BACKFILL_MODE='check', BACKFILL_DEALS='2026-12-13..2026-12-14')
        output = io.StringIO()
        with config(), patch.dict(os.environ, env), patch.object(zoom, 'prepare') as prepare, \
                patch.object(zoom, 'source_rows', return_value=[row('8'), row('crmika:8')]), redirect_stdout(output):
            self.assertEqual(backfill.main(), 0)
        self.assertIn('WINDOW candidates=2 visible=0 missing=2', output.getvalue())
        prepare.assert_not_called()

    def test_crmika_does_not_use_amo_shtab_cache(self):
        with patch.object(zoom, 'SHTAB_TOKEN', 'synthetic'), \
                patch.object(zoom.requests, 'get') as get, patch.object(zoom.requests, 'post') as post:
            self.assertIsNone(zoom.shtab_transcript('crmika:8'))
            zoom.shtab_share('crmika:8', {}, 'zoom-test')
        get.assert_not_called()
        post.assert_not_called()


if __name__ == '__main__':
    unittest.main()
