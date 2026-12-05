import unittest
from unittest.mock import Mock, patch

import requests

from amo_read import amo_read_json


class AmoReadTest(unittest.TestCase):
    base = 'https://example.amocrm.ru'

    @patch('amo_read.time.sleep')
    @patch('amo_read.requests.get')
    def test_timeout_and_dns_retry_the_same_page(self, get, sleep):
        response = Mock(status_code=200)
        response.json.return_value = {'data': [1]}
        get.side_effect = [
            requests.exceptions.ConnectTimeout(),
            requests.exceptions.ConnectionError('temporary failure in name resolution'),
            Mock(status_code=503),
            response,
        ]
        params = {'limit': 250, 'page': 1}
        self.assertEqual(amo_read_json(self.base, 'test', '/api/v4/users', params), {'data': [1]})
        self.assertEqual(get.call_count, 4)
        self.assertTrue(all(call == get.call_args for call in get.call_args_list))
        self.assertEqual(get.call_args.kwargs['params'], params)
        self.assertEqual([call.args[0] for call in sleep.call_args_list], [2, 4, 8])

    @patch('amo_read.time.sleep')
    @patch('amo_read.requests.get', side_effect=requests.exceptions.ReadTimeout())
    def test_network_exhaustion_fails_instead_of_returning_missing_data(self, get, sleep):
        with self.assertRaisesRegex(RuntimeError, 'ReadTimeout после 5 попыток'):
            amo_read_json(self.base, 'test', '/api/v4/leads')
        self.assertEqual(get.call_count, 5)
        self.assertEqual(sleep.call_count, 4)

    @patch('amo_read.time.sleep')
    @patch('amo_read.requests.get')
    def test_auth_and_certificate_failures_do_not_retry(self, get, sleep):
        get.return_value = Mock(status_code=401, text='Unauthorized')
        with self.assertRaisesRegex(RuntimeError, 'amoCRM 401'):
            amo_read_json(self.base, 'test', '/api/v4/users')
        get.assert_called_once()
        get.reset_mock()
        get.side_effect = requests.exceptions.SSLError()
        with self.assertRaises(requests.exceptions.SSLError):
            amo_read_json(self.base, 'test', '/api/v4/users')
        get.assert_called_once()
        sleep.assert_not_called()
