import unittest
from unittest.mock import Mock, patch

import amo_export as monthly
import second_line as yearly
from first_line_owner import column_letter, first_line_owner, ID_HEADER, NAME_HEADER


USERS = [{'id': 29, 'name': 'Первый', 'rights': {'is_active': False}},
         {'id': 31, 'name': 'Основной'}]
NAMES = {str(u['id']): u['name'] for u in USERS}


def deal(value):
    return {'id': 55, 'responsible_user_id': 31, 'custom_fields_values': [
        {'field_name': 'ответственный 1-линии', 'field_id': 1444197,
         'field_type': 'text', 'values': [{'value': '31'}]},
        {'field_name': NAME_HEADER, 'field_id': 1443165,
         'field_type': 'numeric', 'values': [{'value': value}]}]}


class OwnerTests(unittest.TestCase):
    def test_both_exports(self):
        for value, name, key in [('29', 'Первый', 29), (29, 'Первый', 29),
                                 ('1','1',''), ('99','99',''), (None,'','')]:
            with self.subTest(value=value):
                obj = deal(value)
                row = monthly.build_row(obj, NAMES, {}, {}, {})
                self.assertEqual(row['Ответственный'], 'Основной')
                with patch.object(yearly, 'fetch_leads_by_ids', return_value=[obj]), \
                     patch.object(yearly, 'fetch_notes', return_value={}):
                    rows, columns = yearly.build_deal_rows(
                        [{'Сделка 1': 55, 'Оборот': 100, 'кол-во сотрудников': 10}], USERS, [])
                self.assertEqual(columns[-1], ID_HEADER)
                self.assertEqual(rows[0]['Ответственный (сделка)'], 'Основной')
                self.assertEqual(rows[0]['ответственный 1-линии'], '31')
                for result in (row, rows[0]):
                    self.assertEqual((result[NAME_HEADER],result[ID_HEADER]),(name,key))
                    if key:
                        self.assertIs(type(result[ID_HEADER]), int)

    def test_only_exact_field_and_valid_user(self):
        obj = deal('29')
        obj['custom_fields_values'][1].update(field_id='1443165', field_name='Новое имя')
        self.assertEqual(first_line_owner(obj, NAMES), ('Первый', 29))
        obj['custom_fields_values'].pop()
        self.assertEqual(first_line_owner(obj, NAMES), ('',''))
        for v in (1, '0', '0029', '29.0', '1e2', 'Первый', '=29', '+29', '31 29'):
            self.assertEqual(first_line_owner(deal(v), dict(NAMES, **{'1':'Нет'}))[1], '')

    def test_annual_layout(self):
        fixed = yearly.DEAL_FIXED_COLUMNS
        cols = fixed + ['A', 'B', ID_HEADER]
        self.assertEqual(yearly.keep_id_position(cols, fixed+['A','B']),cols)
        self.assertEqual(yearly.keep_id_position(cols, fixed+['A',ID_HEADER]),
                         fixed+['A',ID_HEADER,'B'])
        self.assertEqual(yearly.keep_id_position(cols, fixed+['A','B','C',ID_HEADER]),
                         fixed+['A','B','',ID_HEADER])
        with self.assertRaises(ValueError):
            yearly.keep_id_position(cols, fixed+['A','B','Формула'])
        self.assertEqual(column_letter(len(yearly.CONTACT_COLUMNS)), 'AU')

    def test_monthly_header_and_no_real_writes(self):
        for has_id in (False, True):
            headers = ['ID'] + ['']*23 + [NAME_HEADER] + ['']*277
            if has_id:
                headers.append(ID_HEADER)
            service = Mock()
            service.get.return_value.execute.return_value = {'values':[headers]}
            obj = dict(deal('29'), pipeline_id=monthly.PIPELINE_IDS[0], created_at=1796900000)
            with patch.multiple(monthly, AMO_TOKEN='test', GOOGLE_SA_JSON='test',
                                DATE_TO_OVERRIDE='14.12.2026', sheets_values=lambda:service,
                                update_export_date=Mock(), amo_get=lambda *args: {},
                                amo_fetch_all=Mock(side_effect=[USERS,[obj]])), \
                 patch('month_guard.guard_or_exit'):
                monthly.main()
            data = service.update.call_args.kwargs['body']['values'][0]
            self.assertEqual(data[24], 'Первый')
            self.assertEqual(data[302:], [29] if has_id else [])
            clears = [c.kwargs['range'].split('!')[1] for c in service.clear.call_args_list]
            self.assertEqual(clears, (['KQ15:KQ'] if has_id else []) + ['A15:DZ10015'])


if __name__ == '__main__':
    unittest.main()
