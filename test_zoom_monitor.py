import os
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import Mock, patch

import zoom_backfill as recovery
import zoom_transcribe as z
import zoom_watch as watch
from zoom_guard import report, StopGuard


def row(number, day='14.12.26', result=''):
    return {'ID': str(number), 'Код доступа': '', 'Ссылка zoom запись': f'https://example.zoom.us/rec/share/test-{number}',
            'Дата Диагностика проведена': day, 'Транскрибация': result}


def config():
    return patch.multiple(z, APIFY_TOKEN='test', DEEPGRAM_TOKEN='test', GOOGLE_SA_JSON='test',
                          GOOGLE_OAUTH_CLIENT_ID='test', GOOGLE_OAUTH_CLIENT_SECRET='test',
                          GOOGLE_OAUTH_REFRESH_TOKEN='test', ONLY_DEAL='', MAX_PER_RUN=21,
                          google_clients=lambda: (None, None, None), deepgram_ok=lambda: True,
                          read_dpd=lambda sheets: ([], {}))


class NightTests(unittest.TestCase):
    def test_three_video_only_results_stop_and_fail_without_transcribing(self):
        send = Mock()
        with config(), patch.multiple(z, source_rows=lambda _: [row(i) for i in range(1, 9)],
                                      shtab_transcript=lambda _: None, apify_start=lambda *_: 'run',
                                      apify_wait=lambda _: 'SUCCEEDED', send_telegram=send), \
                patch.object(z, 'apify_result', return_value={'video_url': 'video'}) as run, \
                patch.object(z, 'download_audio') as download:
            self.assertEqual(z.main(), 1)
        self.assertEqual(run.call_count, 3)
        download.assert_not_called()
        msg = send.call_args.args[0]
        self.assertTrue(msg.startswith('🔴'))
        self.assertIn('не запускали: 5', msg)
        self.assertIn('Автостоп', msg)

    def test_statuses_and_individual_errors(self):
        guard = StopGuard()
        self.assertTrue(report(5, 5, 0, guard).startswith('🟢'))
        self.assertTrue(report(1, 4, 3, guard).startswith('🟡'))
        for code in ['DOWNLOAD_MENU_NOT_FOUND'] * 2 + [''] + ['DOWNLOAD_MENU_NOT_FOUND'] * 2:
            guard.observe(code)
        self.assertFalse(guard.stopped)
        for _ in range(5):
            guard.observe('STILL_ON_NEED_PASSWORD_PAGE')
        self.assertFalse(guard.stopped)
        self.assertTrue(report(1, 10, 0, guard).startswith('🟡'))
        self.assertTrue(report(0, 9, 0, guard).startswith('🔴'))
        guard.observe('DEEPGRAM_NO_BALANCE')
        self.assertTrue(guard.stopped)

    def test_pending_deduplicates_and_checks_both_sheets(self):
        source = [row(1), row(1), row(2, result='2'), row(2), row(3), row(4, result='#REF!')]
        with config():
            self.assertEqual([item['ID'] for item in z.pending_rows(source, {'3': (6, True)})], ['1', '4'])

    def test_empty_night_queue_reports_without_paid_calls(self):
        with config(), patch.object(z, 'source_rows', return_value=[row(1, result='1')]), \
                patch.object(z, 'send_telegram') as send, patch.object(z, 'prepare') as prepare:
            self.assertEqual(z.main(), 0)
            self.assertIn('очередь пуста', send.call_args.args[0])
            prepare.assert_not_called()

    def test_write_must_be_confirmed(self):
        with config(), patch.object(z, 'create_doc', return_value='document'), patch.object(z, 'save_result'):
            result = z.persist(None, None, None, row(20), {'text': 'hello'})
        self.assertEqual(result['reason'], 'GOOGLE_LINK_NOT_SAVED')

    def test_telegram_refusal_is_not_success(self):
        with patch.multiple(z, TELEGRAM_BOT_TOKEN='secret', TELEGRAM_CHAT_ID='test'), \
                patch.object(z.requests, 'post') as post:
            post.return_value.ok = True
            post.return_value.json.return_value = {'ok': False}
            with self.assertRaisesRegex(RuntimeError, 'TELEGRAM_DELIVERY_FAILED'):
                z.send_telegram('test')
            post.return_value.json.return_value = {'ok': True}
            z.send_telegram('test')

    def test_backfill_dry_run_does_not_start_recognition(self):
        with config(), patch.dict(os.environ, dict(BACKFILL_MODE='check',
                  BACKFILL_DEALS='2026-11-15..2026-12-14',
                  **{name: 'test' for name in ['APIFY_TOKEN', 'DEEPGRAM_TOKEN', 'GOOGLE_SERVICE_ACCOUNT_JSON',
                     'GOOGLE_OAUTH_CLIENT_ID', 'GOOGLE_OAUTH_CLIENT_SECRET', 'GOOGLE_OAUTH_REFRESH_TOKEN']})), \
                patch.object(z, 'source_rows', return_value=[row(7), row(8, '10.10.26')]), \
                patch.object(z, 'prepare') as prepare:
            self.assertEqual(recovery.main(), 0)
            prepare.assert_not_called()

    def test_parallel_auto_stop_does_not_enqueue_whole_window(self):
        rows = [row(i) for i in range(1, 13)] + [row(13, '14.11.26'), row(14, result='ready')]
        with tempfile.TemporaryDirectory() as tmp, config(), patch.dict(os.environ, dict(BACKFILL_MODE='all',
                  BACKFILL_DEALS='2026-11-15..2026-12-14',
                  **{name: 'test' for name in ['APIFY_TOKEN', 'DEEPGRAM_TOKEN', 'GOOGLE_SERVICE_ACCOUNT_JSON',
                     'GOOGLE_OAUTH_CLIENT_ID', 'GOOGLE_OAUTH_CLIENT_SECRET', 'GOOGLE_OAUTH_REFRESH_TOKEN']})), \
                patch.object(recovery, 'JOURNAL', Path(tmp)/'results.json'), \
                patch.object(z, 'source_rows', return_value=rows), \
                patch.object(z, 'prepare', side_effect=lambda item, _: {'deal': item['ID'], 'status': 'error',
                             'reason': 'DOWNLOAD_MENU_NOT_FOUND'}) as prepare:
            self.assertEqual(recovery.main(), 1)
            self.assertEqual(prepare.call_count, 4)
            self.assertFalse({'13', '14'} & {a.args[0]['ID'] for a in prepare.call_args_list})


