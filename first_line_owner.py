"""Only field 1443165 identifies the first-line manager in a deal."""

FIELD_ID = 1443165
NAME_HEADER = '1-линия ответственный'
ID_HEADER = 'ID ответственного 1-линии'


def column_letter(n):
    """One-based Sheets column number."""
    s = ''
    while n:
        n, rem = divmod(n - 1, 26)
        s = chr(65 + rem) + s
    return s


def first_line_owner(lead, user_map):
    """Return a display value and a verified numeric ID, never the main owner.

    Keep raw legacy values in the original display column for compatibility.
    The metrics column is blank for placeholders and unidentified users.
    Disabled employees in the directory still count for their own deals.
    """
    field = next((f for f in lead.get('custom_fields_values') or []
                  if str(f.get('field_id')) == str(FIELD_ID)), None)
    values = (field or {}).get('values') or []
    if len(values) != 1:
        return '', ''
    value = values[0].get('value')
    raw = str(value if value is not None else '').strip()
    if not (raw.isascii() and raw.isdecimal() and raw in user_map and
            raw != '1' and len(raw) <= 15 and not raw.startswith('0')):
        return raw, ''
    return user_map[raw] or raw, int(raw)
