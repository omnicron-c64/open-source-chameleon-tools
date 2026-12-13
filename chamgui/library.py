"""Build library: every core flashed or added is kept on the PC, grouped by core,
so older revisions can be flashed back and the cores in the flash can be named.

Identifying a slot
    Reading a whole core from flash takes about 30 seconds, so slots are
    identified by a fingerprint: the core length plus four 256-byte samples
    (start, one third, two thirds, end). That takes about a quarter of a second
    per slot. Different builds of a core differ all over the file, so a
    fingerprint match is a reliable hint; "Full check" reads the whole core and
    compares its SHA256 to be certain.

Files (inside the ChamGUI data folder)
    library/<sha16>.rbf         the core, as Quartus wrote it (not bit-reversed)
    library/<sha16>.rom         ROM data stored with it in the slot, if any
    library/index.json          one entry per revision
    slot_state.json             what each slot held the last time it was seen
"""
import datetime
import hashlib
import json
import os
import re

from . import device
from .device import SLOT_SIZE, chaco

SAMPLE = 256


def now():
    return datetime.datetime.now().isoformat(timespec='seconds')


def sample_offsets(core_len):
    if core_len <= SAMPLE:
        return [0]
    return sorted({0, (core_len // 3) & ~31, (2 * core_len // 3) & ~31, (core_len - SAMPLE) & ~31})


def fingerprint(core_len, read):
    """read(offset, n) returns n bytes of the core as stored in flash (bit-reversed)."""
    h = hashlib.sha256(core_len.to_bytes(4, 'big'))
    for o in sample_offsets(core_len):
        h.update(read(o, min(SAMPLE, core_len - o)))
    return h.hexdigest()[:24]


def rbf_fingerprint(rbf):
    stored = rbf.translate(chaco.REV)
    return fingerprint(len(rbf), lambda o, n: stored[o:o + n])


def slot_core_info(img, base=0):
    """coreinfo of the slot starting at img[base], or None."""
    rom_off = int.from_bytes(img[base:base + 3], 'big')
    if not 0x29 < rom_off <= 0xFFFFF:
        return None
    tail = img[base + rom_off - 8:base + rom_off]
    info_off = int.from_bytes(tail[4:8], 'big')
    if not 0x29 < info_off <= 0xFFFFF:
        return None
    info = chaco.parse_coreinfo(img[base + info_off:base + info_off + 0x60])
    if info['magic'] != b'ch64' or not 0 < info['core_len'] <= 0xFFFFF:
        return None
    return info


def image_fingerprints(img):
    """Fingerprint per slot of a 1 MB or 16 MB image (None for empty/unknown slots)."""
    out = []
    for s in range(len(img) // SLOT_SIZE):
        b = s * SLOT_SIZE
        info = slot_core_info(img, b)
        if info is None:
            out.append(None)
            continue
        c = b + info['core_off']
        out.append(fingerprint(info['core_len'], lambda o, n: img[c + o:c + o + n]))
    return out


def extract_core(img, base=0):
    """(rbf, rom, name) of the slot at img[base], or None."""
    info = slot_core_info(img, base)
    if info is None:
        return None
    c = base + info['core_off']
    rbf = img[c:c + info['core_len']].translate(chaco.REV)
    rom = b''
    if info['rom_len']:
        r = base + info['rom_off']
        rom = img[r:r + info['rom_len']]
    return rbf, rom, info['name']


def device_fingerprint(ch, slot, info):
    base = slot * SLOT_SIZE + info['core_off']
    return fingerprint(info['core_len'], lambda o, n: ch.read_flash(base + o, n))


def guess_core(name):
    """'C128 v0-6g3' -> 'C128', 'cpm chameleon64 v05' -> 'cpm': drop trailing words with digits."""
    words = (name or '').replace('_', ' ').split()
    while len(words) > 1 and re.search(r'\d', words[-1]):
        words.pop()
    return ' '.join(words) or 'unknown'


class Library:
    def __init__(self, root):
        self.dir = os.path.join(root, 'library')
        os.makedirs(self.dir, exist_ok=True)
        self.index_path = os.path.join(self.dir, 'index.json')
        self.state_path = os.path.join(root, 'slot_state.json')

    @staticmethod
    def _load(path, default):
        try:
            with open(path, encoding='utf-8') as f:
                return json.load(f)
        except (OSError, ValueError):
            return default

    @staticmethod
    def _save(path, obj):
        tmp = path + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(obj, f, indent=1)
        os.replace(tmp, path)

    # --- revisions ---------------------------------------------------------------------
    def entries(self):
        return self._load(self.index_path, [])

    def get(self, key):
        return next((e for e in self.entries() if e['key'] == key), None)

    def by_fingerprint(self, fp):
        return [e for e in self.entries() if e['fp'] == fp]

    def by_sha(self, sha):
        return [e for e in self.entries() if e['sha256'] == sha]

    @staticmethod
    def key_for(rbf, rom=b''):
        if not rom:
            return hashlib.sha256(rbf).hexdigest()[:16]
        return hashlib.sha256(rbf + b'ROM' + rom).hexdigest()[:16]

    def add(self, rbf, rom=b'', name='', source='', note='', core=None):
        """Add a revision (no-op if the same core+ROM is already there). Returns (entry, new)."""
        sha = hashlib.sha256(rbf).hexdigest()
        key = self.key_for(rbf, rom)
        items = self.entries()
        for e in items:
            if e['key'] == key:
                return e, False
        with open(os.path.join(self.dir, key + '.rbf'), 'wb') as f:
            f.write(rbf)
        if rom:
            with open(os.path.join(self.dir, key + '.rom'), 'wb') as f:
                f.write(rom)
        name = (name or '').strip() or 'unnamed'
        e = {'key': key, 'sha256': sha, 'fp': rbf_fingerprint(rbf), 'core': core or guess_core(name),
             'name': name, 'size': len(rbf), 'rom_len': len(rom), 'added': now(),
             'source': source, 'note': note}
        items.append(e)
        self._save(self.index_path, items)
        return e, True

    def data(self, e):
        rbf = open(os.path.join(self.dir, e['key'] + '.rbf'), 'rb').read()
        if hashlib.sha256(rbf).hexdigest() != e['sha256']:
            raise ValueError(f"library file {e['key']}.rbf does not match its checksum")
        rom = b''
        if e.get('rom_len'):
            rom = open(os.path.join(self.dir, e['key'] + '.rom'), 'rb').read()
        return rbf, rom

    def update(self, key, **fields):
        items = self.entries()
        for e in items:
            if e['key'] == key:
                e.update(fields)
        self._save(self.index_path, items)

    def remove(self, key):
        items = self.entries()
        keep = [e for e in items if e['key'] != key]
        trash = os.path.join(self.dir, 'deleted')
        os.makedirs(trash, exist_ok=True)
        for ext in ('.rbf', '.rom'):
            p = os.path.join(self.dir, key + ext)
            if os.path.exists(p):
                os.replace(p, os.path.join(trash, key + ext))
        self._save(self.index_path, keep)

    def rel_path(self, e):
        return os.path.join(self.dir, e['key'] + '.rbf')

    # --- slot state ----------------------------------------------------------------------
    def slot_state(self):
        return self._load(self.state_path, {})

    def set_slot(self, slot, fp, name, flashed=None, key=None):
        st = self.slot_state()
        rec = st.get(str(slot), {})
        rec.update({'fp': fp, 'name': name, 'seen': now()})
        if flashed:
            rec['flashed'] = flashed
            rec['key'] = key
        elif rec.get('fp') != fp:
            rec.pop('flashed', None)
            rec.pop('key', None)
        st[str(slot)] = rec
        self._save(self.state_path, st)

    def record_scan(self, fps, names):
        """Save a scan; returns the slots whose content changed since the last time."""
        st = self.slot_state()
        changed = []
        for s, (fp, name) in enumerate(zip(fps, names)):
            old = st.get(str(s))
            if old is not None and old.get('fp') != fp:
                changed.append(s)
                old.pop('flashed', None)
                old.pop('key', None)
            rec = old or {}
            rec.update({'fp': fp, 'name': name, 'seen': now()})
            st[str(s)] = rec
        self._save(self.state_path, st)
        return changed
