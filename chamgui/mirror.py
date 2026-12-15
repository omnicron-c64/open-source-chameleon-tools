"""A copy of the SD card on the PC ("mirror"), and what has to go to the card.

The SD card over USB runs at about 13 KB/s, so the card is not copied over USB: the user
copies it with a card reader into a PC folder and points ChamGUI at it. ChamGUI keeps a
manifest of that folder (relative name, size, modification time, and the size and time
each file had when it was last known to be on the card). Files can be saved into the
folder (Assembly64 downloads, programs run or tunes played), optionally sorted into
<category>/<type>/ folders. "Sync to SD" uploads only files that are new or changed since
they were last on the card. Files that are gone from the folder are only deleted on the
card when the user asks for it.

The core writes files with the PC's time at the start of a transfer (it has no clock), so
the card's dates cannot tell which files changed; the manifest does.

The manifest lives in the ChamGUI data folder (sd_mirror.json), not in the mirror, so the
folder stays a plain copy of the card.
"""
import json
import os
import re
import threading
import time

SD_RATE = 13 * 1024                  # bytes per second, each way
MANIFEST = 'sd_mirror.json'
BAD_CHARS = re.compile(r'[\x00-\x1f<>:"/\\|?*]')

# Assembly64 subcategory names -> top folder (checked in order)
CATEGORY_WORDS = (('hvsc', 'Music'), ('music', 'Music'), ('game', 'Games'), ('gamebase', 'Games'),
                  ('oneload', 'Games'), ('demo', 'Demos'), ('intro', 'Intros'), ('128', 'C128'),
                  ('tool', 'Tools'), ('util', 'Tools'), ('mag', 'Mags'), ('graphic', 'Graphics'),
                  ('easyflash', 'Easyflash'), ('chart', 'Charts'), ('bbs', 'BBS'), ('tap', 'Tapes'),
                  ('disc', 'Disks'))


def safe_name(name):
    """A file name the FAT card, Windows and the core (cp437) all take."""
    name = BAD_CHARS.sub('_', name).strip(' .') or 'file'
    name = name.encode('cp437', 'replace').decode('cp437').replace('?', '_')
    return name[:120]


def category_folder(subcat_name):
    low = (subcat_name or '').lower()
    for word, folder in CATEGORY_WORDS:
        if word in low:
            return folder
    return 'Misc'


def sorted_rel(name, subcat=None):
    """Where a file goes when sorting is on: Games/D64/x.d64, Music/HVSC/x.sid, ...
    subcat: the Assembly64 subcategory name, or None for a file from the PC."""
    ext = os.path.splitext(name)[1].lower().lstrip('.') or 'other'
    if subcat is None:
        top = 'Music' if ext == 'sid' else 'Programs'
        typ = 'SID' if ext == 'sid' else ext.upper()
    else:
        top = category_folder(subcat)
        typ = 'HVSC' if ext == 'sid' and 'hvsc' in subcat.lower() else ext.upper()
    return f'{top}/{typ}/{safe_name(name)}'


def scan(folder):
    """{relative path with '/': (size, mtime as int)} of every file in the folder."""
    out = {}
    for root, dirs, files in os.walk(folder):
        dirs[:] = [d for d in dirs if not d.startswith('.') and d != 'System Volume Information']
        for n in files:
            p = os.path.join(root, n)
            try:
                st = os.stat(p)
            except OSError:
                continue
            out[os.path.relpath(p, folder).replace('\\', '/')] = (st.st_size, int(st.st_mtime))
    return out


