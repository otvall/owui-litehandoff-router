"""HTTP helpers for disposable loopback acceptance fixtures."""

import json
import os
from pathlib import Path
import urllib.error
import urllib.request

ROOT = Path(__file__).resolve().parent
TOKEN = ROOT / 'admin-token'
BASE = 'http://127.0.0.1:' + str(int(os.environ.get('LHR_FIXTURE_PORT', 8080)))


def api(path, data=None, *, token=None, method=None):
    request = urllib.request.Request(BASE + path,
        data=json.dumps(data).encode() if data is not None else None,
        headers={'Authorization': 'Bearer ' + (token or TOKEN.read_text().strip()),
                 'Content-Type': 'application/json'}, method=method)
    try:
        with urllib.request.urlopen(request, timeout=45) as response:
            return json.load(response)
    except urllib.error.HTTPError as error:
        raise RuntimeError(f'{path}: {error.code}: {error.read().decode()}') from None
