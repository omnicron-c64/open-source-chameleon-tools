"""Client for the Assembly64 database (hackerswithstyle.se, the "leet" API that the
Ultimate's Assembly 64 search uses; Swagger at https://hackerswithstyle.se/leet/swagger-ui/).

The server only answers client ids it knows (error 464 otherwise). ChamGUI sends the
client id of the selected source; the default source is Assembly64 with the id the
Ultimate Community Edition firmware uses (its config/server.json).

Sources, like the "assembly64" list in UCE's config/server.json: a name, a base URL and a
client id. The paths below the base are the same for every source (/search/aql/...,
/search/aql/presets, /search/entries/..., /search/bin/...), as in UCE's default entry.
ChamGUI sends its own User-Agent, never the Ultimate firmware's ("Assembly Query").
"""
import json
import re
import urllib.error
import urllib.parse
import urllib.request

BASE = 'https://hackerswithstyle.se/leet'
DEFAULT_CLIENT_ID = 'Spiffy'
USER_AGENT = 'ChamGUI'
TIMEOUT = 30
ERRORS = {463: 'the query is not valid AQL', 464: 'the server does not know this client id'}
RUNNABLE = ('.prg', '.d64', '.d71', '.d81', '.t64', '.tap', '.crt', '.sid')


DEFAULT_SOURCE = {'name': 'Assembly64', 'base': BASE, 'client_id': DEFAULT_CLIENT_ID}
REFUSED_CLIENT_IDS = ('ultimate',)          # the Ultimate firmware's own id is not ours to use


class A64Error(Exception):
    pass


def check_source(src):
    """A cleaned copy of a source dict, or A64Error saying what is wrong."""
    name = (src.get('name') or '').strip()
    base = (src.get('base') or '').strip().rstrip('/')
    cid = (src.get('client_id') or '').strip()
    if not name:
        raise A64Error('A source needs a name.')
    if not re.match(r'^https?://[^/\s]+(/\S*)?$', base):
        raise A64Error(f'{name}: the base URL must start with http:// or https://, e.g. {BASE}')
    if not cid:
        raise A64Error(f'{name}: a client id is needed (the server only answers ids it knows).')
    if cid.lower() in REFUSED_CLIENT_IDS:
        raise A64Error(f'{name}: ChamGUI does not use the Ultimate firmware\'s own client id "{cid}".')
    return {'name': name, 'base': base, 'client_id': cid}


def load_sources(settings):
    """The source list from the settings (at least the default source), and the selected name.
    An older ChamGUI kept only a client id ("a64_client_id"): it becomes the default's."""
    out = []
    for s in settings.get('a64_sources') or []:
        try:
            c = check_source(s)
        except A64Error:
            continue
        if all(c['name'] != o['name'] for o in out):
            out.append(c)
    if not out:
        d = dict(DEFAULT_SOURCE)
        old = (settings.get('a64_client_id') or '').strip()
        if old and old.lower() not in REFUSED_CLIENT_IDS:
            d['client_id'] = old
        out.append(d)
    sel = settings.get('a64_source')
    if all(sel != o['name'] for o in out):
        sel = out[0]['name']
    return out, sel


def uce_sources(text):
    """Sources from a UCE config/server.json ({"assembly64": [{name, host, port, client-id,
    url-search, url-patterns, url-entries, url-download}]}). Returns (sources, problems)."""
    try:
        doc = json.loads(text)
    except ValueError as e:
        raise A64Error(f'not a JSON file: {e}') from None
    entries = doc.get('assembly64') if isinstance(doc, dict) else None
    if not isinstance(entries, list):
        raise A64Error('no "assembly64" list in this file (expected UCE\'s config/server.json)')
    out, problems = [], []
    for e in entries:
        name = str(e.get('name') or e.get('host') or '?')
        host, port = str(e.get('host') or ''), int(e.get('port') or 80)
        paths = {k: str(e.get(k) or '') for k in ('url-search', 'url-patterns', 'url-entries', 'url-download')}
        m = re.match(r'^(.*)/search/aql/', paths['url-search'])
        prefix = m.group(1) if m else None
        expect = {'url-patterns': '/search/aql/presets', 'url-entries': '/search/entries',
                  'url-download': '/search/bin'}
        if not host or prefix is None or any(paths[k].rstrip('/') != prefix + v for k, v in expect.items()):
            problems.append(f'{name}: its paths are not laid out like Assembly64\'s; not imported')
            continue
        scheme = 'https' if port == 443 else 'http'
        hostport = host if port in (80, 443) else f'{host}:{port}'
        try:
            out.append(check_source({'name': name, 'base': f'{scheme}://{hostport}{prefix}',
                                     'client_id': e.get('client-id')}))
        except A64Error as ex:
            problems.append(str(ex))
    return out, problems


class Assembly64:
    def __init__(self, client_id=DEFAULT_CLIENT_ID, base=BASE, name='Assembly64'):
        if client_id.strip().lower() in REFUSED_CLIENT_IDS:
            raise A64Error(f'ChamGUI does not use the Ultimate firmware\'s own client id "{client_id}".')
        self.client_id, self.base, self.name = client_id, base.rstrip('/'), name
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
            raise A64Error(f'{self.name}: error {code}' + (f' ({ERRORS[code]})' if code in ERRORS else '')) from None
        except (urllib.error.URLError, OSError) as e:
            raise A64Error(f'{self.name}: {getattr(e, "reason", e)}') from None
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