class Mirror:
    """The manifest. files: {rel: {'size', 'mtime', 'card': [size, mtime] or None}}; 'card' is
    what the file was when it was last known to be on the card."""

    def __init__(self, data_root):
        self.path = os.path.join(data_root, MANIFEST)
        self.lock = threading.Lock()
        self.folder, self.card_dir, self.files, self.baseline = '', '/', {}, None
        try:
            with open(self.path, encoding='utf-8') as fh:
                d = json.load(fh)
            self.folder = d.get('folder', '')
            self.card_dir = d.get('card_dir', '/') or '/'
            self.files = d.get('files', {})
            self.baseline = d.get('baseline')
        except (OSError, ValueError):
            pass

    def save(self):
        with self.lock:
            d = {'folder': self.folder, 'card_dir': self.card_dir, 'baseline': self.baseline, 'files': self.files}
            tmp = self.path + '.tmp'
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            with open(tmp, 'w', encoding='utf-8') as fh:
                json.dump(d, fh, indent=0)
            os.replace(tmp, self.path)

    def set_folder(self, folder, card_dir='/'):
        folder = os.path.abspath(folder) if folder else ''
        card_dir = '/' + card_dir.replace('\\', '/').strip('/') if card_dir.strip('/') else '/'
        if folder != self.folder or card_dir != self.card_dir:
            self.folder, self.card_dir, self.files, self.baseline = folder, card_dir, {}, None
            self.save()

    def card_path(self, rel):
        return self.card_dir.rstrip('/') + '/' + rel

    # ----------------------------------------------------------------- state ---
    def refresh(self):
        """Scan the folder and update sizes and times; returns the scan."""
        now = scan(self.folder) if self.folder and os.path.isdir(self.folder) else {}
        with self.lock:
            for rel, (size, mtime) in now.items():
                e = self.files.setdefault(rel, {'card': None})
                e['size'], e['mtime'] = size, mtime
            for rel in list(self.files):
                if rel not in now:
                    e = self.files[rel]
                    if e.get('card'):
                        e['size'] = e['mtime'] = None      # gone from the PC, still on the card
                    else:
                        del self.files[rel]
        self.save()
        return now

    def mark_baseline(self):
        """The folder is a current copy of the card: every file in it counts as on the card."""
        self.refresh()
        with self.lock:
            for e in self.files.values():
                if e.get('size') is not None:
                    e['card'] = [e['size'], e['mtime']]
            self.baseline = time.strftime('%Y-%m-%d %H:%M:%S')
        self.save()

    def plan(self):
        """{'new': [(rel, size)], 'changed': [(rel, size)], 'gone': [rel], 'bytes', 'seconds'}."""
        self.refresh()
        new, changed, gone = [], [], []
        with self.lock:
            for rel, e in sorted(self.files.items()):
                if e.get('size') is None:
                    gone.append(rel)
                elif not e.get('card'):
                    new.append((rel, e['size']))
                elif e['card'] != [e['size'], e['mtime']]:
                    changed.append((rel, e['size']))
        total = sum(s for _, s in new + changed)
        return {'new': new, 'changed': changed, 'gone': gone, 'bytes': total, 'seconds': total / SD_RATE}

    def mark_on_card(self, rel, size, mtime):
        """rel is on the card as it was with this size and time (stat taken before reading it)."""
        with self.lock:
            e = self.files.setdefault(rel, {})
            e['card'] = [size, int(mtime)]
            if e.get('size') is None:
                e['size'], e['mtime'] = size, int(mtime)

    def forget(self, rel):
        with self.lock:
            self.files.pop(rel, None)

    def summary(self):
        with self.lock:
            on_pc = [e for e in self.files.values() if e.get('size') is not None]
            size = sum(e['size'] for e in on_pc)
        return len(on_pc), size

    # ----------------------------------------------------------------- saving ---
    def save_file(self, data, name, subcat=None, sort=False, from_path=None):
        """Put a file into the folder; returns (relative path, whether it was written).
        A file with the same content already there is not written again; a different
        one with the same name gets ' (2)', ' (3)'... added."""
        if not self.folder:
            raise OSError('no SD card copy folder is set')
        if from_path:
            try:
                if os.path.commonpath([os.path.abspath(from_path), self.folder]) == self.folder:
                    return os.path.relpath(from_path, self.folder).replace('\\', '/'), False
            except ValueError:
                pass                       # another drive
        rel = sorted_rel(name, subcat) if sort else 'ChamGUI/' + safe_name(name)
        stem, ext = os.path.splitext(rel)
        n = 2
        while True:
            p = os.path.join(self.folder, *rel.split('/'))
            if not os.path.exists(p):
                break
            try:
                with open(p, 'rb') as fh:
                    if fh.read() == data:
                        return rel, False
            except OSError:
                pass
            rel = f'{stem} ({n}){ext}'
            n += 1
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, 'wb') as fh:
            fh.write(data)
        st = os.stat(p)
        with self.lock:
            self.files[rel] = {'size': st.st_size, 'mtime': int(st.st_mtime), 'card': None}
        self.save()
        return rel, True
