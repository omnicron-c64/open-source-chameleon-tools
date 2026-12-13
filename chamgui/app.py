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

from . import device
from .device import SLOT_SIZE, FLASH_SIZE, CONFIG_OFFSET, ChacoError, chaco
from .store import Store, sha256

try:                                    # optional: drag and drop of files
    import tkinterdnd2
except ImportError:
    tkinterdnd2 = None

APP = 'ChamGUI'
POLL_MS = 50
STATUS_EVERY_MS = 3000


def fmt_size(n):
    return f'{n / 1024:.0f} KB' if n < 1 << 20 else f'{n / (1 << 20):.1f} MB'


class App:
    def __init__(self, root):
        self.root = root
        self.store = Store()
        self.dev = device.Device()
        self.slots = [None] * 16          # coreinfo per slot (None = empty/unknown)
        self.slots_read = False
        self.info = None
        root.title(APP)
        root.geometry('980x640')
        root.minsize(820, 520)
        self._build()
        root.after(POLL_MS, self._pump)
        root.after(300, self._poll_status)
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
        self._build_backups()
        self._build_device()
        self._build_history()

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
        ])
        cols = ('slot', 'name', 'core', 'rom', 'backup')
        self.slot_tv = ttk.Treeview(f, columns=cols, show='headings', height=16, selectmode='browse')
        for c, t, w, a in (('slot', 'Slot', 50, 'center'), ('name', 'Core name', 360, 'w'),
                           ('core', 'Core', 90, 'e'), ('rom', 'ROM data', 90, 'e'),
                           ('backup', 'Latest backup', 200, 'w')):
            self.slot_tv.heading(c, text=t)
            self.slot_tv.column(c, width=w, anchor=a, stretch=(c == 'name'))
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
        hint = ('Reading or writing flash stops the running core. '
                'Writing needs the SD card out. Double-click a slot to start it.')
        if tkinterdnd2:
            hint += ' Drop an .rbf on a slot to flash it.'
            self.slot_tv.drop_target_register(tkinterdnd2.DND_FILES)
            self.slot_tv.dnd_bind('<<Drop>>', self._drop_on_slots)
        ttk.Label(f, text=hint, foreground='#555').pack(anchor='w', pady=(4, 0))
        self._fill_slots()

    def _save_opts(self):
        self.store.settings['auto_backup'] = bool(self.auto_backup_var.get())
        self.store.settings['restart_after_read'] = bool(self.restart_var.get())
        self.store.save_settings()

    def _fill_slots(self):
        latest = {}
        for e in self.store.backups():
            if e['kind'] == 'slot' and e.get('slot') is not None:
                latest[e['slot']] = e['time'].replace('T', ' ')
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
            self.slot_tv.insert('', 'end', iid=str(s), values=(s, name, core, rom, latest.get(s, '')))
        if sel is not None:
            self.slot_tv.selection_set(str(sel))

    def selected_slot(self):
        sel = self.slot_tv.selection() if hasattr(self, 'slot_tv') else ()
        return int(sel[0]) if sel else None

    def _need_slot(self):
        s = self.selected_slot()
        if s is None:
            messagebox.showinfo(APP, 'Select a slot first.')
        return s

    # --- Backups tab -----------------------------------------------------------------
    def _build_backups(self):
        f = ttk.Frame(self.nb, padding=8)
        self.nb.add(f, text='Backups')
        self._buttons(f, [
            ('Back up whole flash', self.backup_full),
            ('Import backup file...', self.import_backup),
            (None, None),
            ('Restore...', self.restore_selected),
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
        self.nb.bind('<<NotebookTabChanged>>', lambda e: self._fill_history())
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

    def run(self, name, fn, done=None, failed=None, quiet=False):
        if not quiet and self.dev.user_busy():
            messagebox.showinfo(APP, 'Busy with another operation; try again when it has finished.')
            return
        self.dev.submit(name, fn, done, failed, quiet)

    def _pump(self):
        try:
            while True:
                ev = self.dev.events.get_nowait()
                kind = ev[0]
                if kind == 'connected':
                    self.say('Chameleon connected.')
                elif kind == 'disconnected':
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
            table = []
            for s in range(16):
                p(s, 16, 'Reading slot list')
                try:
                    table.append(chaco.read_coreinfo(ch, s))
                except ChacoError:
                    table.append(None)
            restarted = self._restart_after(ch)
            return table, restarted

        def done(res):
            table, restarted = res
            self.slots, self.slots_read = table, True
            self._fill_slots()
            n = sum(1 for t in table if t)
            self.say(f'Slot list read: {n} cores.' + (f' Restarted slot {restarted}.' if restarted is not None else ''))
            self.history('read slot list', cores=n)
        self.run('Reading slot list', job, done=done)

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
        name = simpledialog.askstring(APP, 'Core name shown in the Chameleon menu:',
                                      initialvalue=chaco.core_name_from_path(path), parent=self.root)
        if name is None:
            return
        try:
            img, used = chaco.build_slot_image(rbf, b'', name.strip() or chaco.core_name_from_path(path))
        except ChacoError as e:
            messagebox.showerror(APP, str(e))
            return
        if used > CONFIG_OFFSET:
            messagebox.showerror(APP, 'The core is too large: it would overwrite the slot\'s configuration block.')
            return
        ln = (used + 0xFFFF) & ~0xFFFF
        if not self._confirm_write(slot, f'Flash {os.path.basename(path)} ({fmt_size(len(rbf))}) '
                                         f'into slot {slot} as "{name}"?'):
            return
        start_after = messagebox.askyesno(APP, f'Start slot {slot} after flashing?')
        label = f'flash {os.path.basename(path)}'

        def done(backup):
            self.say(f'Slot {slot}: {name} flashed and verified.'
                     + (f" Previous content saved as {backup['file']}." if backup else ''))
            self.history('flash rbf', slot=slot, name=name, file=path, sha256=sha256(rbf)[:16],
                         backup=backup['file'] if backup else None)
            if self.slots_read:
                self.slots[slot] = chaco.parse_coreinfo(img[3 + len(rbf):3 + len(rbf) + 0x60])
            self._fill_slots()
            self._fill_backups()
        self.run(f'Flashing slot {slot}', self._write_job(slot, img[:ln], label, start_after), done=done,
                 failed=lambda m: self.history('flash rbf', False, slot=slot, file=path, error=m))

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
            if self.slots_read:
                self.slots[s] = None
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
            if self.slots_read:
                self.slots[target] = None if not src_name else {'name': src_name, 'core_len': 0, 'rom_len': 0}
            self._fill_slots()
            self._fill_backups()
        self.run(f'Restoring slot {target}', self._write_job(target, bytes(slot_data), f'restore {e["file"]}'),
                 done=done, failed=lambda m: self.history('restore', False, slot=target, error=m))


def main():
    root = tkinterdnd2.TkinterDnD.Tk() if tkinterdnd2 else tk.Tk()
    try:
        ttk.Style(root).theme_use('vista' if sys.platform.startswith('win') else 'clam')
    except tk.TclError:
        pass
    App(root)
    root.mainloop()


if __name__ == '__main__':
    main()
