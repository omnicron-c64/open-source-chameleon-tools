"""The About tab: versions, the Chameleon's state, whether Assembly64 answers, an update
check against the GitHub releases, the data folder, and "Copy diagnostics".

Nothing here polls: the Chameleon is read once when the tab is opened and on Refresh
(no C64 RAM read, which would disturb a running program on some cores), and the network
checks run in a thread at the same moments.
"""
import hashlib
import json
import os
import platform
import re
import sys
import threading
import time
import tkinter as tk
import urllib.request
from tkinter import ttk

from . import __version__, assembly64, device
from .device import chaco

APP = 'ChamGUI'
REPO = 'omnicron-c64/open-source-chameleon-tools'
RELEASES_API = f'https://api.github.com/repos/{REPO}/releases?per_page=30'
RELEASES_PAGE = f'https://github.com/{REPO}/releases'
TAG_PREFIX = 'chamgui-v'


def version_tuple(text):
    """'1.2', 'chamgui-v1.2', '1.2-dev' -> (1, 2); unknown -> ()."""
    m = re.search(r'(\d+(?:\.\d+)*)', text or '')
    return tuple(int(x) for x in m.group(1).split('.')) if m else ()


def latest_release(timeout=10):
    """(tag, name, url, published) of the newest ChamGUI release on GitHub."""
    req = urllib.request.Request(RELEASES_API, headers={'User-Agent': f'ChamGUI/{__version__}',
                                                        'Accept': 'application/vnd.github+json'})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        rels = json.loads(r.read())
    rels = [x for x in rels if x.get('tag_name', '').startswith(TAG_PREFIX)
            and not x.get('draft') and not x.get('prerelease')]
    if not rels:
        return None
    best = max(rels, key=lambda x: version_tuple(x['tag_name']))
    return best['tag_name'], best.get('name') or best['tag_name'], best.get('html_url') or RELEASES_PAGE, \
        (best.get('published_at') or '')[:10]


def update_text(current, latest):
    if latest is None:
        return 'no ChamGUI release found on GitHub'
    tag, name, url, date = latest
    have, new = version_tuple(current), version_tuple(tag)
    if new > have:
        return f'{tag} ({date}) is newer than this version: {url}'
    if new == have and '-' not in current:
        return f'up to date ({tag}, {date})'
    return f'this version is newer than the latest release {tag} ({date})'


def folder_size(path):
    total = files = 0
    for root, _dirs, names in os.walk(path):
        for n in names:
            try:
                total += os.path.getsize(os.path.join(root, n))
                files += 1
            except OSError:
                pass
    return total, files


def human(n):
    for unit in ('bytes', 'KB', 'MB', 'GB'):
        if n < 1024 or unit == 'GB':
            return f'{n:.0f} {unit}' if unit == 'bytes' else f'{n:.1f} {unit}'
        n /= 1024
    return str(n)


def module_id(mod):
    try:
        with open(mod.__file__, 'rb') as fh:
            return hashlib.sha256(fh.read()).hexdigest()[:12]
    except (OSError, AttributeError, TypeError):
        return '?'


