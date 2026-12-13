"""The Kawari tab: debug-window status, pause/resume, keyboard and joysticks,
real-bus trace and access, video RAM, and the Kawari 1.20 validation bench
results. Uses the debug helpers in chaco.py; works with the Kawari cart core."""
import json
import os
import sys
import time
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from .device import chaco

sys.path.insert(0, os.path.dirname(os.path.abspath(chaco.__file__)))
import kwt_decode  # noqa: E402

APP = 'ChamGUI'


def parse_num(text, default=None):
    t = (text or '').strip().lower().replace('$', '0x')
    if not t:
        return default
    return int(t, 0) if t.startswith('0x') else int(t, 16) if any(c in 'abcdef' for c in t) else int(t)


class KawariTab:
    def __init__(self, app, nb):
        self.app, self.root = app, app.root
        f = ttk.Frame(nb, padding=8)
        nb.add(f, text='Kawari')
        self.frame = f
        ttk.Label(f, text='For the Kawari cart core (Chameleon in a real C64). Reading over USB uses the '
                         "core's memory slot: avoid it while timing-sensitive tests run.",
                  foreground='#444').pack(anchor='w', pady=(0, 6))
        sub = ttk.Notebook(f)
        sub.pack(fill='both', expand=True)
        self._build_status(sub)
        self._build_bus(sub)
        self._build_vram(sub)
        self._build_bench(sub)
        self._tick()

    def run(self, name, fn, done=None, quiet=False, light=True):
        self.app.run(name, fn, done=done, quiet=quiet, light=light)

    @staticmethod
    def _view(parent, width=90, height=18):
        fr = ttk.Frame(parent)
        fr.pack(fill='both', expand=True)
        t = tk.Text(fr, width=width, height=height, wrap='none', font=('Consolas', 10), state='disabled')
        sb = ttk.Scrollbar(fr, command=t.yview)
        t.configure(yscrollcommand=sb.set)
        t.pack(side='left', fill='both', expand=True)
        sb.pack(side='right', fill='y')
        return t

    @staticmethod
    def _set(t, text):
        t.configure(state='normal')
        t.delete('1.0', 'end')
        t.insert('end', text)
        t.configure(state='disabled')

    @staticmethod
    def _bar(parent):
        b = ttk.Frame(parent)
        b.pack(fill='x', pady=(0, 4))
        return b

    # ------------------------------------------------------------------ status ---
    def _build_status(self, nb):
        f = ttk.Frame(nb, padding=6)
        nb.add(f, text='Status')
        bar = self._bar(f)
        ttk.Button(bar, text='Refresh', command=self.read_status).pack(side='left')
        self.st_auto = tk.BooleanVar(value=False)
        ttk.Checkbutton(bar, text='Refresh every second', variable=self.st_auto).pack(side='left', padx=8)
        ttk.Separator(bar, orient='vertical').pack(side='left', fill='y', padx=6)
        ttk.Button(bar, text='Pause C64 CPU', command=lambda: self.pause(True)).pack(side='left', padx=2)
        ttk.Button(bar, text='Resume', command=lambda: self.pause(False)).pack(side='left', padx=2)
        ttk.Separator(bar, orient='vertical').pack(side='left', fill='y', padx=6)
        ttk.Button(bar, text='Read keyboard and joysticks', command=self.read_keys).pack(side='left', padx=2)
        self.status = self._view(f, 90, 14)
        ttk.Label(f, text='Keyboard and joysticks: the core updates them only while its scanner runs, so '
                         'reading them pauses the CPU for about 0.15 s (as chaco.py keys --scan).',
                  foreground='#666').pack(anchor='w', pady=(4, 0))
        self.keys = self._view(f, 90, 5)

    def read_status(self, quiet=False):
        def done(raw):
            lines = [f'{k:<24} {v}' for k, v in chaco.decode_debug(raw)]
            if raw[0x24] == 0xFF and raw[0x25] == 0xFF:
                lines.append('\n(these bytes look unset: is the Kawari core running?)')
            self._set(self.status, '\n'.join(lines))
        self.run('Reading Kawari status', lambda ch, p: ch.read_mem(chaco.DEBUG_BASE, 0x40), done=done, quiet=quiet)

    def pause(self, on):
        def done(_):
            self.app.say('C64 CPU paused.' if on else 'C64 CPU resumed.')
            self.app.history('kawari pause' if on else 'kawari resume')
            self.read_status()
        self.run('Pausing the CPU' if on else 'Resuming the CPU', lambda ch, p: chaco.set_pause(ch, on), done=done)

    def read_keys(self):
        def job(ch, p):
            chaco.set_pause(ch, True)
            time.sleep(0.15)
            try:
                return chaco.read_keys(ch)
            finally:
                chaco.set_pause(ch, False)

        def done(res):
            raw, keys, joy = res
            self._set(self.keys, '\n'.join([
                'Matrix rows 0-7: ' + ' '.join(f'{b:02X}' for b in raw[:8]) + '  (active low)',
                'Keys:       ' + (', '.join(keys) or 'none'),
                'Joystick 1: ' + (', '.join(joy[0]) or 'none'),
                'Joystick 2: ' + (', '.join(joy[1]) or 'none')]))
        self.run('Reading the keyboard', job, done=done)

    # --------------------------------------------------------------------- bus ---
    def _build_bus(self, nb):
        f = ttk.Frame(nb, padding=6)
        nb.add(f, text='Bus')
        bar = self._bar(f)
        ttk.Label(bar, text='Last').pack(side='left')
        self.tr_n = tk.StringVar(value='32')
        ttk.Entry(bar, textvariable=self.tr_n, width=5).pack(side='left', padx=(2, 4))
        ttk.Label(bar, text='accesses, filter on address high byte').pack(side='left')
        self.tr_filter = tk.StringVar(value='$D4')
        ttk.Entry(bar, textvariable=self.tr_filter, width=5).pack(side='left', padx=(2, 4))
        ttk.Label(bar, text='(0 = all)').pack(side='left')
        ttk.Button(bar, text='Read trace', command=self.read_trace).pack(side='left', padx=8)
        self.trace = self._view(f, 60, 16)
        bar2 = self._bar(f)
        ttk.Label(bar2, text='Real C64 bus: address').pack(side='left')
        self.bus_addr = tk.StringVar(value='$DC01')
        ttk.Entry(bar2, textvariable=self.bus_addr, width=7).pack(side='left', padx=(2, 6))
        ttk.Label(bar2, text='value').pack(side='left')
        self.bus_val = tk.StringVar(value='')
        ttk.Entry(bar2, textvariable=self.bus_val, width=5).pack(side='left', padx=(2, 6))
        ttk.Button(bar2, text='Read', command=lambda: self.bus(False)).pack(side='left', padx=2)
        ttk.Button(bar2, text='Write...', command=lambda: self.bus(True)).pack(side='left', padx=2)
        self.bus_res = tk.StringVar(value='')
        ttk.Label(bar2, textvariable=self.bus_res, font=('Consolas', 10)).pack(side='left', padx=10)
        ttk.Label(f, text='The trace shows accesses on the real C64 bus (SID, CIAs, I/O). Reads of I/O '
                         'registers can have side effects (CIA interrupt flags clear when read).',
                  foreground='#666').pack(anchor='w')

    def read_trace(self):
        try:
            n = max(1, min(int(self.tr_n.get()), 256))
            flt = parse_num(self.tr_filter.get(), None)
        except ValueError:
            messagebox.showerror(APP, 'Count and filter must be numbers.')
            return

        def job(ch, p):
            if flt is not None:
                ch.write_mem(chaco.DEBUG_BASE + 0x12, bytes([flt & 0xFF]))
            return chaco.trace_entries(ch, n)
        self.run('Reading the bus trace', job, done=lambda lines: self._set(self.trace, '\n'.join(lines)))

    def bus(self, write):
        try:
            addr = parse_num(self.bus_addr.get()) & 0xFFFF
            val = parse_num(self.bus_val.get(), 0) & 0xFF if write else 0
        except (ValueError, TypeError):
            messagebox.showerror(APP, 'Address and value must be numbers ($D020, 0xD020 or 53280).')
            return
        if write and not messagebox.askyesno(APP, f'Write ${val:02X} to ${addr:04X} on the real C64 bus?'):
            return

        def done(r):
            self.bus_res.set(f'${addr:04X} <- ${val:02X}' if write else f'${addr:04X} = ${r:02X}')
            if write:
                self.app.history('kawari bus write', addr=f'${addr:04X}', value=f'${val:02X}')
        self.run('Real-bus access', lambda ch, p: chaco.bus_access(ch, addr, val, write), done=done)

    # -------------------------------------------------------------------- VRAM ---
    def _build_vram(self, nb):
        f = ttk.Frame(nb, padding=6)
        nb.add(f, text='Video RAM')
        bar = self._bar(f)
        ttk.Label(bar, text='VRAM address').pack(side='left')
        self.v_addr = tk.StringVar(value='$0000')
        ttk.Entry(bar, textvariable=self.v_addr, width=8).pack(side='left', padx=(2, 8))
        ttk.Label(bar, text='Length').pack(side='left')
        self.v_len = tk.StringVar(value='$200')
        ttk.Entry(bar, textvariable=self.v_len, width=7).pack(side='left', padx=(2, 8))
        ttk.Button(bar, text='Read', command=self.read_vram).pack(side='left', padx=2)
        ttk.Button(bar, text='Save to file...', command=self.save_vram).pack(side='left', padx=2)
        self.vram = self._view(f, 80, 20)
        ttk.Label(f, text="Kawari's 64 KB video RAM, read straight from SDRAM (0x600000 + address) without "
                         'involving the C64 CPU.', foreground='#666').pack(anchor='w', pady=(4, 0))

    def _vrange(self):
        try:
            a = parse_num(self.v_addr.get(), 0) & 0xFFFF
            n = max(1, min(parse_num(self.v_len.get(), 0x200), 0x10000 - a))
        except ValueError:
            messagebox.showerror(APP, 'Address and length must be numbers.')
            return None
        return a, n

    def read_vram(self):
        r = self._vrange()
        if r:
            a, n = r
            self.run('Reading VRAM', lambda ch, p: ch.read_mem(chaco.VRAM_BASE + a, n),
                     done=lambda d: self._set(self.vram, chaco.hexdump(d, a)))

    def save_vram(self):
        r = self._vrange()
        if not r:
            return
        a, n = r
        path = filedialog.asksaveasfilename(title='Save video RAM', defaultextension='.bin',
                                            initialfile=f'vram_{a:04x}.bin')
        if not path:
            return

        def done(d):
            with open(path, 'wb') as fh:
                fh.write(d)
            self.app.say(f'Saved VRAM ${a:04X}-${a + n - 1:04X} to {path}.')
        self.run('Reading VRAM', lambda ch, p: ch.read_mem(chaco.VRAM_BASE + a, n,
                                                           lambda x: p(x, n, 'Reading VRAM')), done=done)

    # ------------------------------------------------------------------- bench ---
    def _build_bench(self, nb):
        f = ttk.Frame(nb, padding=6)
        nb.add(f, text='Validation bench')
        bar = self._bar(f)
        ttk.Button(bar, text='Read results', command=self.read_bench).pack(side='left')
        ttk.Button(bar, text='Manifest...', command=self.pick_manifest).pack(side='left', padx=4)
        self.manifest = tk.StringVar(value=self.app.store.settings.get('kwt_manifest', ''))
        ttk.Label(bar, textvariable=self.manifest, foreground='#444').pack(side='left', padx=4)
        self.b_all = tk.BooleanVar(value=False)
        self.b_noskip = tk.BooleanVar(value=False)
        ttk.Checkbutton(bar, text='Show passes', variable=self.b_all).pack(side='left', padx=8)
        ttk.Checkbutton(bar, text='Hide skips', variable=self.b_noskip).pack(side='left')
        ttk.Button(bar, text='Save raw dump...', command=self.save_bench).pack(side='right')
        self.bench = self._view(f, 100, 20)
        ttk.Label(f, text='Run the Kawari 1.20 validation bench on the C64 first (fresh boot, no USB access '
                         'while it runs), wait for its summary screen, then read the result buffer at '
                         '$C000-$C7FF. The manifest.json of the bench build adds case names.',
                  foreground='#666', wraplength=1000, justify='left').pack(anchor='w', pady=(4, 0))
        self.bench_raw = None

    def pick_manifest(self):
        path = filedialog.askopenfilename(title='Bench manifest', filetypes=[('manifest', '*.json'),
                                                                               ('All files', '*.*')])
        if path:
            self.manifest.set(path)
            self.app.store.settings['kwt_manifest'] = path
            self.app.store.save_settings()

    def read_bench(self):
        man = None
        if self.manifest.get():
            try:
                man = json.load(open(self.manifest.get(), encoding='utf-8'))
            except (OSError, ValueError) as e:
                messagebox.showerror(APP, f'Manifest: {e}')
                return

        def done(raw):
            self.bench_raw = raw
            try:
                res = kwt_decode.decode(raw, man)
            except ValueError as e:
                self._set(self.bench, f'No bench results: {e}')
                return
            self._set(self.bench, kwt_decode.report(res, self.b_all.get(), self.b_noskip.get()))
            self.app.history('kawari bench', passed=res['passed'], failed=res['failed'],
                             skipped=res['skipped'], complete=res['complete'])
        self.run('Reading bench results', lambda ch, p: ch.read_mem(0xC000, 0x800), done=done)

    def save_bench(self):
        if not self.bench_raw:
            messagebox.showinfo(APP, 'Read the results first.')
            return
        path = filedialog.asksaveasfilename(title='Save bench dump', defaultextension='.bin',
                                            initialfile='kwt-hw.bin')
        if path:
            with open(path, 'wb') as fh:
                fh.write(self.bench_raw)

    # -------------------------------------------------------------------- auto ---
    def _tick(self):
        try:
            if (self.st_auto.get() and self.app.dev.idle() and not self.app.dev.user_busy()
                    and self.app.nb.select() == str(self.frame)):
                self.read_status(quiet=True)
        finally:
            self.root.after(1000, self._tick)
