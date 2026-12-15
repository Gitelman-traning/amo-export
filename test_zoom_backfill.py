import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

import zoom_backfill as m


class FakeSheets:
    def __init__(self):
        self.rows = [['ID', 'first_name', 'zoom_share_url', 'zoom_passcode', 'transcribation'],
                     ['2', 'second', 'url2', '', '']]
        self.writes = []

    def get(self, **kwargs):
        return types.SimpleNamespace(execute=lambda: {'values': [list(row) for row in self.rows]})

    def append(self, **kwargs):
        def execute():
            self.rows.insert(1, kwargs['body']['values'][0])
            return {}
        return types.SimpleNamespace(execute=execute)

    def batchUpdate(self, **kwargs):
        def execute():
            for update in kwargs['body']['data']:
                address = update['range'].split('!')[1]
                col, num = ord(address[0]) - 65, int(address[1:])
                self.writes.append(address)
                self.rows[num - 1][col] = update['values'][0][0]
            return {}
        return types.SimpleNamespace(execute=execute)


class BackfillTests(unittest.TestCase):
    def test_input_deduplicates_and_rejects_unbounded_selection(self):
        self.assertEqual(m.parse_ids('12, 13,12'), ['12', '13'])
        for value in ('', '12,abc', ','.join(['12'] * 201)):
            with self.assertRaises(ValueError):
                m.parse_ids(value)

    def test_ready_duplicate_wins(self):
        sheets = FakeSheets()
        sheets.rows.extend([['2', '', '', '', 'ready-doc'], ['2', '', '', '', '']])
        _, indexed = m.z.read_dpd(sheets)
        self.assertEqual(indexed['2'], (3, True))

    def test_writer_refreshes_rows_after_insert(self):
        sheets = FakeSheets()
        source = [{'ID': '1'}, {'ID': '2'}]
        created = []
        def create_doc(docs, drive, title, text):
            created.append(title)
            return 'doc' + title
        secrets = {name: 'test' for name in ('APIFY_TOKEN', 'DEEPGRAM_TOKEN', 'GOOGLE_SERVICE_ACCOUNT_JSON',
                    'GOOGLE_OAUTH_CLIENT_ID', 'GOOGLE_OAUTH_CLIENT_SECRET', 'GOOGLE_OAUTH_REFRESH_TOKEN')}
        secrets['BACKFILL_DEALS'] = '1,2'
        with tempfile.TemporaryDirectory() as directory, patch.dict('os.environ', secrets), \
                patch.object(m, 'JOURNAL', Path(directory) / 'results.json'), \
                patch.multiple(m.z, google_clients=lambda: (sheets, None, None),
                               source_rows=lambda *a: source, parse_row=lambda row: {'share_url': 'url', 'passcode': ''},
                               deepgram_ok=lambda: True, create_doc=create_doc), \
                patch.object(m.z, 'prepare', side_effect=lambda row, _: {'deal': row['ID'], 'text': 'text', 'source': 'test'}), \
                patch.object(m.concurrent.futures, 'as_completed', side_effect=lambda jobs: iter(jobs)):
            self.assertEqual(m.main(), 0)
        self.assertEqual(created, ['1', '2'])
        self.assertIn('E3', sheets.writes)  # existing ID 2 moved from row 2 after insertion
        self.assertEqual(sheets.rows[2][0], '2')
        self.assertTrue(sheets.rows[2][4].endswith('/doc2/edit'))


if __name__ == '__main__':
    unittest.main()