class MorningTests(unittest.TestCase):
    day = date(2026, 12, 15)

    def test_manual_run_cannot_mask_a_failed_night(self):
        with patch.dict(os.environ, {'GITHUB_REPOSITORY': 'example/repo', 'GITHUB_TOKEN': 'test'}), \
                patch.object(watch.requests, 'get') as get:
            get.return_value.json.return_value = {'workflow_runs': [
                {'display_title': 'Zoom · ручная проверка', 'conclusion': 'success'},
                {'display_title': 'Zoom · ночная очередь', 'conclusion': 'failure'},
            ]}
            self.assertEqual(watch.night_status(self.day), 'failure')
            self.assertEqual(get.call_args.kwargs['params']['created'],
                             '2026-12-14T21:00:00Z..2026-12-15T02:00:00Z')
            get.return_value.json.return_value = {'workflow_runs': []}
            self.assertEqual(watch.night_status(self.day), 'missing')

    def test_time_window_and_projection(self):
        rows = [row(1, '08.12.26', '1'), row(1), row(2), row(3), row(4, '07.12.26'), row(5, '15.12.26')]
        self.assertEqual(watch.summarize(rows, {'1': (2, True), '2': (3, True)}, self.day), (3, 1, 1, 1))

    def test_missing_schedule_and_bad_formulas_alert_even_if_night_job_was_green(self):
        with patch.multiple(z, google_sheets=lambda readonly: None, source_rows=lambda _: [row(1, result='1')],
                            read_dpd=lambda _: ([], {'1': (2, True)})), \
                patch.object(watch, 'night_status', return_value='success') as night:
            self.assertEqual(watch.audit(self.day), '')
            night.return_value = 'missing'
            self.assertIn('не найден', watch.audit(self.day))
            night.return_value = 'success'
            with patch.object(z, 'source_rows', return_value=[row(1, result='#REF!')]):
                self.assertIn('ZOOM!M', watch.audit(self.day))

    def test_failed_sheet_read_alerts_and_preview_is_silent(self):
        with patch.object(watch, 'audit', side_effect=ValueError('sensitive')), \
                patch.dict(os.environ, {'PREVIEW_ONLY': 'true'}), patch.object(z, 'send_telegram') as send:
            self.assertEqual(watch.main(), 0)
            send.assert_not_called()
            os.environ['PREVIEW_ONLY'] = 'false'
            self.assertEqual(watch.main(), 1)
            self.assertNotIn('sensitive', send.call_args.args[0])


if __name__ == '__main__':
    unittest.main()
