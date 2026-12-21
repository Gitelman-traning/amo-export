"""Shared, side-effect-free rendering for the nightly and team reports."""
import hashlib
import json
import re
from datetime import date, timedelta

AMO = "общая выгрузка от Никиты"
CRM = AMO + " crmika"
EPOCH = date(1899, 12, 30)


def serial(value):
    return (value - EPOCH).days


class IncompleteReport(ValueError):
    pass


def check(condition, reason):
    if not condition:
        raise IncompleteReport(reason)

VERSION = "crmika-first-line-v1"
SNAPSHOT = "tg_reports!G1:H2"
RANGES = ["tg_reports!A1:E1000", SNAPSHOT, f"'{AMO}'!KP2", f"'{CRM}'!KP2",
          "'Проверка'!AC67:AE67"]
FAILURE = re.compile(r"#(?:REF!|N/A|DIV/0!|VALUE!|ERROR!|Н/Д|ССЫЛКА!|ЗНАЧ!|Н/А|ДЕЛ/0!)")
SECTIONS = ("marketing", "sales")


class NotReady(ValueError):
    pass


def make_snapshot(result):
    # No deal references, contact data or Telegram destinations in the snapshot.
    data = {k: result[k] for k in ("date", "day", "week", "month", "sources")}
    if "diagnostics" in result:
        data["diagnostics"] = result["diagnostics"]
    validate(data)
    payload = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    return [[VERSION, data["date"]], [hashlib.sha256(payload.encode()).hexdigest(), payload]]


def validate(data):
    if "diagnostics" in data:
        totals = data["diagnostics"]
        check(isinstance(totals, dict) and totals.keys() == {"week", "month"},
              "Invalid diagnostic periods")
        for period in totals.values():
            check(isinstance(period, dict) and period.keys() == {"held", "sales"}
                  and all(type(n) is int and n >= 0 for n in period.values()),
                  "Invalid diagnostic totals")
    for p in ("day", "week", "month"):
        for key in ("leads", "bookings"):
            value = data[p][key]
            check(type(value) is int and value >= 0, "Invalid period totals")
            if p != "day":
                check(value >= data["day"][key], "Daily total exceeds period")
    for label, n in data["sources"].items():
        check(isinstance(label, str) and label.strip() == label and 0 < len(label) <= 160
              and len(label.splitlines()) == 1 and not FAILURE.search(label)
              and type(n) is int and n > 0, "Invalid marketing source")
    check(sum(data["sources"].values()) == data["day"]["leads"], "Source totals differ")


def current(day, snapshot, amo_date, crm_date):
    if amo_date != [[serial(day)]] or crm_date != [[serial(day)]]:
        raise NotReady("Waiting for both CRM exports")
    if not snapshot or snapshot[0] != [VERSION, day.isoformat()]:
        raise NotReady("Waiting for reconciled first-line totals")
    digest, payload = snapshot[1]
    check(hashlib.sha256(payload.encode()).hexdigest() == digest, "Summary checksum differs")
    data = json.loads(payload)
    check(data["date"] == day.isoformat(), "Unexpected report date")
    validate(data)
    return data


def first_line(period):
    n, b = period["leads"], period["bookings"]
    percent = (200 * b + n) // (2 * n) if n else 0
    return (f"Факт по лидам: {n}\nФакт по назначенным диагностикам: {b}\n"
            f"Конверсия из лида в назначенную встречу: {percent}%")


def diagnostics_tail(tail, totals):
    head, separator, participants = tail.partition("Всего будущих участников:")
    held, sales = "Факт по проведенным диагностикам", "Факт по продажам"
    counters = re.compile(r"(?m)^(Факт по [^\n:]+):[ \t]*([0-9]+)[ \t]*$")
    matches = list(counters.finditer(head))
    check(separator and [m[1] for m in matches] == [held, sales, held, sales]
          and head.count("За неделю") == head.count("За месяц:") == 1
          and 0 <= head.index("За неделю") < matches[0].start() < matches[1].start()
          < head.index("За месяц:") < matches[2].start(), "Unexpected diagnostics template")
    counts = [totals[p][key] for p in ("week", "month") for key in ("held", "sales")]
    for m, n in reversed(list(zip(matches, counts))):
        head = head[:m.start(2)] + str(n) + head[m.end(2):]
    return head + separator + participants


def combine(day, blocks):
    table, snapshot, amo_date, crm_date, shortlist = blocks
    data = current(day, snapshot, amo_date, crm_date)
    stamp = day.strftime("%d.%m")
    headers, *rows = table
    check(all(headers.count(k) == 1 for k in ("report_key", "enabled", "chat_id", "sort", "message_text")),
          "Unexpected tg_reports columns")
    enabled = []
    for raw in rows:
        item = dict(zip(headers, raw))
        if str(item.get("enabled")).lower() == "true":
            enabled.append(item)
    enabled.sort(key=lambda r: float(r.get("sort") or 0))
    for key in SECTIONS:
        matches = [r for r in enabled if r.get("report_key") == key]
        check(len(matches) == 1 and matches[0].get("chat_id"), "Missing or repeated section " + key)
        item = matches[0]
        original = str(item.get("message_text") or "").strip()
        heading = "Блок Маркетинг" if key == "marketing" else "Блок продаж:"
        lines = [s.strip() for s in original.splitlines() if s.strip()]
        if lines[:2] != [heading, stamp]:
            raise NotReady("Waiting for the spreadsheet to recalculate " + key)
        if key == "marketing":
            sources = [f"👉🏻 {count} лидов из {label}" for label, count in data["sources"].items()]
            text = f"{heading}\n\n{stamp}\n\nВсего лидов: {data['day']['leads']}"
            if sources:
                text += "\nИз них\n" + "\n".join(sources)
        else:
            # Older snapshots use the original sheet. Never rewrite the payment block.
            delimiter = "\nДиагносты:"
            check(original.count(delimiter) == 1 and "Всего будущих участников:" in original,
                  "Unexpected sales template")
            tail = original.split(delimiter)[1]
            if "diagnostics" in data:
                tail = diagnostics_tail(tail, data["diagnostics"])
            if tail.endswith("Участников:"):
                check(len(shortlist) == 1 and len(shortlist[0]) == 3 and
                      str(shortlist[0][0]).strip() == "Участников:" and
                      str(shortlist[0][2]).isdigit(), "Missing shortlist count")
                tail += " " + str(shortlist[0][2])
            tue = day - timedelta(days=(day.weekday()-1) % 7)
            text = (f"{heading}\n{stamp}\nПервая линия:\n\nЗа неделю ({tue:%d}-{stamp}):\n"
                    f"{first_line(data['week'])}\n\nЗа месяц:\n{first_line(data['month'])}\n"
                    + delimiter + tail)
        check(len(text) <= 3800 and not FAILURE.search(text), "Invalid Telegram section " + key)
        item["message_text"] = text
    return enabled


if __name__ == "__main__":
    import sys
    if sys.argv[1:] == ["ranges"]:
        print(json.dumps(RANGES))
    else:
        items = combine(date.fromisoformat(sys.argv[1]), json.load(sys.stdin))
        print(json.dumps([row for row in items if row["report_key"] in SECTIONS], ensure_ascii=False))
