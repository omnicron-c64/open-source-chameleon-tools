"""Client for the Assembly64 database (hackerswithstyle.se, the "leet" API that the
Ultimate's Assembly 64 search uses; Swagger at https://hackerswithstyle.se/leet/swagger-ui/).

The server only answers client ids it knows (error 464 otherwise). ChamGUI sends the
id from its settings ("a64_client_id"); the default is the one the Ultimate Community
Edition firmware's config/server.json uses.
"""
import json
import urllib.error
import urllib.parse
import urllib.request

BASE = 'https://hackerswithstyle.se/leet'
DEFAULT_CLIENT_ID = 'Spiffy'
USER_AGENT = 'ChamGUI'
TIMEOUT = 30
ERRORS = {463: 'the query is not valid AQL', 464: 'the server does not know this client id'}
RUNNABLE = ('.prg', '.d64', '.d71', '.d81', '.crt', '.sid')


class A64Error(Exception):
    pass


class Assembly64:
    def __init__(self, client_id=DEFAULT_CLIENT_ID, base=BASE):
        self.client_id, self.base = client_id, base.rstrip('/')
        self._presets = None

    def _get(self, path, raw=False):
        req = urllib.request.Request(self.base + path, headers={
            'Client-Id': self.client_id, 'User-Agent': USER_AGENT, 'Accept-Encoding': 'identity'})
        try:
            with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
                data = r.read()
        except urllib.error.HTTPError as e:
            body = e.read()
            try:
                code = json.loads(body).get('errorCode', e.code)
            except ValueError:
                code = e.code
            raise A64Error(f'Assembly64: error {code}' + (f' ({ERRORS[code]})' if code in ERRORS else '')) from None
        except (urllib.error.URLError, OSError) as e:
            raise A64Error(f'Assembly64: {getattr(e, "reason", e)}') from None
        return data if raw else json.loads(data or b'null')

    def presets(self):
        """[{'type', 'description', 'values': [{'aqlKey', 'name', 'id'?}]}]: filters for queries."""
        if self._presets is None:
            self._presets = self._get('/search/aql/presets')
        return self._presets

    def categories(self):
        """{category id: description}."""
        for p in self.presets():
            if p.get('type') == 'subcat':
                return {v['id']: v['name'] for v in p['values'] if 'id' in v}
        return {}

    def search(self, aql, offset=0, limit=100):
        """Items: {'id', 'category', 'name', 'group', 'handle', 'year', 'rating', 'updated', ...}."""
        return self._get(f'/search/aql/{int(offset)}/{int(limit)}?query=' + urllib.parse.quote(aql)) or []

    def entries(self, item_id, category):
        """Files of an item: [{'id', 'path', 'size', 'date'}]."""
        d = self._get(f'/search/entries/{urllib.parse.quote(str(item_id))}/{int(category)}') or {}
        return d.get('contentEntry', [])

    def download(self, item_id, category, file_id):
        return self._get(f'/search/bin/{urllib.parse.quote(str(item_id))}/{int(category)}/{int(file_id)}', raw=True)


TEXT_FIELDS = (('name', 'Name'), ('group', 'Group'), ('handle', 'Handle'), ('event', 'Event'))
# The Ultimate's preset lines, in its order; the values come from presets().
PRESET_FIELDS = ('category', 'subcat', 'repo', 'type', 'rating', 'date', 'latest', 'sort', 'order')


def build_query(text=None, presets=None, extra=''):
    """AQL from the search form, like the Ultimate's: (name:"x") & (category:games) ...
    text: {field: typed text}; presets: {preset type: aqlKey}."""
    parts = []
    for key, _ in TEXT_FIELDS:
        val = ((text or {}).get(key) or '').replace('"', '').strip()
        if val:
            parts.append(f'({key}:"{val}")')
    for key in PRESET_FIELDS:
        val = ((presets or {}).get(key) or '').replace('"', '').strip()
        if val:
            parts.append(f'({key}:{val})')
    if extra.strip():
        parts.append(extra.strip())
    return ' & '.join(parts)
