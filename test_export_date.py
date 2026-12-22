import unittest
from unittest.mock import Mock, patch

import httplib2
from googleapiclient.http import HttpRequest

from amo_export import SHEET_NAME, update_export_date


def request(*responses):
    http = Mock()
    http.request.side_effect = responses
    req = HttpRequest(http, lambda _, data: data, "https://example.test/sheet")
    req._sleep = Mock()
    return req


class ExportDateTest(unittest.TestCase):
    def test_timeout_retries_only_date_read_and_write(self):
        values = Mock()
        ok = httplib2.Response({"status": "200"})
        read = request(TimeoutError(), (ok, {"values": [[], ["export_date"]]}))
        write = request(TimeoutError(), (ok, {"updatedCells": 1}))
        values.get.return_value = read
        values.update.return_value = write
        with patch("builtins.print"):
            update_export_date(values, "21.12.2026")
        self.assertEqual(read.http.request.call_count, 2)
        self.assertEqual(write.http.request.call_count, 2)
        self.assertEqual(values.get.call_args.kwargs["range"], f"'{SHEET_NAME}'!KO:KO")
        self.assertEqual(values.update.call_args.kwargs["range"], f"'{SHEET_NAME}'!KP2")
        self.assertEqual(values.update.call_args.kwargs["body"], {"values": [["21.12.2026"]]})
        values.clear.assert_not_called()

    def test_missing_marker_does_not_publish_stale_date(self):
        values = Mock()
        values.get.return_value.execute.return_value = {"values": [[], ["other"]]}
        with self.assertRaisesRegex(RuntimeError, "export_date"):
            update_export_date(values, "21.12.2026")
        values.update.assert_not_called()

    def test_persistent_timeout_stops_after_four_attempts(self):
        values = Mock()
        read = request(*[TimeoutError() for _ in range(4)])
        values.get.return_value = read
        with self.assertRaises(TimeoutError):
            update_export_date(values, "21.12.2026")
        self.assertEqual(read.http.request.call_count, 4)
        values.update.assert_not_called()


if __name__ == "__main__":
    unittest.main()
