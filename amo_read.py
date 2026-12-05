"""GET-запросы amoCRM для выгрузок событий и контактов."""

import time
from urllib.parse import urlsplit

import requests

MAX_ATTEMPTS = 5
RETRYABLE_STATUS = {429, 500, 502, 503, 504}


def amo_read_json(base_url, token, path, params=None):
    url = path if path.startswith('http') else base_url + path
    endpoint = urlsplit(url).path
    headers = {
        'Authorization': f'Bearer {token}',
        'Accept': 'application/json',
        'Content-Type': 'application/json',
    }

    for attempt in range(MAX_ATTEMPTS):
        last = attempt == MAX_ATTEMPTS - 1
        try:
            response = requests.get(url, headers=headers, params=params, timeout=(15, 90))
        except requests.exceptions.SSLError:
            raise
        except (requests.exceptions.ConnectionError, requests.exceptions.Timeout) as error:
            reason = type(error).__name__
            if last:
                raise RuntimeError(f"amoCRM {endpoint}: {reason} после {MAX_ATTEMPTS} попыток") from error
        else:
            if response.status_code == 204:
                return {}
            if response.status_code == 200:
                return response.json()
            if last or response.status_code not in RETRYABLE_STATUS:
                raise RuntimeError(f"amoCRM {response.status_code}: {response.text[:300]} ({endpoint})")
            reason = f"HTTP {response.status_code}"

        wait = 2 ** (attempt + 1)
        print(f"  amoCRM {endpoint}: {reason}, повтор {attempt + 2}/{MAX_ATTEMPTS} через {wait}с", flush=True)
        time.sleep(wait)
