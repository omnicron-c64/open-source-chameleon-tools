"""Files the GUI keeps on the PC: flash backups, their index, settings and a history log.

Default folder: ~/ChamFiles/chamgui (override with the CHAMGUI_HOME environment
variable). Layout:
    backups/            *.bin slot or full-flash images
    backups/index.json  one entry per backup
    history.jsonl       one line per action
    settings.json
    slot_list.json      the last slot list read from the cartridge, with its time
"""
import datetime
import hashlib
import json
import os
import shutil

from . import device, library


def home():
    return os.environ.get('CHAMGUI_HOME') or os.path.join(os.path.expanduser('~'), 'ChamFiles', 'chamgui')


def now():
    return datetime.datetime.now().isoformat(timespec='seconds')


def sha256(data):
    return hashlib.sha256(data).hexdigest()


class Store:
    def __init__(self, root=None):
        self.root = root or home()
        self.backup_dir = os.path.join(self.root, 'backups')
        os.makedirs(self.backup_dir, exist_ok=True)
        self.index_path = os.path.join(self.backup_dir, 'index.json')
        self.history_path = os.path.join(self.root, 'history.jsonl')
        self.settings_path = os.path.join(self.root, 'settings.json')
        self.slot_list_path = os.path.join(self.root, 'slot_list.json')
        self.settings = self._load(self.settings_path, {
            'auto_backup': True,       # back up a slot before writing it
            'restart_after_read': True,
            'core0_usb_start': True,   # start the slots the core0 menu asks for
        })

    # --- json helpers ---------------------------------------------------------------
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

    def save_settings(self):
        self._save(self.settings_path, self.settings)

    # --- slot list ----------------------------------------------------------------------
    def save_slot_list(self, slots, fps):
        """The last slot list (coreinfo per slot, None = empty) and when it was updated."""
        out = []
        for info in slots:
            if info is not None:
                info = dict(info, magic=info['magic'].decode('latin-1'))
            out.append(info)
        updated = now()
        self._save(self.slot_list_path, {'updated': updated, 'slots': out, 'fps': list(fps)})
        return updated

    def load_slot_list(self):
        """(slots, fps, updated) as saved, or None."""
        d = self._load(self.slot_list_path, None)
        try:
            slots = [dict(i, magic=i['magic'].encode('latin-1')) if i else None for i in d['slots']]
            fps = list(d['fps'])
            if len(slots) != 16 or len(fps) != 16:
                return None
            return slots, fps, d['updated']
        except (TypeError, KeyError, AttributeError, ValueError):
            return None

    # --- history ----------------------------------------------------------------------
    def log(self, action, ok=True, **detail):
        rec = {'time': now(), 'action': action, 'ok': ok}
        rec.update(detail)
        with open(self.history_path, 'a', encoding='utf-8') as f:
            f.write(json.dumps(rec) + '\n')
        return rec

    def history(self, limit=500):
        try:
            with open(self.history_path, encoding='utf-8') as f:
                lines = f.readlines()[-limit:]
        except OSError:
            return []
        out = []
        for ln in lines:
            try:
                out.append(json.loads(ln))
            except ValueError:
                pass
        return out

    # --- backups ----------------------------------------------------------------------
    def backups(self):
        return self._load(self.index_path, [])

    def _write_index(self, items):
        self._save(self.index_path, items)

    def add_backup(self, data, kind, slot=None, note='', source=None):
        """kind 'slot' (1 MB, slot = its number) or 'full' (16 MB)."""
        stamp = datetime.datetime.now().strftime('%Y%m%d-%H%M%S')
        fname = f'{kind}{"" if slot is None else f"{slot:02d}"}-{stamp}.bin'
        path = os.path.join(self.backup_dir, fname)
        with open(path, 'wb') as f:
            f.write(data)
        entry = {'id': stamp + f'-{kind}{"" if slot is None else slot}', 'time': now(), 'kind': kind,
                 'slot': slot, 'file': fname, 'size': len(data), 'sha256': sha256(data),
                 'names': device.names_from_image(data), 'fps': library.image_fingerprints(data),
                 'note': note}
        if source:
            entry['source'] = source
        items = self.backups()
        items.append(entry)
        self._write_index(items)
        return entry

    def import_backup(self, path, note=''):
        size = os.path.getsize(path)
        if size == device.FLASH_SIZE:
            kind = 'full'
        elif size == device.SLOT_SIZE:
            kind = 'slot'
        else:
            raise ValueError(f'{os.path.basename(path)} is {size} bytes; '
                             'expected a 16 MB flash image or a 1 MB slot')
        data = open(path, 'rb').read()
        return self.add_backup(data, kind, None, note or f'imported from {os.path.basename(path)}',
                               source=os.path.abspath(path))

    def backup_fingerprints(self):
        """Fill in slot fingerprints for backups made before they were recorded."""
        items, changed = self.backups(), False
        for e in items:
            if 'fps' not in e:
                try:
                    e['fps'] = library.image_fingerprints(self.backup_data(e))
                except (OSError, ValueError):
                    e['fps'] = []
                changed = True
        if changed:
            self._write_index(items)
        return items

    def backup_data(self, entry):
        with open(os.path.join(self.backup_dir, entry['file']), 'rb') as f:
            data = f.read()
        if sha256(data) != entry['sha256']:
            raise ValueError(f"backup file {entry['file']} does not match its checksum")
        return data

    def set_note(self, entry_id, note):
        items = self.backups()
        for e in items:
            if e['id'] == entry_id:
                e['note'] = note
        self._write_index(items)

    def delete_backup(self, entry_id):
        items = self.backups()
        keep = [e for e in items if e['id'] != entry_id]
        for e in items:
            if e['id'] == entry_id:
                trash = os.path.join(self.backup_dir, 'deleted')
                os.makedirs(trash, exist_ok=True)
                try:
                    shutil.move(os.path.join(self.backup_dir, e['file']), os.path.join(trash, e['file']))
                except OSError:
                    pass
        self._write_index(keep)