class AboutTab:
    def __init__(self, app, nb):
        self.app = app
        self.root = app.root
        f = ttk.Frame(nb, padding=8)
        nb.add(f, text='About')
        self.frame = f
        self.nb = nb
        bar = ttk.Frame(f)
        bar.pack(fill='x', pady=(0, 6))
        ttk.Button(bar, text='Refresh', command=self.refresh).pack(side='left', padx=(0, 4))
        ttk.Button(bar, text='Copy diagnostics', command=self.copy).pack(side='left', padx=(0, 4))
        ttk.Button(bar, text='Open data folder', command=lambda: app.open_path(app.store.root)).pack(side='left',
                                                                                                    padx=(0, 4))
        ttk.Button(bar, text='Releases page', command=self.open_releases).pack(side='left', padx=(0, 4))
        self.text = tk.Text(f, wrap='word', font=('Consolas', 10), state='disabled', height=24)
        self.text.pack(fill='both', expand=True)
        ttk.Label(f, text='ChamGUI is free software (GPL v3): github.com/' + REPO + '. It reads the Chameleon only '
                          'when this tab is opened and on Refresh.',
                  foreground='#555', wraplength=1000, justify='left').pack(anchor='w', pady=(6, 0))
        self.facts = {}
        self.order = []
        nb.bind('<<NotebookTabChanged>>', self._tab_changed, add='+')

    # ------------------------------------------------------------------ data ---
    def _set(self, key, value):
        if key not in self.order:
            self.order.append(key)
        self.facts[key] = value
        self._show()

    def _show(self):
        w = max((len(k) for k in self.order), default=10) + 2
        lines = [f'{k:<{w}}{self.facts[k]}' for k in self.order if self.facts[k]]
        self.text.configure(state='normal')
        self.text.delete('1.0', 'end')
        self.text.insert('end', '\n'.join(lines))
        self.text.configure(state='disabled')

    def diagnostics(self):
        w = max((len(k) for k in self.order), default=10) + 2
        return (f'{APP} diagnostics, {time.strftime("%Y-%m-%d %H:%M:%S")}\n'
                + '\n'.join(f'{k:<{w}}{self.facts[k]}' for k in self.order if self.facts[k]) + '\n')

    def _tab_changed(self, _ev):
        try:
            if self.nb.select() == str(self.frame):
                self.refresh()
        except tk.TclError:
            pass

    ORDER = ('ChamGUI', 'chaco', 'Python', 'System', 'Drag and drop', 'Chameleon', 'SD card', 'Running core',
             'Status bytes', 'Assembly64', 'Updates', 'Data folder', 'Data size')

    def refresh(self):
        self.facts, self.order = {}, []
        for k in self.ORDER:
            self.facts[k] = ''
            self.order.append(k)
        self._static()
        self._device()
        self._network()

    def _static(self):
        try:
            import hid
            hid_v = getattr(hid, '__version__', None) or os.path.basename(getattr(hid, '__file__', '') or '?')
        except ImportError:
            hid_v = 'not installed'
        frozen = getattr(sys, 'frozen', False)
        self._set('ChamGUI', f'{__version__}' + (' (built program)' if frozen else ' (from source)'))
        self._set('chaco', f'chaco.py, sha256 {module_id(chaco)}, USB {chaco.VID:04X}:{chaco.PID:04X}')
        self._set('Python', f'{platform.python_version()} {platform.machine()}, Tk {tk.TkVersion}, hid {hid_v}')
        self._set('System', f'{platform.system()} {platform.release()} ({platform.version()})')
        self._set('Drag and drop', 'on' if self.app.dnd else 'off (tkinterdnd2 not installed)')
        self._set('Data folder', self.app.store.root)
        self._set('Data size', 'counting...')

    def _device(self):
        self._set('Chameleon', 'reading...')

        def job(ch, p):
            return device.device_info(ch)

        def done(info):
            self.app._got_info(info)
            st = info['state23']
            self._set('Chameleon', f"connected, USB firmware {info['firmware']:02x}")
            self._set('SD card', 'inserted' if info['sd'] else 'not inserted (writing flash is allowed)')
            slot = self.app.dev.last_started
            if st != 0xFF:
                core = 'no core running (FPGA in reset)'
            elif slot is None:
                core = 'a core is running (not started by ChamGUI, slot unknown)'
            else:
                name = self.app.slots[slot]['name'] if self.app.slots and self.app.slots[slot] else ''
                core = f'slot {slot}' + (f' "{name}"' if name else '') + ' (started by ChamGUI)'
                if self.app._link_core0:
                    core += ', core0 menu'
            self._set('Running core', core)
            sb = info['status']
            self._set('Status bytes', f"SPI {sb['spi_register']:02x}, FPGA {sb['fpga_status']:02x}, "
                                      f"bricked {sb['bricked_status']:02x}")

        def failed(msg):
            self._set('Chameleon', f'not available ({msg})')
        self.app.run('Reading device status', job, done=done, quiet=True, failed=failed)

    def _network(self):
        self._set('Assembly64', 'checking...')
        self._set('Updates', 'checking...')
        a64 = getattr(self.app, 'a64', None)
        client = a64.client() if a64 else assembly64.Assembly64()
        store_root = self.app.store.root
        out = {}

        def work():
            t = time.time()
            try:
                fresh = assembly64.Assembly64(client.client_id, client.base)
                fresh.presets()
                out['a64'] = f'reachable, {1000 * (time.time() - t):.0f} ms ({client.base}, client id ' \
                             f'"{client.client_id}")'
            except Exception as e:       # noqa: BLE001 - shown as text
                out['a64'] = f'not reachable: {e} ({client.base})'
            try:
                out['upd'] = update_text(__version__, latest_release())
            except Exception as e:       # noqa: BLE001
                out['upd'] = f'could not check GitHub: {getattr(e, "reason", e)}'
            size, n = folder_size(store_root)
            out['size'] = f'{human(size)} in {n} files'
        th = threading.Thread(target=work, daemon=True)
        th.start()

        def poll():
            if th.is_alive():
                self.root.after(150, poll)
                return
            self._set('Assembly64', out['a64'])
            self._set('Updates', out['upd'])
            self._set('Data size', out['size'])
        self.root.after(150, poll)

    # --------------------------------------------------------------- actions ---
    def copy(self):
        self.root.clipboard_clear()
        self.root.clipboard_append(self.diagnostics())
        self.app.say('Diagnostics copied to the clipboard.')

    def open_releases(self):
        import webbrowser
        webbrowser.open(RELEASES_PAGE)
