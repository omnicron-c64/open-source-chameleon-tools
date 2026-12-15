"""ChamGUI - Turbo Chameleon 64 manager (Tkinter).

Phase 1: device status, slot list, start cores, flash .rbf files with an
automatic backup and a verify pass, slot and full-flash backups, restore,
history log.
"""
import os
import queue
import subprocess
import sys
import time
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk

from . import a64tab, abouttab, c64tab, consoletab, device, hostlink, kawaritab, library, sdtab, sidtab
from .device import SLOT_SIZE, FLASH_SIZE, CONFIG_OFFSET, ChacoError, chaco
from .store import Store, sha256

try:                                    # optional: drag and drop of files
    import tkinterdnd2
except ImportError:
    tkinterdnd2 = None

APP = 'ChamGUI'
POLL_MS = 50
STATUS_EVERY_MS = 3000
LINK_EVERY_MS = 500         # heartbeat for the core0 menu's USB start hand-off


def fmt_size(n):
    return f'{n / 1024:.0f} KB' if n < 1 << 20 else f'{n / (1 << 20):.1f} MB'


class App:
    def __init__(self, root):
        self.root = root
        self.store = Store()
        self.store.backup_fingerprints()
        self.lib = library.Library(self.store.root)
        self.dev = device.Device()
        self.slot_fps = [None] * 16       # fingerprint per slot from the last scan
        self.slot_exact = {}              # slot -> library key confirmed by a full check
        self.changed = set()              # slots whose content changed since the scan before
        self.slots = [None] * 16          # coreinfo per slot (None = empty/unknown)
        self.slots_read = False
        self.slots_saved = None           # time of the saved slot list shown (None = read this session)
        self.slots_updated = None         # when the slot list was last read or changed
        saved = self.store.load_slot_list()
        if saved:
            self.slots, self.slot_fps, self.slots_updated = saved
            self.slots_read = True
            self.slots_saved = self.slots_updated
        self.info = None
        self.dnd = tkinterdnd2
        root.title(APP)
        root.geometry('1060x660')
        root.minsize(820, 520)
        self._build()
        root.after(POLL_MS, self._pump)
        root.after(300, self._poll_status)
        self._beat = 0
        self._link_conn = None            # USB connection the core0 link last ticked on
        self._link_seen = None            # (connection, core start) the core0 check last ran for
        self._link_core0 = False          # whether the core0 menu was running then
        root.after(LINK_EVERY_MS, self._poll_link)
        self.say(f'{APP} ready. Data folder: {self.store.root}')
        if tkinterdnd2 is None:
            self.say('Drag and drop is off (optional package tkinterdnd2 not installed); use the buttons.')

    # ================================================================= layout ====
    def _build(self):
        top = ttk.Frame(self.root, padding=(8, 6))
        top.pack(fill='x')
        self.conn_var = tk.StringVar(value='Looking for the Chameleon...')
        ttk.Label(top, textvariable=self.conn_var, font=('Segoe UI', 10, 'bold')).pack(side='left')
        self.busy_var = tk.StringVar(value='')
        self.prog = ttk.Progressbar(top, length=220, mode='determinate')
        self.prog.pack(side='right')
        ttk.Label(top, textvariable=self.busy_var).pack(side='right', padx=8)

        pan = ttk.PanedWindow(self.root, orient='vertical')
        pan.pack(fill='both', expand=True, padx=8, pady=(0, 8))
        self.nb = ttk.Notebook(pan)
        pan.add(self.nb, weight=4)
        logf = ttk.Frame(pan)
        pan.add(logf, weight=1)
        self.logbox = tk.Text(logf, height=7, wrap='word', state='disabled', font=('Consolas', 9))
        sb = ttk.Scrollbar(logf, command=self.logbox.yview)
        self.logbox.configure(yscrollcommand=sb.set)
        self.logbox.pack(side='left', fill='both', expand=True)
        sb.pack(side='right', fill='y')

        self._build_slots()
        self._build_library()
        self.c64 = c64tab.C64Tab(self, self.nb)
        self.kawari = kawaritab.KawariTab(self, self.nb)
        self.console = consoletab.ConsoleTab(self, self.nb)
        self.sd = sdtab.SDTab(self, self.nb)
        self.sid = sidtab.SidTab(self, self.nb)
        self.a64 = a64tab.A64Tab(self, self.nb)
        self._build_backups()
        self._build_device()
        self._build_history()
        self.about = abouttab.AboutTab(self, self.nb)

    def _buttons(self, parent, spec):
        bar = ttk.Frame(parent)
        bar.pack(fill='x', pady=(0, 6))
        out = {}
        for text, cmd in spec:
            if text is None:
                ttk.Separator(bar, orient='vertical').pack(side='left', fill='y', padx=6)
                continue
            b = ttk.Button(bar, text=text, command=cmd)
            b.pack(side='left', padx=(0, 4))
            out[text] = b
        return bar, out

    # --- Slots tab ------------------------------------------------------------------
    def _build_slots(self):
        f = ttk.Frame(self.nb, padding=8)
        self.nb.add(f, text='Slots')
        self._buttons(f, [
            ('Read slot list', self.read_slots),
            ('Start', self.start_selected),
            ('Menu (slot 0)', lambda: self.start_slot(0)),
            (None, None),
            ('Flash .rbf...', self.flash_dialog),
            ('Back up slot', self.backup_selected),
            ('Erase slot...', self.erase_selected),
            (None, None),
            ('Full check...', self.full_check_selected),
        ])
        self.slot_list_var = tk.StringVar()
        ttk.Label(f, textvariable=self.slot_list_var, foreground='#555').pack(anchor='w', pady=(4, 2))
        cols = ('slot', 'name', 'core', 'rom', 'ident', 'flashed', 'backup')
        self.slot_tv = ttk.Treeview(f, columns=cols, show='headings', height=16, selectmode='browse')
        for c, t, w, a in (('slot', 'Slot', 40, 'center'), ('name', 'Core name', 220, 'w'),
                           ('core', 'Core', 65, 'e'), ('rom', 'ROM data', 70, 'e'),
                           ('ident', 'Identified as', 330, 'w'), ('flashed', 'Flashed here', 115, 'w'),
                           ('backup', 'Latest backup', 115, 'w')):
            self.slot_tv.heading(c, text=t)
            self.slot_tv.column(c, width=w, anchor=a, stretch=(c in ('name', 'ident')))
        self.slot_tv.pack(fill='both', expand=True)
        self.slot_tv.bind('<Double-1>', lambda e: self.start_selected())
        opts = ttk.Frame(f)
        opts.pack(fill='x', pady=(6, 0))
        self.auto_backup_var = tk.BooleanVar(value=self.store.settings.get('auto_backup', True))
        self.restart_var = tk.BooleanVar(value=self.store.settings.get('restart_after_read', True))
        ttk.Checkbutton(opts, text='Back up a slot before writing it', variable=self.auto_backup_var,
                        command=self._save_opts).pack(side='left')
        ttk.Checkbutton(opts, text='Restart the running core after reading flash', variable=self.restart_var,
                        command=self._save_opts).pack(side='left', padx=16)
        self.link_var = tk.BooleanVar(value=self.store.settings.get('core0_usb_start', True))
        ttk.Checkbutton(opts, text='Start the slots the core0 menu asks for', variable=self.link_var,
                        command=self._save_opts).pack(side='left')
        hint = ('Reading or writing flash stops the running core. Writing needs the SD card out. '
                'Double-click a slot to start it. \u2248 = matched by samples, \u2713 = confirmed by a full check.')
        if tkinterdnd2:
            hint += ' Drop an .rbf on a slot to flash it.'
            self.slot_tv.drop_target_register(tkinterdnd2.DND_FILES)
            self.slot_tv.dnd_bind('<<Drop>>', self._drop_on_slots)
        ttk.Label(f, text=hint, foreground='#555').pack(anchor='w', pady=(4, 0))
        self._fill_slots()

    def _save_opts(self):
        self.store.settings['auto_backup'] = bool(self.auto_backup_var.get())
        self.store.settings['restart_after_read'] = bool(self.restart_var.get())
        self.store.settings['core0_usb_start'] = bool(self.link_var.get())
        self.store.save_settings()

    def _identify(self, s):
        fp = self.slot_fps[s]
        if not self.slots_read or self.slots[s] is None or fp is None:
            return ''
        exact = self.slot_exact.get(s)
        libs = self.lib.by_fingerprint(fp)
        if libs:
            e = next((x for x in libs if x['key'] == exact), libs[-1])
            mark = '\u2713' if exact == e['key'] else '\u2248'
            txt = f"{mark} {e['core']}: {e['name']}" + (f" ({e['note']})" if e.get('note') else '')
        else:
            hit = None
            for b in self.store.backups():
                for i, bfp in enumerate(b.get('fps') or []):
                    if bfp == fp:
                        hit = (b, i)
                        break
                if hit:
                    break
            if hit:
                b, i = hit
                where = f"slot {i}" if b['kind'] == 'full' else f"slot {b.get('slot')}"
                txt = f"\u2248 in backup {b['time'][:10]} ({where}); not in library"
            else:
                txt = 'not in library or backups'
        if s in self.changed:
            txt += '  [changed since last scan]'
        return txt

    def _slots_changed(self):
        """The slot list was read or changed by this program: save it with the time."""
        self.slots_saved = None
        try:
            self.slots_updated = self.store.save_slot_list(self.slots, self.slot_fps)
        except OSError as e:
            self.say(f'Could not save the slot list: {e}')

    def _fill_slots(self):
        when = (self.slots_updated or '').replace('T', ' ')[:16]
        if not self.slots_read:
            self.slot_list_var.set('Slot list: not read yet (Read slot list)')
        elif self.slots_saved:
            self.slot_list_var.set(f'Slot list: saved list from {when}; '
                                   'Read slot list to check the cartridge')
        else:
            self.slot_list_var.set(f'Slot list: updated {when}')
        latest = {}
        for e in self.store.backups():
            if e['kind'] == 'slot' and e.get('slot') is not None:
                latest[e['slot']] = e['time'].replace('T', ' ')[:16]
        state = self.lib.slot_state()
        sel = self.selected_slot()
        self.slot_tv.delete(*self.slot_tv.get_children())
        for s in range(16):
            info = self.slots[s]
            if not self.slots_read:
                name, core, rom = '(not read yet)', '', ''
            elif info is None:
                name, core, rom = '(empty)', '', ''
            else:
                name, core, rom = info['name'], fmt_size(info['core_len']), \
                    fmt_size(info['rom_len']) if info['rom_len'] else '-'
            if s == 0 and self.slots_read:
                name += '   [menu]'
            if s == self.dev.last_started:
                name += '   [running]'
            flashed = state.get(str(s), {}).get('flashed', '').replace('T', ' ')[:16]
            self.slot_tv.insert('', 'end', iid=str(s), values=(s, name, core, rom, self._identify(s),
                                                               flashed, latest.get(s, '')))
        if sel is not None:
            self.slot_tv.selection_set(str(sel))
        if hasattr(self, 'lib_tv'):
            self._fill_library()

    def selected_slot(self):
        sel = self.slot_tv.selection() if hasattr(self, 'slot_tv') else ()
        return int(sel[0]) if sel else None

    def _need_slot(self):
        s = self.selected_slot()
        if s is None:
            messagebox.showinfo(APP, 'Select a slot first.')
        return s

    # --- Library tab -----------------------------------------------------------------
    def _build_library(self):
        f = ttk.Frame(self.nb, padding=8)
        self.nb.add(f, text='Library')
        self._buttons(f, [
            ('Add .rbf files...', self.lib_add_files),
            (None, None),
            ('Flash to slot...', self.lib_flash),
            ('Edit...', self.lib_edit),
            ('Remove', self.lib_remove),
            (None, None),
            ('Open folder', lambda: self.open_path(self.lib.dir)),
        ])
        cols = ('name', 'added', 'size', 'rom', 'slots', 'note')
        self.lib_tv = ttk.Treeview(f, columns=cols, show='tree headings', selectmode='browse')
        self.lib_tv.heading('#0', text='Core')
        self.lib_tv.column('#0', width=150, stretch=False)
        for c, t, w in (('name', 'Menu name', 230), ('added', 'Added', 130), ('size', 'Size', 70),
                        ('rom', 'ROM data', 70), ('slots', 'In slots', 80), ('note', 'Note', 280)):
            self.lib_tv.heading(c, text=t)
            self.lib_tv.column(c, width=w, anchor='w', stretch=(c in ('name', 'note')))
        self.lib_tv.pack(fill='both', expand=True)
        self.lib_tv.bind('<Double-1>', lambda e: self.lib_edit())
        hint = ('Every core flashed from here is added automatically. Backups tab: "Add cores to library" '
                'fills it from a backup. Slots tab: "Full check" adds a slot\'s core.')
        if tkinterdnd2:
            hint += ' Drop .rbf files here to add them.'
            self.lib_tv.drop_target_register(tkinterdnd2.DND_FILES)
            self.lib_tv.dnd_bind('<<Drop>>', lambda ev: self._lib_add_paths(self.root.tk.splitlist(ev.data)))
        ttk.Label(f, text=hint, foreground='#555', wraplength=1000, justify='left').pack(anchor='w', pady=(4, 0))
        self._fill_library()

    def _fill_library(self):
        sel = self.lib_tv.selection()
        shown = set(self.lib_tv.get_children())
        closed = {i for i in shown if not self.lib_tv.item(i, 'open')}
        self.lib_tv.delete(*self.lib_tv.get_children())
        groups = {}
        for e in self.lib.entries():
            groups.setdefault(e['core'], []).append(e)
        for core in sorted(groups, key=str.lower):
            gid = 'g:' + core
            revs = sorted(groups[core], key=lambda x: x['added'], reverse=True)
            self.lib_tv.insert('', 'end', iid=gid, text=core, open=gid not in closed,
                               values=(f'{len(revs)} revision' + ('s' if len(revs) != 1 else ''), '', '', '', '', ''))
            for e in revs:
                slots = [str(s) for s in range(16) if self.slot_fps[s] == e['fp'] and self.slots[s] is not None]
                self.lib_tv.insert(gid, 'end', iid=e['key'], text='', values=(
                    e['name'], e['added'].replace('T', ' ')[:16], fmt_size(e['size']),
                    fmt_size(e['rom_len']) if e.get('rom_len') else '-', ', '.join(slots), e.get('note', '')))
        for i in sel:
            if self.lib_tv.exists(i):
                self.lib_tv.selection_set(i)

    def _selected_rev(self):
        sel = self.lib_tv.selection()
        e = self.lib.get(sel[0]) if sel and not sel[0].startswith('g:') else None
        if e is None:
            messagebox.showinfo(APP, 'Select a revision (a row under a core) first.')
        return e

    def lib_add_files(self):
        paths = filedialog.askopenfilenames(title='Add cores to the library',
                                            filetypes=[('FPGA cores', '*.rbf'), ('All files', '*.*')])
        if paths:
            self._lib_add_paths(paths)

    def _lib_add_paths(self, paths):
        added = 0
        for path in paths:
            try:
                rbf = open(path, 'rb').read()
            except OSError as ex:
                self.say(f'{path}: {ex}')
                continue
            e, new = self.lib.add(rbf, b'', chaco.core_name_from_path(path), source=os.path.abspath(path))
            added += new
            self.say(f"{os.path.basename(path)}: {'added as' if new else 'already in the library as'} "
                     f"{e['core']} / {e['name']}")
            if new:
                self.history('library add', core=e['core'], name=e['name'], sha256=e['sha256'][:16], source=path)
        self._fill_slots()

    def lib_flash(self):
        e = self._selected_rev()
        if not e:
            return
        slot = simpledialog.askinteger(APP, f"Flash {e['core']} / {e['name']} into which slot?",
                                       initialvalue=self.selected_slot() or 1, minvalue=0, maxvalue=15,
                                       parent=self.root)
        if slot is None:
            return
        try:
            rbf, rom = self.lib.data(e)
        except (OSError, ValueError) as ex:
            messagebox.showerror(APP, str(ex))
            return
        self._flash_core(slot, rbf, rom, e['name'], f"library {e['core']} / {e['name']}", e)

    def lib_edit(self):
        e = self._selected_rev()
        if not e:
            return
        core = simpledialog.askstring(APP, 'Core (group for revisions):', initialvalue=e['core'], parent=self.root)
        if core is None:
            return
        name = simpledialog.askstring(APP, 'Menu name used when flashing:', initialvalue=e['name'], parent=self.root)
        if name is None:
            return
        note = simpledialog.askstring(APP, 'Note:', initialvalue=e.get('note', ''), parent=self.root)
        if note is None:
            return
        self.lib.update(e['key'], core=core.strip() or e['core'], name=name.strip()[:63] or e['name'], note=note)
        self._fill_slots()

    def lib_remove(self):
        e = self._selected_rev()
        if e and messagebox.askyesno(APP, f"Remove {e['core']} / {e['name']} from the library?\n\n"
                                          'Its files are moved to library/deleted, not erased.'):
            self.lib.remove(e['key'])
            self.history('library remove', core=e['core'], name=e['name'], sha256=e['sha256'][:16])
            self._fill_slots()

    # --- Backups tab -----------------------------------------------------------------
    def _build_backups(self):
        f = ttk.Frame(self.nb, padding=8)
        self.nb.add(f, text='Backups')
        self._buttons(f, [
            ('Back up whole flash', self.backup_full),
            ('Import backup file...', self.import_backup),
            (None, None),
            ('Restore...', self.restore_selected),
            ('Add cores to library', self.backup_to_library),
            ('Edit note...', self.note_selected),
            ('Delete', self.delete_selected),
            (None, None),
            ('Open folder', lambda: self.open_path(self.store.backup_dir)),
        ])
        cols = ('time', 'kind', 'content', 'size', 'note')
        self.bk_tv = ttk.Treeview(f, columns=cols, show='headings', selectmode='browse')
        for c, t, w in (('time', 'Time', 150), ('kind', 'Kind', 80), ('content', 'Content', 330),
                        ('size', 'Size', 70), ('note', 'Note', 260)):
            self.bk_tv.heading(c, text=t)
            self.bk_tv.column(c, width=w, anchor='w', stretch=(c in ('content', 'note')))
        self.bk_tv.pack(fill='both', expand=True)
        ttk.Label(f, text='A full backup takes about 17 minutes, a slot about 1 minute. '
                         'Before every flash write the slot is backed up automatically (see Slots).',
                  foreground='#555').pack(anchor='w', pady=(4, 0))
        self._fill_backups()

    def _fill_backups(self):
        self.bk_tv.delete(*self.bk_tv.get_children())
        for e in reversed(self.store.backups()):
            names = e.get('names') or []
            if e['kind'] == 'full':
                content = f'{sum(1 for n in names if n)} cores: ' + ', '.join(
                    f'{i}:{n}' for i, n in enumerate(names) if n)[:200]
            else:
                where = f"slot {e['slot']}" if e.get('slot') is not None else 'slot image'
                content = f"{where}: {names[0] if names and names[0] else '(empty or unknown)'}"
            self.bk_tv.insert('', 'end', iid=e['id'], values=(
                e['time'].replace('T', ' '), e['kind'], content, fmt_size(e['size']), e.get('note', '')))

    def _selected_backup(self):
        sel = self.bk_tv.selection()
        if not sel:
            messagebox.showinfo(APP, 'Select a backup first.')
            return None
        return next((e for e in self.store.backups() if e['id'] == sel[0]), None)

    # --- Device tab ------------------------------------------------------------------
    def _build_device(self):
        f = ttk.Frame(self.nb, padding=8)
        self.nb.add(f, text='Device')
        self._buttons(f, [
            ('Refresh', lambda: self.refresh_device(False)),
            ('Read flash ID (stops core)', lambda: self.refresh_device(True)),
            (None, None),
            ('Start menu (slot 0)', lambda: self.start_slot(0)),
            ('Stop core (reset FPGA)', self.reset_fpga),
            (None, None),
            ('Open data folder', lambda: self.open_path(self.store.root)),
        ])
        self.dev_text = tk.Text(f, height=14, wrap='word', font=('Consolas', 10), state='disabled')
        self.dev_text.pack(fill='both', expand=True)
        notes = (
            'Notes\n'
            '- While USB is connected the Chameleon\'s own menu cannot start cores '
            '(red screen). Start cores here instead.\n'
            '- Writing flash is refused while an SD card is detected. Put the card back '
            'afterwards: most cores need it.\n'
            '- Reading or writing flash stops the running core.\n'
            '- Only one program can use the USB connection: close ChaCo, chacocmd and '
            'ChamModem while this is open.')
        ttk.Label(f, text=notes, justify='left', foreground='#444', wraplength=900).pack(anchor='w', pady=(8, 0))

    def _show_device(self):
        i = self.info
        if not i:
            return
        st = i['status']
        lines = [
            f"Firmware version   {i['firmware']:02x}",
            f"SD card            {'inserted' if i['sd'] else 'not inserted'}",
            f"FPGA (cmd 23h)     {i['state23']:02x}  "
            f"({'core running' if i['state23'] == 0xFF else 'held in reset / no core' if i['state23'] == 0x02 else 'unknown'})",
            f"Status bytes       SPI {st['spi_register']:02x}, FPGA {st['fpga_status']:02x}, "
            f"bricked {st['bricked_status']:02x}",
            f"Last started slot  {self.dev.last_started if self.dev.last_started is not None else 'unknown'}",
        ]
        if 'flash_id' in i:
            lines.append(f"Flash ID           manufacturer {i['flash_id'][0]:02x}, device {i['flash_id'][1]:02x}")
        self.dev_text.configure(state='normal')
        self.dev_text.delete('1.0', 'end')
        self.dev_text.insert('end', '\n'.join(lines))
        self.dev_text.configure(state='disabled')

    # --- History tab -----------------------------------------------------------------
    def _build_history(self):
        f = ttk.Frame(self.nb, padding=8)
        self.nb.add(f, text='History')
        self._buttons(f, [('Refresh', self._fill_history),
                          ('Open log file', lambda: self.open_path(self.store.history_path))])
        cols = ('time', 'action', 'result', 'detail')
        self.hist_tv = ttk.Treeview(f, columns=cols, show='headings')
        for c, t, w in (('time', 'Time', 150), ('action', 'Action', 160), ('result', 'Result', 70),
                        ('detail', 'Detail', 520)):
            self.hist_tv.heading(c, text=t)
            self.hist_tv.column(c, width=w, anchor='w', stretch=(c == 'detail'))
        self.hist_tv.pack(fill='both', expand=True)
        # add='+': the Assembly64 and SD card tabs have their own handlers on this event
        self.nb.bind('<<NotebookTabChanged>>', lambda e: self._fill_history(), add='+')
        self._fill_history()

    def _fill_history(self):
        self.hist_tv.delete(*self.hist_tv.get_children())
        for r in reversed(self.store.history()):
            detail = ', '.join(f'{k}={v}' for k, v in r.items() if k not in ('time', 'action', 'ok'))
            self.hist_tv.insert('', 'end', values=(r['time'].replace('T', ' '), r['action'],
                                                   'ok' if r.get('ok') else 'FAILED', detail))

    # ================================================================ plumbing ===
    def say(self, msg):
        self.logbox.configure(state='normal')
        self.logbox.insert('end', time.strftime('%H:%M:%S ') + msg + '\n')
        self.logbox.see('end')
        self.logbox.configure(state='disabled')

    def history(self, action, ok=True, **detail):
        self.store.log(action, ok, **detail)

    def run(self, name, fn, done=None, failed=None, quiet=False, light=False):
        """Long jobs are refused while anything else runs; light ones (quick C64 reads
        and writes) wait in the queue unless a long job is running."""
        busy = self.dev.heavy_busy() if light else self.dev.user_busy()
        if not quiet and busy:
            messagebox.showinfo(APP, 'Busy with another operation; try again when it has finished.')
            return
        self.dev.submit(name, fn, done, failed, quiet, light)

    def _pump(self):
        try:
            while True:
                ev = self.dev.events.get_nowait()
                kind = ev[0]
                if kind == 'connected':
                    self.say('Chameleon connected.')
                elif kind == 'disconnected':
                    self.say('Chameleon disconnected; reconnecting when it answers again.')
                    self.conn_var.set('Chameleon not connected')
                    self.info = None
                elif kind == 'begin':
                    self.busy_var.set(ev[1] + '...')
                    self.prog.configure(value=0, maximum=1)
                    self.say(ev[1] + '...')
                elif kind == 'end':
                    self.busy_var.set('')
                    self.prog.configure(value=0)
                elif kind == 'progress':
                    label, done, total = ev[1], ev[2], ev[3]
                    self.busy_var.set(f'{label} {100 * done // max(total, 1)}%')
                    self.prog.configure(maximum=max(total, 1), value=done)
                elif kind == 'result':
                    job, result = ev[1], ev[2]
                    if job.done:
                        job.done(result)
                elif kind == 'error':
                    job, msg, detail = ev[1], ev[2], ev[3]
                    if job.quiet:
                        if 'no Chameleon' in msg:
                            self.conn_var.set('Chameleon not connected (plug in USB; close other USB tools)')
                    else:
                        self.say(f'{job.name}: ERROR: {msg}')
                        if detail:
                            self.say(detail.strip())
                        messagebox.showerror(APP, f'{job.name} failed:\n\n{msg}')
                    if job.failed:
                        job.failed(msg)
        except queue.Empty:
            pass
        except Exception as e:      # keep the GUI alive, but show the problem
            self.say(f'internal error: {e!r}')
        self.root.after(POLL_MS, self._pump)

    def _poll_status(self):
        if self.dev.idle():
            self.run('status', lambda ch, p: device.device_info(ch), done=self._got_info, quiet=True)
        self.root.after(STATUS_EVERY_MS, self._poll_status)

    def _poll_link(self):
        """Tell a running core0 menu that ChamGUI is here, and start the slot it asks for
        (a core the menu starts itself with the USB cable in only gives a black screen)."""
        ch_now = self.dev.ch
        # Reading C64 RAM over USB disturbs the picture of a running program on some cores
        # (seen on Kawari), so the RAM check runs once per connection and core start, and
        # the heartbeat only goes on while that check found the core0 menu.
        when = (self.dev.conn_id, ch_now.core_gen) if ch_now is not None else None
        if ch_now is not None and self.dev.idle() and (self._link_core0 or when != self._link_seen):
            self._beat = (self._beat + 1) & 0xFF
            on = bool(self.link_var.get())

            def job(ch, p, beat=self._beat):
                fresh = self._link_conn != self.dev.conn_id
                self._link_conn = self.dev.conn_id
                self._link_seen = (self.dev.conn_id, ch.core_gen)
                r = hostlink.tick(ch, beat, on, fresh)
                self._link_core0 = r is not None
                if r and r.get('slot'):
                    r['size'] = ch.start_core(r['slot'])
                    self.dev.last_started = r['slot']
                return r
            self.run('core0 link', job, done=self._link_done, quiet=True, light=True)
        self.root.after(LINK_EVERY_MS, self._poll_link)

    def _link_done(self, r):
        if not r or 'asked' not in r:
            return
        slot = r['asked']
        if r.get('stale'):
            self.say(f'Ignored an old request from the core0 menu for slot {slot} '
                     '(made while ChamGUI was not connected).')
        elif r.get('slot'):
            name = self.slots[slot]['name'] if 0 <= slot < len(self.slots) and self.slots[slot] else ''
            self.say(f'The core0 menu asked for slot {slot}: started {name}'.rstrip() + '.')
            self.history('start', slot=slot, name=name, via='core0 menu')
            self._fill_slots()
        elif r['answer'] == hostlink.ANS_OFF:
            self.say(f'The core0 menu asked for slot {slot}; not started (the option is off).')
        else:
            self.say(f'The core0 menu asked for slot {slot}; refused.')

    def _got_info(self, info):
        keep = self.info.get('flash_id') if self.info else None
        self.info = info
        if keep and 'flash_id' not in info:
            info['flash_id'] = keep
        state = 'core running' if info['state23'] == 0xFF else 'no core running'
        run = f', slot {self.dev.last_started}' if self.dev.last_started is not None and info['state23'] == 0xFF else ''
        self.conn_var.set(f"Chameleon connected: firmware {info['firmware']:02x}, "
                          f"SD card {'in' if info['sd'] else 'out'}, {state}{run}")
        self._show_device()

    @staticmethod
    def open_path(path):
        if not os.path.exists(path):
            if path.endswith('.jsonl'):
                open(path, 'a').close()
            else:
                os.makedirs(path, exist_ok=True)
        if sys.platform.startswith('win'):
            os.startfile(path)  # noqa: S606
        elif sys.platform == 'darwin':
            subprocess.Popen(['open', path])
        else:
            subprocess.Popen(['xdg-open', path])

    def _restart_after(self, ch):
        """After reading flash, start the core that ran before (if known and wanted)."""
        if self.store.settings.get('restart_after_read') and self.dev.last_started is not None:
            ch.start_core(self.dev.last_started)
            return self.dev.last_started
        return None

    # ================================================================= actions ===
    def refresh_device(self, with_flash_id):
        if with_flash_id and not messagebox.askyesno(APP, 'Reading the flash ID stops the running core. Continue?'):
            return

        def job(ch, p):
            info = device.device_info(ch, with_flash_id)
            if with_flash_id:
                self._restart_after(ch)
            return info
        self.run('Reading device status', job, done=self._got_info)

    def reset_fpga(self):
        def job(ch, p):
            ch.fpga_reset(force=True)
            self.dev.last_started = None
        self.run('Stopping the core', job, done=lambda r: (self.history('stop core'), self._fill_slots()))

    def start_slot(self, slot):
        def job(ch, p):
            size = ch.start_core(slot)
            self.dev.last_started = slot
            return size

        def done(size):
            name = self.slots[slot]['name'] if self.slots[slot] else ''
            self.say(f'Started slot {slot} {name} ({size} bytes).')
            self.history('start', slot=slot, name=name)
            self._fill_slots()
        self.run(f'Starting slot {slot}', job, done=done)

    def start_selected(self):
        s = self._need_slot()
        if s is not None:
            self.start_slot(s)

    def read_slots(self):
        if self.info and self.info['state23'] == 0xFF and self.dev.last_started is None:
            if not messagebox.askyesno(APP, 'A core is running, but this program did not start it, so it '
                                            'cannot start it again afterwards.\n\nReading the slot list '
                                            'stops it. Continue?'):
                return

        def job(ch, p):
            table, fps = [], []
            for s in range(16):
                p(s, 16, 'Reading slot list')
                try:
                    info = chaco.read_coreinfo(ch, s)
                except ChacoError:
                    info = None
                table.append(info)
                fps.append(library.device_fingerprint(ch, s, info) if info else None)
            restarted = self._restart_after(ch)
            return table, fps, restarted

        def done(res):
            table, fps, restarted = res
            self.slots, self.slots_read, self.slot_fps = table, True, fps
            self._slots_changed()
            names = [t['name'] if t else '' for t in table]
            self.changed = set(self.lib.record_scan(fps, names))
            for s in list(self.slot_exact):
                if s in self.changed:
                    del self.slot_exact[s]
            self._fill_slots()
            n = sum(1 for t in table if t)
            known = sum(1 for s in range(16) if fps[s] and self.lib.by_fingerprint(fps[s]))
            msg = f'Slot list read: {n} cores, {known} found in the library.'
            if self.changed:
                msg += f" Changed since the last scan: slot {', '.join(map(str, sorted(self.changed)))}."
            if restarted is not None:
                msg += f' Restarted slot {restarted}.'
            self.say(msg)
            self.history('read slot list', cores=n, in_library=known,
                         changed=sorted(self.changed) or None)
        self.run('Reading slot list', job, done=done)

    def full_check_selected(self):
        s = self._need_slot()
        if s is None:
            return
        info = self.slots[s] if self.slots_read else None
        if info is None:
            messagebox.showinfo(APP, 'Read the slot list first; the selected slot must hold a core.')
            return
        secs = (info['core_len'] + info['rom_len']) // 15000 + 1
        if not messagebox.askyesno(APP, f"Read the whole core in slot {s} ({info['name']}) and compare it "
                                        f'with the library?\n\nThis takes about {secs} seconds and stops '
                                        'the running core.'):
            return

        def job(ch, p):
            base = s * SLOT_SIZE
            stored = device.read_range(ch, base + info['core_off'], info['core_len'], p, f'Reading slot {s} core')
            rom = b''
            if info['rom_len']:
                rom = device.read_range(ch, base + info['rom_off'], info['rom_len'], p, f'Reading slot {s} ROM data')
            self._restart_after(ch)
            return stored.translate(chaco.REV), rom

        def done(res):
            rbf, rom = res
            key = library.Library.key_for(rbf, rom)
            e = self.lib.get(key)
            if e:
                self.slot_exact[s] = key
                self.say(f"Slot {s}: exact match with library {e['core']} / {e['name']}.")
                self.history('full check', slot=s, result='exact match', core=e['core'], name=e['name'])
            else:
                self.history('full check', slot=s, result='not in library', sha256=sha256(rbf)[:16])
                if messagebox.askyesno(APP, f"The core in slot {s} ({info['name']}) is not in the library."
                                            '\n\nAdd it?'):
                    e, _ = self.lib.add(rbf, rom, info['name'], source=f'slot {s}')
                    self.slot_exact[s] = e['key']
                    self.say(f"Slot {s} added to the library as {e['core']} / {e['name']}.")
                    self.history('library add', core=e['core'], name=e['name'], sha256=e['sha256'][:16],
                                 source=f'slot {s}')
            self._fill_slots()
        self.run(f'Checking slot {s}', job, done=done)

    # --- backups -----------------------------------------------------------------
    def _backup_slot_job(self, slot, note):
        def job(ch, p):
            data = device.read_range(ch, slot * SLOT_SIZE, SLOT_SIZE, p, f'Backing up slot {slot}')
            entry = self.store.add_backup(data, 'slot', slot, note)
            self._restart_after(ch)
            return entry
        return job

    def backup_selected(self):
        s = self._need_slot()
        if s is None:
            return
        note = simpledialog.askstring(APP, f'Note for the backup of slot {s} (optional):', parent=self.root) or ''

        def done(entry):
            self.say(f"Slot {s} backed up to {entry['file']}.")
            self.history('backup slot', slot=s, file=entry['file'], sha256=entry['sha256'][:16])
            self._fill_backups()
            self._fill_slots()
        self.run(f'Backing up slot {s}', self._backup_slot_job(s, note), done=done,
                 failed=lambda m: self.history('backup slot', False, slot=s, error=m))

    def backup_full(self):
        if not messagebox.askyesno(APP, 'Back up the whole 16 MB flash?\n\nThis takes about 17 minutes. '
                                        'The running core stops while the flash is read.'):
            return
        note = simpledialog.askstring(APP, 'Note for this backup (optional):', parent=self.root) or ''

        def job(ch, p):
            data = device.read_range(ch, 0, FLASH_SIZE, p, 'Backing up whole flash')
            entry = self.store.add_backup(data, 'full', None, note)
            self._restart_after(ch)
            return entry

        def done(entry):
            self.say(f"Whole flash backed up to {entry['file']} (sha256 {entry['sha256'][:16]}...).")
            self.history('backup full', file=entry['file'], sha256=entry['sha256'][:16])
            self._fill_backups()
        self.run('Backing up whole flash', job, done=done,
                 failed=lambda m: self.history('backup full', False, error=m))

    def backup_to_library(self):
        e = self._selected_backup()
        if not e:
            return
        try:
            data = self.store.backup_data(e)
        except (OSError, ValueError) as ex:
            messagebox.showerror(APP, str(ex))
            return
        added, known = [], 0
        for i in range(len(data) // SLOT_SIZE):
            core = library.extract_core(data, i * SLOT_SIZE)
            if core is None:
                continue
            rbf, rom, name = core
            where = f"slot {i}" if e['kind'] == 'full' else f"slot {e.get('slot')}"
            le, new = self.lib.add(rbf, rom, name, source=f"backup {e['file']} {where}")
            if new:
                added.append(f"{le['core']} / {le['name']}")
            else:
                known += 1
        self.history('library from backup', file=e['file'], added=len(added), already=known)
        self.say(f"From {e['file']}: {len(added)} cores added to the library, {known} already there."
                 + (' Added: ' + ', '.join(added) if added else ''))
        self._fill_slots()
        self.nb.select(1)

    def import_backup(self):
        path = filedialog.askopenfilename(title='Import a flash or slot image',
                                          filetypes=[('Flash images', '*.bin *.img'), ('All files', '*.*')])
        if not path:
            return
        try:
            e = self.store.import_backup(path)
        except (OSError, ValueError) as ex:
            messagebox.showerror(APP, str(ex))
            return
        self.say(f"Imported {os.path.basename(path)} as a {e['kind']} backup.")
        self.history('import backup', file=e['file'], source=path)
        self._fill_backups()

    def note_selected(self):
        e = self._selected_backup()
        if not e:
            return
        note = simpledialog.askstring(APP, 'Note:', initialvalue=e.get('note', ''), parent=self.root)
        if note is not None:
            self.store.set_note(e['id'], note)
            self._fill_backups()

    def delete_selected(self):
        e = self._selected_backup()
        if not e:
            return
        if messagebox.askyesno(APP, f"Remove backup {e['file']} from the list?\n\n"
                                    'The file is moved to backups/deleted, not erased.'):
            self.store.delete_backup(e['id'])
            self.history('delete backup', file=e['file'])
            self._fill_backups()

    # --- writing flash -------------------------------------------------------------
    def _confirm_write(self, slot, what):
        cur = self.slots[slot]['name'] if self.slots_read and self.slots[slot] else \
            ('(empty)' if self.slots_read else '(slot list not read)')
        msg = f'{what}\n\nSlot {slot} now holds: {cur}\n'
        if self.auto_backup_var.get():
            msg += '\nThe slot is backed up first (about 1 minute).'
        else:
            msg += '\nAutomatic backup is OFF.'
        msg += '\n\nThe SD card must be out. Continue?'
        if not messagebox.askyesno(APP, msg, icon='warning'):
            return False
        if slot == 0:
            ans = simpledialog.askstring(APP, 'Slot 0 is the menu core the Chameleon starts at power-on.\n'
                                              'Type SLOT0 to write it anyway:', parent=self.root)
            if (ans or '').strip().upper() != 'SLOT0':
                return False
        return True

    def _write_job(self, slot, img, label, start_after=False):
        auto = bool(self.auto_backup_var.get())

        def job(ch, p):
            device.require_no_sd(ch)
            device.menu_first(ch)
            self.dev.last_started = None
            backup = None
            if auto:
                data = device.read_range(ch, slot * SLOT_SIZE, SLOT_SIZE, p, f'Backing up slot {slot}')
                backup = self.store.add_backup(data, 'slot', slot, f'automatic, before: {label}')
            device.write_and_verify(ch, img, slot * SLOT_SIZE, p)
            if start_after:
                ch.start_core(slot)
                self.dev.last_started = slot
            return backup
        return job

    def flash_dialog(self, path=None, slot=None):
        slot = self._need_slot() if slot is None else slot
        if slot is None:
            return
        if not path:
            path = filedialog.askopenfilename(title=f'Core to flash into slot {slot}',
                                              filetypes=[('FPGA cores', '*.rbf'), ('All files', '*.*')])
        if not path:
            return
        try:
            rbf = open(path, 'rb').read()
        except OSError as e:
            messagebox.showerror(APP, str(e))
            return
        if len(rbf) < 0x10000 or not path.lower().endswith('.rbf'):
            if not messagebox.askyesno(APP, f'{os.path.basename(path)} does not look like an .rbf core. Flash anyway?'):
                return
        known = self.lib.get(library.Library.key_for(rbf, b''))
        self._flash_core(slot, rbf, b'', known['name'] if known else chaco.core_name_from_path(path),
                         os.path.basename(path), known, source=os.path.abspath(path))

    def _flash_core(self, slot, rbf, rom, default_name, label, lib_entry=None, source=''):
        name = simpledialog.askstring(APP, 'Core name shown in the Chameleon menu:',
                                      initialvalue=default_name, parent=self.root)
        if name is None:
            return
        name = name.strip()[:63] or default_name
        try:
            img, used = chaco.build_slot_image(rbf, rom, name)
        except ChacoError as e:
            messagebox.showerror(APP, str(e))
            return
        if used > CONFIG_OFFSET:
            messagebox.showerror(APP, 'The core is too large: it would overwrite the slot\'s configuration block.')
            return
        ln = (used + 0xFFFF) & ~0xFFFF
        extra = f' with {fmt_size(len(rom))} ROM data' if rom else ''
        if not self._confirm_write(slot, f'Flash {label} ({fmt_size(len(rbf))}{extra}) into slot {slot} as "{name}"?'):
            return
        start_after = messagebox.askyesno(APP, f'Start slot {slot} after flashing?')
        if lib_entry is None:
            lib_entry, new = self.lib.add(rbf, rom, name, source=source or label)
            if new:
                self.history('library add', core=lib_entry['core'], name=name, sha256=lib_entry['sha256'][:16],
                             source=source or label)

        def done(backup):
            self.say(f'Slot {slot}: {name} flashed and verified.'
                     + (f" Previous content saved as {backup['file']}." if backup else ''))
            self.history('flash', slot=slot, name=name, core=lib_entry['core'], source=source or label,
                         sha256=lib_entry['sha256'][:16], backup=backup['file'] if backup else None)
            self.lib.set_slot(slot, lib_entry['fp'], name, flashed=library.now(), key=lib_entry['key'])
            self.slot_fps[slot] = lib_entry['fp']
            self.slot_exact[slot] = lib_entry['key']
            self.changed.discard(slot)
            if self.slots_read:
                self.slots[slot] = library.slot_core_info(img)
                self._slots_changed()
            self._fill_slots()
            self._fill_backups()
        self.run(f'Flashing slot {slot}', self._write_job(slot, img[:ln], f'flash {label}', start_after), done=done,
                 failed=lambda m: self.history('flash', False, slot=slot, name=name, error=m))

    def _drop_on_slots(self, event):
        files = self.root.tk.splitlist(event.data)
        if not files:
            return
        row = self.slot_tv.identify_row(event.y_root - self.slot_tv.winfo_rooty())
        if not row:
            messagebox.showinfo(APP, 'Drop the file on the slot you want to flash.')
            return
        self.slot_tv.selection_set(row)
        self.flash_dialog(files[0], int(row))

    def erase_selected(self):
        s = self._need_slot()
        if s is None or not self._confirm_write(s, f'Erase slot {s}?'):
            return
        img = b'\xff' * SLOT_SIZE

        def done(backup):
            self.say(f'Slot {s} erased.' + (f" Previous content saved as {backup['file']}." if backup else ''))
            self.history('erase slot', slot=s, backup=backup['file'] if backup else None)
            self.lib.set_slot(s, None, '', flashed=library.now())
            self.slot_fps[s] = None
            self.slot_exact.pop(s, None)
            self.changed.discard(s)
            if self.slots_read:
                self.slots[s] = None
                self._slots_changed()
            self._fill_slots()
            self._fill_backups()

        auto = bool(self.auto_backup_var.get())

        def job(ch, p):
            device.require_no_sd(ch)
            device.menu_first(ch)
            self.dev.last_started = None
            backup = None
            if auto:
                data = device.read_range(ch, s * SLOT_SIZE, SLOT_SIZE, p, f'Backing up slot {s}')
                backup = self.store.add_backup(data, 'slot', s, 'automatic, before: erase')
            ch.erase_flash(s * SLOT_SIZE, SLOT_SIZE, lambda d: p(d, 16, 'Erasing'))
            back = device.read_range(ch, s * SLOT_SIZE, SLOT_SIZE, p, 'Verifying')
            if back != img:
                raise ChacoError('slot not blank after erase')
            return backup
        self.run(f'Erasing slot {s}', job, done=done,
                 failed=lambda m: self.history('erase slot', False, slot=s, error=m))

    def restore_selected(self):
        e = self._selected_backup()
        if not e:
            return
        try:
            data = self.store.backup_data(e)
        except (OSError, ValueError) as ex:
            messagebox.showerror(APP, str(ex))
            return
        names = e.get('names') or []
        if e['kind'] == 'full':
            choices = '\n'.join(f'  {i:2d}: {n or "(empty)"}' for i, n in enumerate(names))
            src = simpledialog.askinteger(APP, 'Restore which slot from this full backup?\n\n' + choices +
                                          '\n\nSlot number (0-15):', parent=self.root, minvalue=0, maxvalue=15)
            if src is None:
                return
            slot_data = data[src * SLOT_SIZE:(src + 1) * SLOT_SIZE]
            src_name = names[src] if src < len(names) else ''
        else:
            src = e.get('slot')
            slot_data = data
            src_name = names[0] if names else ''
        target = simpledialog.askinteger(APP, f'Write "{src_name or "(empty)"}" into which slot?',
                                         initialvalue=src if src is not None else 1,
                                         parent=self.root, minvalue=0, maxvalue=15)
        if target is None or not self._confirm_write(target, f'Restore "{src_name or "(empty)"}" '
                                                             f'from the backup of {e["time"]} into slot {target}?'):
            return
        # the whole 1 MB is written (erased runs are skipped quickly), so the target
        # ends up byte for byte like the backup, configuration block included
        if slot_data.count(0xFF) == SLOT_SIZE and not messagebox.askyesno(
                APP, 'That slot is empty in the backup. Erase the target slot instead?'):
            return

        def done(backup):
            self.say(f'Slot {target} restored from {e["file"]}.')
            self.history('restore', slot=target, source=e['file'], source_slot=src, name=src_name,
                         backup=backup['file'] if backup else None)
            fp = library.image_fingerprints(slot_data)[0]
            self.lib.set_slot(target, fp, src_name, flashed=library.now())
            self.slot_fps[target] = fp
            self.slot_exact.pop(target, None)
            self.changed.discard(target)
            if self.slots_read:
                self.slots[target] = library.slot_core_info(slot_data)
                self._slots_changed()
            self._fill_slots()
            self._fill_backups()
        self.run(f'Restoring slot {target}', self._write_job(target, bytes(slot_data), f'restore {e["file"]}'),
                 done=done, failed=lambda m: self.history('restore', False, slot=target, error=m))


C64_FILES = ('.prg', '.d64', '.d71', '.d81', '.g64', '.t64', '.tap', '.crt')


def open_path(app, path, tries=25):
    """Open a file named on the command line ("Open with ChamGUI"): C64 programs,
    disk images and cartridges go to the C64 tab, .sid tunes to the SID player.
    Waits (up to ~5 s) for the start-up status check so the job is not refused as busy."""
    if tries and not app.dev.idle():
        app.root.after(200, open_path, app, path, tries - 1)
        return
    ext = os.path.splitext(path)[1].lower()
    app.say(f'Opening {path}')
    if ext == '.sid':
        app.nb.select(app.sid.frame)
        if app.sid.load_path(path):
            app.sid.play()
    elif ext in C64_FILES:
        app.nb.select(app.c64.frame)
        app.c64.open_file(path)
    else:
        messagebox.showinfo(APP, f'ChamGUI cannot open {os.path.basename(path)}: use a .prg, .d64, .d71, .d81, '
                                 '.g64, .t64, .tap, .crt or .sid file.')


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    paths = [os.path.abspath(a) for a in args if not a.startswith('-')]
    root = tkinterdnd2.TkinterDnD.Tk() if tkinterdnd2 else tk.Tk()
    try:
        ttk.Style(root).theme_use('vista' if sys.platform.startswith('win') else 'clam')
    except tk.TclError:
        pass
    app = App(root)
    if paths:                             # one file per start; extra names are ignored
        root.after(800, open_path, app, paths[0])
    root.mainloop()


if __name__ == '__main__':
    main()
