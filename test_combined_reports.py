import json
from datetime import date, timedelta
from unittest import TestCase
from unittest.mock import patch

import tg_report
from combined_reports import (combine, make_snapshot, serial, NotReady, IncompleteReport)

DAY = date(2027, 1, 1)


def fixture():
    stats = {"date": DAY.isoformat(), "day": {"leads": 3, "bookings": 1},
             "week": {"leads": 8, "bookings": 1}, "month": {"leads": 3, "bookings": 1},
             "sources": {"Сайт": 2, "Источник не указан": 1}}
    reports = [["report_key", "enabled", "sort", "chat_id", "message_text"],
               ["sales", True, 2, 15, "Блок продаж:\n01.01\nПервая линия:\nСтарое\nДиагносты:\nПродажи: 6\nВсего будущих участников: 10\nШортлист\nУчастников:"],
               ["marketing", True, 1, 15, "Блок Маркетинг\n\n01.01\nСтарое"],
               ["other", False, 3, 15, "Скрыто"]]
    return [reports, make_snapshot(stats), [[serial(DAY)]], [[serial(DAY)]], [["Участников: ", "", 1]]]


class CombinedTest(TestCase):
    def test_update_only_the_four_diagnostic_counters(self):
        blocks = fixture()
        old = combine(DAY, blocks)
        data = json.loads(blocks[1][1][1])
        data["diagnostics"] = {"week": {"held": 12, "sales": 3}, "month": {"held": 1, "sales": 0}}
        blocks[1] = make_snapshot(data)
        line = "Факт по проведенным диагностикам: 99\nФакт по продажам: 88"
        body = blocks[0][1][-1].replace("Продажи: 6", f"\nЗа неделю (29-01.01):\n{line}\n\nЗа месяц:\n{line}")
        blocks[0][1][-1] = body
        marketing, sales = combine(DAY, blocks)
        self.assertEqual(marketing, old[0])
        self.assertEqual(sales["message_text"].split("Диагносты:")[0],old[1]["message_text"].split("Диагносты:")[0])
        self.assertTrue(sales["message_text"].endswith(
            "Диагносты:\n\nЗа неделю (29-01.01):\nФакт по проведенным диагностикам: 12\nФакт по продажам: 3\n\n"
            "За месяц:\nФакт по проведенным диагностикам: 1\nФакт по продажам: 0\n"
            "Всего будущих участников: 10\nШортлист\nУчастников: 1"))
        for malformed in (body.replace(line, "", 1), body.replace("За месяц:", "За год:"),
                          body.replace("Факт по продажам:", "Продажи:")):
            blocks[0][1][-1] = malformed
            with self.assertRaises(IncompleteReport):
                combine(DAY, blocks)

    def test_snapshot_rejects_extra_or_unverified_diagnostic_values(self):
        data = json.loads(fixture()[1][1][1])
        for item in (None, {}, {"sales": -2, "held": 2}, {"sales": True, "held": 0},
                     {"sales": 2, "held": 1, "id": 3}):
            data["diagnostics"] = {"week": item, "month": {"held": 2, "sales": 3}}
            with self.assertRaises(IncompleteReport):
                make_snapshot(data)

    def test_both_sections_and_preserved_sales(self):
        result = combine(DAY, fixture())
        self.assertEqual([r["report_key"] for r in result], ["marketing", "sales"])
        marketing, sales = [r["message_text"] for r in result]
        self.assertIn("Всего лидов: 3\nИз них", marketing)
        self.assertIn("1 лидов из Источник не указан", marketing)
        self.assertNotIn("Старое", marketing + sales)
        self.assertIn("За неделю (29-01.01)", sales)
        self.assertIn("встречу: 13%", sales)
        self.assertIn("встречу: 33%", sales)
        self.assertTrue(sales.endswith("Диагносты:\nПродажи: 6\nВсего будущих участников: 10\nШортлист\nУчастников: 1"))

    def test_wait_for_each_export_and_new_rollup(self):
        for i in (1, 2, 3):
            blocks = fixture()
            blocks[i] = []
            with self.assertRaises(NotReady):
                combine(DAY, blocks)
        with self.assertRaises(NotReady):
            combine(DAY + timedelta(days=1), fixture())

    def test_no_send_before_full_validation(self):
        for i in range(3):
            payload = fixture()
            if i == 0:
                payload[0].append(payload[0][1])
            elif i == 1:
                payload[1][1][1] += " "
            else:
                payload[0][1][-1] += "\n#REF!"
            with self.assertRaises(IncompleteReport):
                combine(DAY, payload)

    def test_zero_day_and_unbalanced_sources(self):
        totals = {"date": DAY.isoformat(), "sources": {},
                  **{p: {"leads": 0, "bookings": 0} for p in ("day", "week", "month")}}
        blocks = fixture()
        blocks[1] = make_snapshot(totals)
        messages = combine(DAY, blocks)
        self.assertTrue(messages[0]["message_text"].endswith("Всего лидов: 0"))
        totals["sources"] = {"Сайт": 1}
        with self.assertRaises(IncompleteReport):
            make_snapshot(totals)

    @patch.object(tg_report, "GOOGLE_SA_JSON", "{}")
    @patch.object(tg_report.Credentials, "from_service_account_info")
    @patch.object(tg_report.time, "sleep")
    @patch.object(tg_report, "build")
    def test_waiting_does_not_publish_partial_totals(self, build, sleep, creds):
        api = build.return_value.spreadsheets.return_value.values.return_value
        def response(blocks):
            return {"valueRanges": [{"values": x} for x in blocks]}
        stale = fixture()
        stale[3] = []
        api.batchGet.return_value.execute.side_effect = [response(stale), response(fixture())]
        rows = tg_report.read_reports(DAY, timeout=120)
        sleep.assert_called_once()
        self.assertEqual(len(rows), 2)
