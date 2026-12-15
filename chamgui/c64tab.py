"""The C64 tab: run PRGs (also from .d64/.d71/.d81 disks and .t64/.tap tapes), screen viewer, memory
viewer and editor, disassembler, CPU samples."""
import collections
import os
import threading
from struct import error as struct_error
import time
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk

from . import c64, tape
from .device import ChacoError, chaco

APP = 'ChamGUI'
DISK_EXT = ('.d64', '.d71', '.d81')
MOUNT_EXT = ('.d64', '.d71', '.g64')        # images the USB disk can serve
TAPE_EXT = ('.t64', '.tap')
C64_BG, C64_FG = '#4040e0', '#a0a0ff'


def parse_num(text, default=None):
    t = (text or '').strip().lower().replace('$', '0x')
    if not t:
        return default
    return int(t, 0) if t.startswith('0x') else int(t, 16) if any(c in 'abcdef' for c in t) else int(t)


class C64Tab:
    def __init__(self, app, nb):
        self.app = app
        self.root = app.root
        self.auto_job = None
        f = ttk.Frame(nb, padding=8)
        nb.add(f, text='C64')
        self.frame = f

        bar = ttk.Frame(f)
        bar.pack(fill='x', pady=(0, 6))
        ttk.Button(bar, text='Run PRG, disk or tape image...', command=self.open_file).pack(side='left', padx=(0, 4))
        ttk.Button(bar, text='Insert cartridge...', command=self.open_crt).pack(side='left', padx=(0, 4))
        ttk.Button(bar, text='Remove cartridge', command=self.detach_crt).pack(side='left', padx=(0, 4))
        ttk.Button(bar, text='Reset C64', command=self.reset_c64).pack(side='left', padx=(0, 4))
        ttk.Button(bar, text='Check', command=self.check).pack(side='left', padx=(0, 4))
        self.reset_first = tk.BooleanVar(value=app.store.settings.get('c64_reset_first', True))
        ttk.Checkbutton(bar, text='Reset the C64 before running', variable=self.reset_first,
                        command=self._save).pack(side='left', padx=12)
        self._build_disk(f)
        self.status = tk.StringVar(value='Works with C64 cores that show C64 RAM over USB (C64 port, Kawari, '
                                         'and the OEM core once its menu is left). Press Check.')
        ttk.Label(f, textvariable=self.status, foreground='#444').pack(anchor='w', pady=(0, 6))

        sub = ttk.Notebook(f)
        sub.pack(fill='both', expand=True)
        self._build_screen(sub)
        self._build_memory(sub)
        self._build_disasm(sub)
        self._build_cpu(sub)
        self._build_profiler(sub)
        self._build_monitor(sub)
        self.sub = sub
        hint = ('Running a program writes it into C64 RAM, sets the BASIC pointers and types RUN '
                '(or SYS) into the keyboard buffer, like LOAD"*",8,1 followed by RUN.')
        if app.dnd:
            hint += ' Drop a .prg, .d64, .d71, .d81, .t64, .tap or .crt file here to run it.'
            f.drop_target_register(app.dnd.DND_FILES)
            f.dnd_bind('<<Drop>>', lambda ev: self.open_file(self.root.tk.splitlist(ev.data)[0]))
        ttk.Label(f, text=hint, foreground='#555', wraplength=1000, justify='left').pack(anchor='w', pady=(4, 0))
        self._tick()

    # ------------------------------------------------------------------ USB disk ---
    def _build_disk(self, f):
        row = ttk.Frame(f)
        row.pack(fill='x', pady=(0, 6))
        ttk.Label(row, text='USB disk (drive 8):').pack(side='left')
        ttk.Button(row, text='Mount image...', command=self.mount_disk).pack(side='left', padx=(6, 4))
        ttk.Button(row, text='Eject', command=self.eject_disk).pack(side='left', padx=(0, 4))
        ttk.Button(row, text='Save image...', command=self.save_disk).pack(side='left', padx=(0, 4))
        ttk.Button(row, text='LOAD"$"', command=lambda: self.load_from_disk('$')).pack(side='left', padx=(0, 4))
        self.disk_ro = tk.BooleanVar(value=self.app.store.settings.get('disk_read_only', False))
        ttk.Checkbutton(row, text='Read-only', variable=self.disk_ro, command=self._save).pack(side='left', padx=8)
        self.disk_var = tk.StringVar(value='Needs a core built with the USB disk (C64 port, Kawari, C128).')
        ttk.Label(row, textvariable=self.disk_var, foreground='#444').pack(side='left', padx=8)
        self.disk_file = None          # (label, path or None) of the image last mounted from ChamGUI
        self.disk_regs = None
        self.disk_next = 0

    def _disk_text(self, r):
        if r is None:
            return 'The running core has no USB disk (OSD drive only).'
        st = r[0]
        if not st & 0x40:
            return 'The drive uses the OSD image; mount one here to take it over.'
        if not st & 1:
            return 'Empty (ejected).'
        name = self.disk_file[0] if self.disk_file else 'an image'
        size = r[2] | r[3] << 8 | r[4] << 16
        kind = 'G64' if st & 8 else chaco.DISK_SIZES.get(size, f'{size} bytes')
        extra = [t for t, b in (('read-only', 0x20), ('MODIFIED: save it to keep the changes', 2)) if st & b]
        return f'{name} ({kind})' + (', ' + ', '.join(extra) if extra else '')

    def _disk_show(self, r):
        self.disk_regs = r
        self.disk_var.set(self._disk_text(r))

    def disk_status(self, quiet=True):
        self.run('Reading the USB disk state', lambda ch, p: chaco.disk_state(ch),
                 done=lambda st: self._disk_show(st[1] if st else None), quiet=quiet)

    def guarded(self, action):
        """Run action() once a changed USB image is saved or given up (asks first).
        Nothing changed, or no USB disk: action() runs at once."""
        def check(ch, p):
            st = chaco.disk_state(ch)
            return st is not None and chaco.disk_modified(st[1])

        def decide(modified):
            later = lambda: self.root.after(100, action)     # once the check job has fully ended
            if not modified:
                later()
                return
            ans = messagebox.askyesnocancel(
                APP, f'The drive has written to {self.disk_file[0] if self.disk_file else "the mounted image"}.'
                     '\n\nSave the changed image first?\n(No throws the changes away.)', parent=self.root)
            if ans is None:
                return
            if not ans:
                later()
                return
            self.save_disk(then=later)
        self.run('Checking the USB disk', check, done=decide, light=False)

    def _save_path(self):
        label, path = self.disk_file or ('disk.d64', None)
        if path:
            return filedialog.asksaveasfilename(parent=self.root, title='Save the USB disk image',
                                                initialdir=os.path.dirname(path),
                                                initialfile=os.path.basename(path))
        return filedialog.asksaveasfilename(parent=self.root, title='Save the USB disk image',
                                            initialfile=os.path.basename(label),
                                            defaultextension=os.path.splitext(label)[1] or '.d64')

    def _write_image(self, ch, path, p):
        n = 0
        st = chaco.disk_state(ch)
        if st:
            r = st[1]
            n = r[2] | r[3] << 8 | r[4] << 16
        data, complete = chaco.disk_read(ch, lambda d: p(d, n, 'Reading the disk image'))
        with open(path, 'wb') as fh:
            fh.write(data)
        return len(data), complete

    def mount_disk(self, path=None):
        if not path:
            path = filedialog.askopenfilename(title='Mount a disk image on drive 8',
                                              filetypes=[('Disk images', '*.d64 *.d71 *.g64'), ('All files', '*.*')])
        if not path:
            return
        try:
            data = open(path, 'rb').read()
        except OSError as e:
            messagebox.showerror(APP, str(e))
            return
        self.mount_data(data, os.path.basename(path), path)

    def mount_data(self, data, label, path=None, then=None):
        """Mount an image on the USB disk; then(ch, p) runs in the same job afterwards."""
        try:
            kind, flags = chaco.disk_type(data)
        except ChacoError as e:
            messagebox.showerror(APP, f'{label}: {e}')
            return
        ro = bool(self.disk_ro.get())

        def job(ch, p):
            if chaco.disk_state(ch) is None:
                raise ChacoError('the running core has no USB disk. It needs a build with the USB disk '
                                 '(C64 port, Kawari or C128 core); otherwise mount the image from the OSD.')
            kind, dt, r = chaco.disk_mount(ch, data, ro, True, False,
                                           lambda d: p(d, len(data), f'Uploading {label}'))
            self.disk_file = (label, path)
            extra = then(ch, p) if then else None
            st = chaco.disk_state(ch)
            return kind, dt, st[1] if st else r, extra

        def done(res):
            kind, dt, r, extra = res
            self._disk_show(r)
            self.app.say(f'{label} ({kind}) mounted on drive 8 in {dt:.1f} s' + (', read-only' if ro else '')
                         + '.' + (f' {extra}' if extra else ''))
            self.app.history('mount disk', name=label, kind=kind, read_only=ro)
        self.guarded(lambda: self.run(f'Mounting {label}', job, done=done, light=False))

    def eject_disk(self):
        def job(ch, p):
            if chaco.disk_state(ch) is None:
                raise ChacoError('the running core has no USB disk.')
            r = chaco.disk_eject(ch, True)
            self.disk_file = None
            return r

        def done(r):
            self._disk_show(r)
            self.app.say('USB disk ejected.')
        self.guarded(lambda: self.run('Ejecting the USB disk', job, done=done, light=False))

    def save_disk(self, then=None):
        if self.disk_regs is not None and (self.disk_regs[0] & 0x41) != 0x41:
            messagebox.showinfo(APP, 'No USB disk is mounted.')
            return
        path = self._save_path()
        if not path:
            return

        def job(ch, p):
            n, complete = self._write_image(ch, path, p)
            st = chaco.disk_state(ch)
            return n, complete, st[1] if st else None

        def done(res):
            n, complete, r = res
            self._disk_show(r)
            self.app.say(f'Disk image saved to {path} ({n} bytes)' + (
                '.' if complete else '; the drive kept writing, so the last writes may be missing.'))
            self.app.history('save disk', path=path, size=n, complete=complete)
            if then:
                self.root.after(100, then)
        self.run('Saving the USB disk image', job, done=done, light=False)

    def load_from_disk(self, name, load_addr=None, label=None):
        """Type LOAD"name",8(,1) at the READY prompt, wait for it, then RUN a BASIC program."""
        c64_basic = load_addr == 0x0801
        run = load_addr in (0x0801, 0x1C01)
        reset = bool(self.reset_first.get()) and name != '$'
        slot = self._target_slot() if reset else None
        if reset and slot is None:
            return
        if reset and self._is_oem(slot):
            reset = False

        def job(ch, p):
            return self._load_job(ch, p, name, c64_basic, run, reset, slot, mounted=False)
        self.run(f'Loading {label or name}', job, done=self._load_done, light=False)

    def _load_job(self, ch, p, name, c64_basic, run, reset, slot, mounted):
        """Runs in the job thread; mounted = the image was mounted in this job (after any reset
        the core comes back without it, so a reset happens before the mount)."""
        notes = []
        if reset and not mounted:
            ch.start_core(slot)
            self.app.dev.last_started = slot
            time.sleep(1.5)
        mode = c64.wait_ready_any(ch, 20 if reset else 2)
        if not mode:
            raise ChacoError('the C64 is not at the READY prompt with its RAM visible over USB.')
        st = chaco.disk_state(ch)
        if not st or st[1][0] & 0x41 != 0x41:
            raise ChacoError('no image is mounted on the USB disk.')
        if c64_basic and mode == 'c128':
            c64.go64(ch)
            mode = 'c64'
            notes.append('switched to C64 mode with GO64')
        c128 = mode == 'c128'
        cmd = f'LOAD"{name}",8' + ('' if name == '$' or c128 else ',1') + '\r'
        c64.type_text(ch, cmd, c128)
        secs = c64.wait_load(ch, c128, poll=lambda t: p(int(t), 0, f'LOAD"{name}" {int(t)} s'))
        if secs is None:
            raise ChacoError(f'LOAD"{name}" did not come back to READY within 5 minutes.')
        if name == '$':
            c64.type_text(ch, 'LIST\r', c128)
            notes.append('listed the directory')
        elif run:
            c64.type_text(ch, 'RUN\r', c128)
            notes.append('typed RUN')
        else:
            notes.append('not a BASIC program, so not started: use SYS')
        return name, secs, notes

    def _load_done(self, res):
        name, secs, notes = res
        self.app.say(f'LOAD"{name}" took {secs:.0f} s; ' + ', '.join(notes) + '.')
        self.disk_status()

    def _save(self):
        self.app.store.settings['c64_reset_first'] = bool(self.reset_first.get())
        self.app.store.settings['disk_read_only'] = bool(self.disk_ro.get())
        self.app.store.save_settings()

    # ------------------------------------------------------------------ widgets ---
    def _view(self, parent, width=80, height=20, **kw):
        fr = ttk.Frame(parent)
        fr.pack(fill='both', expand=True)
        t = tk.Text(fr, width=width, height=height, wrap='none', font=('Consolas', 10), **kw)
        sb = ttk.Scrollbar(fr, command=t.yview)
        t.configure(yscrollcommand=sb.set, state='disabled')
        t.pack(side='left', fill='both', expand=True)
        sb.pack(side='right', fill='y')
        return t

    @staticmethod
    def _set(t, text):
        t.configure(state='normal')
        t.delete('1.0', 'end')
        t.insert('end', text)
        t.configure(state='disabled')

    def _build_screen(self, nb):
        f = ttk.Frame(nb, padding=6)
        nb.add(f, text='Screen')
        bar = ttk.Frame(f)
        bar.pack(fill='x', pady=(0, 4))
        ttk.Button(bar, text='Refresh', command=self.read_screen).pack(side='left')
        self.scr_auto = tk.BooleanVar(value=False)
        ttk.Checkbutton(bar, text='Refresh every second', variable=self.scr_auto).pack(side='left', padx=8)
        ttk.Label(bar, text='Screen at').pack(side='left', padx=(12, 2))
        self.scr_addr = tk.StringVar(value='auto')
        ttk.Entry(bar, textvariable=self.scr_addr, width=7).pack(side='left')
        self.scr_lower = tk.BooleanVar(value=False)
        ttk.Checkbutton(bar, text='Lower case', variable=self.scr_lower).pack(side='left', padx=8)
        ttk.Label(bar, text='("auto": the KERNAL\'s screen page; in C128 mode the 40- or 80-column screen '
                            'in use; no colours)',
                  foreground='#666').pack(side='left', padx=6)
        self.scr = tk.Text(f, width=42, height=27, font=('Consolas', 14), bg=C64_BG, fg=C64_FG,
                           relief='flat', padx=10, pady=8, state='disabled', cursor='arrow')
        self.scr.tag_configure('rev', background=C64_FG, foreground=C64_BG)
        self.scr.pack(anchor='w')

    def _build_memory(self, nb):
        f = ttk.Frame(nb, padding=6)
        nb.add(f, text='Memory')
        bar = ttk.Frame(f)
        bar.pack(fill='x', pady=(0, 4))
        ttk.Label(bar, text='Address').pack(side='left')
        self.mem_addr = tk.StringVar(value='$0000')
        e = ttk.Entry(bar, textvariable=self.mem_addr, width=10)
        e.pack(side='left', padx=(2, 8))
        e.bind('<Return>', lambda ev: self.read_memory())
        ttk.Label(bar, text='Length').pack(side='left')
        self.mem_len = tk.StringVar(value='$100')
        ttk.Entry(bar, textvariable=self.mem_len, width=7).pack(side='left', padx=(2, 8))
        ttk.Button(bar, text='Read', command=self.read_memory).pack(side='left', padx=2)
        ttk.Button(bar, text='Page ↑', command=lambda: self._page(-1)).pack(side='left', padx=2)
        ttk.Button(bar, text='Page ↓', command=lambda: self._page(1)).pack(side='left', padx=2)
        ttk.Separator(bar, orient='vertical').pack(side='left', fill='y', padx=6)
        ttk.Button(bar, text='Write bytes...', command=self.write_bytes).pack(side='left', padx=2)
        ttk.Button(bar, text='Save to file...', command=self.save_memory).pack(side='left', padx=2)
        ttk.Button(bar, text='Load file...', command=self.load_file).pack(side='left', padx=2)
        self.as_cpu = tk.BooleanVar(value=True)
        ttk.Checkbutton(bar, text='ROMs as the CPU sees them', variable=self.as_cpu).pack(side='left', padx=8)
        self.mem = self._view(f, 78, 20)
        self.mem_note = tk.StringVar(value='')
        ttk.Label(f, textvariable=self.mem_note, foreground='#444').pack(anchor='w', pady=(4, 0))
        ttk.Label(f, text='Reads show C64 RAM; with "ROMs as the CPU sees them", BASIC and KERNAL ROM appear '
                         'where $01 maps them in (C64 port and Kawari cores). The I/O area at $D000-$DFFF always '
                         'shows the RAM beneath it. Writes always go to RAM. Numbers: $C000, 0xC000 or 49152.',
                  foreground='#666', wraplength=1000, justify='left').pack(anchor='w', pady=(2, 0))

    def _build_disasm(self, nb):
        f = ttk.Frame(nb, padding=6)
        nb.add(f, text='Disassembly')
        bar = ttk.Frame(f)
        bar.pack(fill='x', pady=(0, 4))
        ttk.Label(bar, text='Address').pack(side='left')
        self.dis_addr = tk.StringVar(value='$0801')
        e = ttk.Entry(bar, textvariable=self.dis_addr, width=10)
        e.pack(side='left', padx=(2, 8))
        e.bind('<Return>', lambda ev: self.disassemble())
        ttk.Button(bar, text='Disassemble', command=self.disassemble).pack(side='left', padx=2)
        ttk.Button(bar, text='Next', command=self.dis_next).pack(side='left', padx=2)
        ttk.Button(bar, text='Where is the CPU?', command=self.dis_cpu).pack(side='left', padx=8)
        self.dis = self._view(f, 70, 20)
        self.dis.tag_configure('ill', foreground='#a05000')
        self.dis.tag_configure('pc', background='#ffff90')
        self.dis_end = None

    def _build_cpu(self, nb):
        f = ttk.Frame(nb, padding=6)
        nb.add(f, text='CPU')
        bar = ttk.Frame(f)
        bar.pack(fill='x', pady=(0, 4))
        ttk.Button(bar, text='Sample', command=self.read_cpu).pack(side='left')
        self.cpu_auto = tk.BooleanVar(value=False)
        ttk.Checkbutton(bar, text='Sample every second', variable=self.cpu_auto).pack(side='left', padx=8)
        self.cpu = self._view(f, 70, 16)
        ttk.Label(f, text='The C64 port and Kawari cores take 12 samples of the CPU address bus; where they '
                         'cluster is where the program spends its time. The OEM core has no samples.',
                  foreground='#666', wraplength=1000, justify='left').pack(anchor='w', pady=(4, 0))

    def _build_profiler(self, nb):
        f = ttk.Frame(nb, padding=6)
        nb.add(f, text='Profiler')
        bar = ttk.Frame(f)
        bar.pack(fill='x', pady=(0, 4))
        ttk.Label(bar, text='Sample for').pack(side='left')
        self.prof_secs = tk.StringVar(value='5')
        ttk.Entry(bar, textvariable=self.prof_secs, width=4).pack(side='left', padx=2)
        ttk.Label(bar, text='seconds').pack(side='left')
        ttk.Button(bar, text='Start', command=self.profile).pack(side='left', padx=8)
        ttk.Label(bar, text='Double-click an address to disassemble it.', foreground='#666').pack(side='left', padx=8)
        cols = ('addr', 'pct', 'count', 'where')
        pan = ttk.Frame(f)
        pan.pack(fill='both', expand=True)
        self.prof_tv = ttk.Treeview(pan, columns=cols, show='headings', height=16)
        for c, t, w in (('addr', 'Address', 80), ('pct', '%', 60), ('count', 'Samples', 70),
                        ('where', 'Area', 160)):
            self.prof_tv.heading(c, text=t)
            self.prof_tv.column(c, width=w, anchor='w')
        self.prof_tv.pack(side='left', fill='both', expand=True)
        self.prof_tv.bind('<Double-1>', self._prof_open)
        self.prof_pages = tk.Text(pan, width=44, height=16, font=('Consolas', 10), state='disabled')
        self.prof_pages.pack(side='left', fill='both', padx=(8, 0))
        self.prof_info = tk.StringVar(value='')
        ttk.Label(f, textvariable=self.prof_info, foreground='#444').pack(anchor='w', pady=(4, 0))
        ttk.Label(f, text='Reads the 12 CPU address samples of the C64 port and Kawari cores as fast as USB '
                         'allows and counts where the CPU was. The samples include data and stack accesses, '
                         'not only instruction fetches. USB reads share the core\'s memory slot, so do not '
                         'profile timing-critical code on the Kawari core.',
                  foreground='#666', wraplength=1000, justify='left').pack(anchor='w', pady=(2, 0))

    def profile(self):
        try:
            secs = max(0.5, min(float(self.prof_secs.get()), 120))
        except ValueError:
            messagebox.showerror(APP, 'Seconds must be a number.')
            return

        def job(ch, p):
            count = collections.Counter()
            reads, end = 0, time.time() + secs
            start = time.time()
            pcs, port = c64.cpu_samples(ch)
            if pcs is None:
                raise ChacoError('this core has no CPU samples (C64 port and Kawari cores only)')
            while time.time() < end:
                d = ch.read_mem(c64.DEBUG_WINDOW, 0x20)
                count.update(d[o] | d[o + 1] << 8 for o in c64.SAMPLE_PAIRS)
                reads += 1
                if reads % 25 == 0:
                    p(int((time.time() - start) * 100), int(secs * 100), 'Profiling')
            return count, reads, time.time() - start

        def done(res):
            count, reads, took = res
            total = sum(count.values())
            self.prof_tv.delete(*self.prof_tv.get_children())
            for addr, n in count.most_common(60):
                self.prof_tv.insert('', 'end', iid=str(addr), values=(
                    f'${addr:04X}', f'{100 * n / total:.1f}', n, region(addr)))
            pages = collections.Counter()
            for addr, n in count.items():
                pages[addr >> 8] += n
            lines = ['Busiest pages (256 bytes):', '']
            for pg, n in pages.most_common(16):
                pct = 100 * n / total
                lines.append(f'${pg:02X}00-${pg:02X}FF {pct:5.1f}% ' + '#' * max(1, int(pct / 4)))
            self._set(self.prof_pages, '\n'.join(lines))
            self.prof_info.set(f'{total} samples from {reads} reads in {took:.1f} s '
                               f'({reads / max(took, 0.001):.0f} reads/s), {len(count)} different addresses.')
            self.app.history('profile', seconds=round(took, 1), samples=total)
        self.run('Profiling the CPU', job, done=done, light=False)

    # ------------------------------------------------------------------ monitor ---
    def _build_monitor(self, nb):
        f = ttk.Frame(nb, padding=6)
        nb.add(f, text='Monitor')
        self.mon_frame = f
        self.mon_last = None
        self.mon_step_over = None
        bar = ttk.Frame(f)
        bar.pack(fill='x', pady=(0, 4))
        for text, cmd in (('Break', lambda: self.mon('break')), ('Step', lambda: self.mon('step')),
                          ('Step over', self.mon_over), ('Run', lambda: self.mon('run')),
                          ('Refresh', self.mon_refresh)):
            ttk.Button(bar, text=text, command=cmd).pack(side='left', padx=(0, 4))
        self.mon_status = tk.StringVar(value='Press Refresh. Needs a core built with the USB monitor.')
        ttk.Label(bar, textvariable=self.mon_status, font=('Segoe UI', 10, 'bold')).pack(side='left', padx=10)
        bps = ttk.Frame(f)
        bps.pack(fill='x', pady=(0, 4))
        ttk.Label(bps, text='Breakpoints:').pack(side='left')
        self.bp_on, self.bp_addr, self.bp_mode = [], [], []
        for i in range(4):
            v, a, m = tk.BooleanVar(value=False), tk.StringVar(value=''), tk.StringVar(value='exec')
            ttk.Checkbutton(bps, variable=v).pack(side='left', padx=(10, 0))
            ttk.Entry(bps, textvariable=a, width=7).pack(side='left')
            ttk.Combobox(bps, textvariable=m, values=c64.WATCH_MODES, width=6,
                         state='readonly').pack(side='left', padx=(2, 0))
            self.bp_on.append(v)
            self.bp_addr.append(a)
            self.bp_mode.append(m)
        ttk.Button(bps, text='Set', command=self.mon_set).pack(side='left', padx=10)
        body = ttk.Frame(f)
        body.pack(fill='both', expand=True)
        self.mon_regs = tk.Text(body, width=34, height=20, font=('Consolas', 10), state='disabled')
        self.mon_regs.pack(side='left', fill='y')
        self.mon_dis = tk.Text(body, width=60, height=20, font=('Consolas', 10), state='disabled')
        self.mon_dis.tag_configure('pc', background='#ffff90')
        self.mon_dis.tag_configure('bp', foreground='#c00000')
        self.mon_dis.pack(side='left', fill='both', expand=True, padx=(8, 0))
        ttk.Label(f, text='An exec breakpoint stops the CPU when it fetches the opcode at that address; the '
                         'instruction there has not run yet. A read, write or access watch stops it after the '
                         'instruction that touched the address and shows who it was. While stopped, VIC, SID, '
                         'CIAs and timers keep running, and the other tabs still read and write memory. Step '
                         'over uses breakpoint 4. Needs a core built with the USB monitor (watches: version 2). On the '
                         'C128 core it follows the 8502 (not the Z80), and in C128 mode the code is read as its MMU '
                         'maps it.',
                  foreground='#666', wraplength=1000, justify='left').pack(anchor='w', pady=(4, 0))

    def _mon_job(self, before=None):
        def job(ch, p):
            if not c64.monitor_present(ch):
                raise ChacoError('this core has no USB monitor (the C64 port and Kawari cores on branch monitor, '
                                 'the C128 core with the monitor)')
            if before:
                before(ch)
            st = c64.monitor_state(ch)
            st['c128'] = c64.c128_state(ch) if c64.download_present(ch) else None
            if not st['stopped']:
                st['pc'] = st['live']          # running: show where the CPU is now
            code, note = c64.read_as_cpu(ch, st['pc'], min(0x40, 0x10000 - st['pc']))
            sp = 0x100 + ((st['s'] + 1) & 0xFF)
            stack = ch.read_mem(sp, min(16, 0x200 - sp)) if st['s'] < 0xFF else b''
            return st, code, stack
        return job

    def mon_refresh(self, quiet=False, before=None):
        self.run('Monitor', self._mon_job(before), done=self._mon_show, quiet=quiet)

    def mon(self, what):
        def before(ch):
            c64.monitor_cmd(ch, what)
            if what != 'run':
                time.sleep(0.05)
        self.mon_refresh(before=before)

    def mon_over(self):
        def before(ch):
            st = c64.monitor_state(ch)
            if not st['stopped']:
                raise ChacoError('the CPU is running; press Break first')
            op = c64.read_as_cpu(ch, st['pc'], 1)[0][0]
            if op != 0x20:
                c64.monitor_cmd(ch, 'step')
                time.sleep(0.05)
                return
            ret = (st['pc'] + 3) & 0xFFFF
            bps = st['bps'][:3] + [ret]
            self.mon_step_over = (st['mask'] & 8, st['bps'][3], st['mode'])
            c64.monitor_set_bps(ch, st['mask'] | 8, bps, st['mode'] & 0x3F)
            c64.monitor_cmd(ch, 'run')
            time.sleep(0.05)
        self.mon_refresh(before=before)

    def mon_set(self):
        mask, addrs, mode = 0, [], 0
        for i in range(4):
            try:
                a = parse_num(self.bp_addr[i].get(), 0) & 0xFFFF
            except ValueError:
                messagebox.showerror(APP, f'Breakpoint {i + 1}: not an address.')
                return
            addrs.append(a)
            if self.bp_on[i].get() and self.bp_addr[i].get().strip():
                mask |= 1 << i
            mode |= c64.WATCH_MODES.index(self.bp_mode[i].get()) << 2 * i
        self.mon_step_over = None

        def before(ch):
            if (mode | mode >> 1) & 0x55 and c64.monitor_state(ch)['version'] < 2:
                raise ChacoError('this core\'s monitor has execute breakpoints only (version 1); '
                                 'read/write watches need monitor version 2')
            c64.monitor_set_bps(ch, mask, addrs, mode)
        self.mon_refresh(before=before)
        self.app.history('monitor breakpoints', mask=mask, mode=mode, addrs=[f'${a:04X}' for a in addrs])

    def _mon_show(self, res):
        st, code, stack = res
        new_break = self.mon_last is not None and st['count'] != self.mon_last['count'] and st['stopped']
        if new_break and self.mon_step_over is not None:
            on, old, mode = self.mon_step_over    # step over finished: put breakpoint 4 back
            self.mon_step_over = None
            self.run('Monitor', lambda ch, p: c64.monitor_set_bps(ch, (st['mask'] & 7) | on,
                                                                   st['bps'][:3] + [old], mode), quiet=True)
        self.mon_last = st
        if st['stopped']:
            why = c64.CAUSES.get(st['cause'], '')
            if st['cause'] == 4:
                why = (f"watch: ${st['w_pc']:04X} {'wrote' if st['w_write'] else 'read'} ${st['w_data']:02X} "
                       f"{'to' if st['w_write'] else 'from'} ${st['w_addr']:04X}")
            self.mon_status.set(f"Stopped at ${st['pc']:04X}  ({why + ', ' if why else ''}stop {st['count']})")
            if new_break:
                self.app.say(f"Monitor: CPU stopped at ${st['pc']:04X}" + (f' ({why}).' if why else '.'))
        else:
            self.mon_status.set('Running' + (' (breakpoints armed)' if st['mask'] else ''))
        for i in range(4):
            if st['mask'] >> i & 1 or not self.bp_addr[i].get().strip():
                self.bp_addr[i].set(f"${st['bps'][i]:04X}" if st['mask'] >> i & 1 or st['bps'][i] else '')
            self.bp_on[i].set(bool(st['mask'] >> i & 1))
            if st['mask'] >> i & 1:
                self.bp_mode[i].set(c64.WATCH_MODES[st['mode'] >> 2 * i & 3])
        regs = [f"PC  ${st['pc']:04X}" + ('' if st['stopped'] else '  (now)'),
                f"A   ${st['a']:02X}   X ${st['x']:02X}   Y ${st['y']:02X}",
                f"S   ${st['s']:02X}   P ${st['p']:02X}",
                f"    {c64.flags(st['p'])}",
                f"$01 ${st['port']:02X}" + (f"   MMU ${st['c128']['cr']:02X}"
                                            if st['c128'] and not st['c128']['c64'] else ''),
                '', 'Stack (top first):']
        sp = (st['s'] + 1) & 0xFF
        for i in range(0, len(stack), 4):
            regs.append(f'  ${0x100 + sp + i:04X} ' + ' '.join(f'{b:02X}' for b in stack[i:i + 4]))
        if not st['stopped']:
            regs.append('')
            regs.append('Registers are only valid')
            regs.append('while stopped.')
        self._set(self.mon_regs, '\n'.join(regs))
        armed = {st['bps'][i] for i in range(4) if st['mask'] >> i & 1 and not st['mode'] >> 2 * i & 3}
        self.mon_dis.configure(state='normal')
        self.mon_dis.delete('1.0', 'end')
        for ad, b, text, ok in c64.disassemble(code, st['pc'], 18):
            tags = ('pc',) if ad == st['pc'] and st['stopped'] else ()
            if ad in armed:
                tags += ('bp',)
            mark = '>' if ad == st['pc'] and st['stopped'] else ' '
            self.mon_dis.insert('end', f"{mark}${ad:04X}  {b.hex(' ').upper():<9} {text}"
                                       f"{'   * breakpoint' if ad in armed else ''}\n", tags)
        self.mon_dis.configure(state='disabled')

    def _mon_poll(self):
        st = self.mon_last
        if st and not st['stopped'] and (st['mask'] or self.mon_step_over is not None):
            if self.app.dev.idle() and not self.app.dev.user_busy() and self.app.nb.select() == str(self.frame):
                self.mon_refresh(quiet=True)

    def _prof_open(self, ev):
        row = self.prof_tv.identify_row(ev.y)
        if row:
            self.sub.select(2)
            self.disassemble(int(row), {int(row): 1})

    # ------------------------------------------------------------------- helpers ---
    def run(self, name, fn, done=None, quiet=False, light=True):
        self.app.run(name, fn, done=done, quiet=quiet, light=light)

    def _target_slot(self):
        slot = self.app.dev.last_started
        if slot is not None:
            return slot
        guess = next((s for s in range(16) if self.app.slots[s] and any(
            k in self.app.slots[s]['name'].lower() for k in ('c64', 'kawari', 'chameleon'))), 0)
        return simpledialog.askinteger(APP, 'Which slot holds the running C64 core?\n'
                                            '(ChamGUI did not start it, so it does not know.)',
                                       initialvalue=guess, minvalue=0, maxvalue=15, parent=self.root)

    def _is_oem(self, slot):
        """The OEM core (slot 0 / "chameleon ...") returns to its menu when restarted, and its
        C64 RAM is only visible over USB after the menu is left."""
        info = self.app.slots[slot] if slot is not None else None
        return slot == 0 or bool(info and info['name'].lower().startswith('chameleon'))

    OEM_HINT = ('The OEM core shows C64 RAM over USB only after its menu is left: exit the menu to the '
                'READY prompt on the C64, then try again.')

    def _tick(self):
        """Auto refresh for the screen and CPU views (skipped while something else runs)."""
        try:
            idle = self.app.dev.idle() and not self.app.dev.user_busy()
            if idle and self.app.nb.select() == str(self.frame) and self.disk_regs is not None \
                    and time.time() > self.disk_next:
                self.disk_next = time.time() + 3
                self.disk_status()
            elif idle and self.app.nb.select() == str(self.frame):
                if self.scr_auto.get():
                    self.read_screen(quiet=True)
                elif self.cpu_auto.get():
                    self.read_cpu(quiet=True)
                else:
                    self._mon_poll()
        finally:
            self.root.after(1000, self._tick)

    # ------------------------------------------------------------------- running ---
    def open_file(self, path=None):
        if not path:
            path = filedialog.askopenfilename(
                title='Run a C64 program', filetypes=[('C64 programs, disks, tapes, cartridges',
                                                       '*.prg *.d64 *.d71 *.d81 *.g64 *.t64 *.tap *.crt'),
                                                      ('All files', '*.*')])
        if not path:
            return
        try:
            data = open(path, 'rb').read()
        except OSError as e:
            messagebox.showerror(APP, str(e))
            return
        sd = getattr(self.app, 'sd', None)
        if sd:
            sd.auto_save(data, os.path.basename(path), 'local', from_path=path)
        if path.lower().endswith('.crt'):
            self.insert_crt(data, os.path.basename(path))
        elif path.lower().endswith('.g64'):
            self.mount_data(data, os.path.basename(path), path)
        elif path.lower().endswith(DISK_EXT + TAPE_EXT):
            open_image(self, data, os.path.basename(path), path)
        else:
            self.run_prg(data, os.path.basename(path))

    def run_prg(self, prg, label):
        if len(prg) < 3:
            messagebox.showerror(APP, f'{label} is too short to be a PRG.')
            return
        load = prg[0] | prg[1] << 8
        end = load + len(prg) - 2
        if end > 0x10000:
            messagebox.showerror(APP, f'{label}: loads at ${load:04X} and runs past $FFFF.')
            return
        if load in (0x0801, 0x1C01):
            cmd = 'RUN'
            sysaddr = c64.basic_start_line(prg[2:], load)
            what = 'BASIC program' + (f' (starts with SYS {sysaddr})' if sysaddr else '')
        else:
            ans = simpledialog.askstring(APP, f'{label} loads at ${load:04X}-${end - 1:04X}, not at the BASIC '
                                              'start.\n\nStart it with SYS at which address? '
                                              '(leave empty to only load it)',
                                         initialvalue=str(load), parent=self.root)
            if ans is None:
                return
            try:
                addr = parse_num(ans) if ans.strip() else None
            except ValueError:
                messagebox.showerror(APP, f'Not a number: {ans}')
                return
            cmd = f'SYS{addr}' if addr is not None else None
            what = f'machine code at ${load:04X}'
        reset = bool(self.reset_first.get())
        slot = self._target_slot() if reset else None
        if reset and slot is None:
            return
        if reset and self._is_oem(slot):
            reset = False
            self.app.say(f'Slot {slot} is the OEM core: not restarting it (that would bring back its menu).')
        back = slot if slot is not None else self.app.dev.last_started     # for a switch to C128 mode
        switched = []

        def job(ch, p):
            if reset:
                ch.start_core(slot)
                self.app.dev.last_started = slot
                time.sleep(1.5)
                mode = c64.wait_ready_any(ch, 20)
                if not mode:
                    raise ChacoError(f'slot {slot} did not reach the READY prompt with its RAM visible over USB. '
                                     'Is it a C64 or C128 core with USB memory access, and is the SD card in?')
            elif c64.c64_ram_visible(ch):
                mode = 'c64'
                if not c64.at_ready(ch):
                    raise ChacoError('The C64 is not waiting at the READY prompt. Tick "Reset the C64 '
                                     'before running", or get it to READY first.')
            elif c64.c128_mode(ch):
                mode = 'c128'
                if not c64.c128_at_ready(ch):
                    raise ChacoError('The C128 is not waiting at the READY prompt (after a reset it first '
                                     'tries to boot from disk). Wait for READY, or tick "Reset the C64 before running".')
            else:
                raise ChacoError('C64 RAM is not visible over USB: is a C64 core running? ' + self.OEM_HINT)
            # On the C128 core: a C64 BASIC program ($0801) needs C64 mode, a C128 one ($1C01) C128 mode
            if c64.download_present(ch) and c64.c128_state(ch):
                if load == 0x0801 and mode == 'c128':
                    c64.go64(ch)
                    mode = 'c64'
                    switched.append('switched to C64 mode with GO64')
                elif load == 0x1C01 and mode == 'c64':
                    if back is None:
                        raise ChacoError('this is a C128 BASIC program and the C128 core is in C64 mode; tick '
                                         '"Reset the C64 before running" (the core starts in C128 mode)')
                    ch.start_core(back)
                    self.app.dev.last_started = back
                    time.sleep(1.5)
                    mode = c64.wait_ready_any(ch, 20)
                    if mode != 'c128':
                        raise ChacoError(f'slot {back} did not come back in C128 mode at READY')
                    switched.append('restarted the core into C128 mode')
            if mode == 'c128':
                # C128 mode: the core's own PRG loader sets the BASIC 7 pointers
                if not c64.download_present(ch):
                    raise ChacoError('C128 mode needs the C128 core built with the USB download port.')
                st = c64.send_file(ch, c64.FILE_PRG, prg, lambda d: p(d, len(prg), f'Sending {label}'))
                if st['count'] != len(prg):
                    raise ChacoError(f"the core received {st['count']} of {len(prg)} bytes")
                time.sleep(0.3)
                ld, en = load, end
            else:
                ld, en = c64.load_prg(ch, prg, lambda d: p(d, len(prg) - 2, f'Writing {label}'))
            if cmd:
                c64.type_keys(ch, cmd + '\r', c128=mode == 'c128')
            return ld, en, mode

        def done(res):
            ld, en, mode = res
            self.app.say(f'{label}: {what}, ' + ''.join(s + ', ' for s in switched)
                         + f'${ld:04X}-${en - 1:04X} written'
                         + (' in C128 mode' if mode == 'c128' else '')
                         + (f', typed {cmd}.' if cmd else ' (not started).'))
            self.app.history('run prg', name=label, load=f'${ld:04X}', end=f'${en:04X}', command=cmd, slot=slot)
            self.app._fill_slots()
        self.run(f'Running {label}', job, done=done, light=False)

    # ---------------------------------------------------------------- cartridges ---
    def open_crt(self):
        path = filedialog.askopenfilename(title='Insert a cartridge',
                                          filetypes=[('C64 and C128 cartridges', '*.crt'),
                                                     ('C128 internal function ROM', '*.bin *.rom'),
                                                     ('All files', '*.*')])
        if not path:
            return
        if path.lower().endswith(('.bin', '.rom')):
            self.load_function_rom(path)
        else:
            self.open_file(path)

    def _slot_name(self):
        slot = self.app.dev.last_started
        info = self.app.slots[slot] if slot is not None and self.app.slots[slot] else None
        return info['name'].lower() if info else ''

    def load_function_rom(self, path):
        data = open(path, 'rb').read()
        label = os.path.basename(path)
        if len(data) > 0x8000:
            messagebox.showerror(APP, f'{label} is {len(data)} bytes; an internal function ROM is at most 32 KB.')
            return
        if not messagebox.askyesno(APP, f'Load {label} ({len(data) // 1024} KB) as the C128 internal function '
                                        'ROM? Only the C128 core has one; the C128 restarts.'):
            return

        def job(ch, p):
            if not c64.download_present(ch):
                raise ChacoError('this core cannot load files over USB.')
            st = c64.send_file(ch, c64.FILE_IFR, data, lambda d: p(d, len(data), f'Sending {label}'))
            if st['count'] != len(data):
                raise ChacoError(f"the core received {st['count']} of {len(data)} bytes")
            return st
        self.run(f'Loading {label}', job, light=False,
                 done=lambda st: self.app.say(f'{label}: internal function ROM loaded, the C128 restarted.'))

    def insert_crt(self, data, label):
        try:
            info = c64.parse_crt(data)
        except ValueError as e:
            messagebox.showerror(APP, f'{label}: {e}')
            return
        if info['c128'] and info['hw'] == 4:
            try:
                data = c64.fix_md128_banks(data)
            except ValueError as e:
                messagebox.showerror(APP, f'{label}: {e}')
                return
        hw = info['hw_name'] or f"type {info['hw']} (unknown to ChamGUI)"
        if info['hw_name'] is None and not messagebox.askyesno(
                APP, f"{label} is hardware {hw}. The core will probably not run it.\n\nSend it anyway?"):
            return
        running = self._slot_name()             # '' when the slot names have not been read
        if info['c128'] and running and '128' not in running and not messagebox.askyesno(
                APP, f'{label} is a C128 cartridge (external function ROM). Only the C128 core can use it, '
                     'and the running core does not look like the C128 core.\n\nSend it anyway?'):
            return

        def job(ch, p):
            if not c64.download_present(ch):
                raise ChacoError('this core cannot load files over USB. Cartridges need the C64 port core '
                                 'built with the USB download port; on other cores load the .crt from the OSD.')
            st = c64.send_file(ch, c64.FILE_CRT, data, lambda d: p(d, len(data), f'Sending {label}'))
            if st['count'] != len(data):
                raise ChacoError(f"the core received {st['count']} of {len(data)} bytes")
            return st

        def done(st):
            self.app.say(f"{label}: \"{info['name']}\", {hw}, {len(info['chips'])} ROM banks "
                         f"({info['rom'] // 1024} KB) sent; cartridge {'attached' if st['cart'] else 'NOT attached'}, "
                         'the C64 restarted with it.')
            self.app.history('insert cartridge', name=label, title=info['name'], hw=info['hw'],
                             size=len(data), attached=st['cart'])
        self.run(f'Inserting {label}', job, done=done, light=False)

    def detach_crt(self):
        def job(ch, p):
            if not c64.download_present(ch):
                raise ChacoError('this core cannot remove a cartridge over USB; use the OSD.')
            c64.detach_cartridge(ch)
            time.sleep(0.5)
            return c64.download_state(ch)
        self.run('Removing the cartridge', job,
                 done=lambda st: self.app.say('Cartridge removed, the C64 restarted.' if not st['cart']
                                              else 'The cartridge is still attached.'))

    def reset_c64(self):
        slot = self._target_slot()
        if slot is None:
            return
        if self._is_oem(slot) and not messagebox.askyesno(
                APP, f'Slot {slot} looks like the OEM core. Restarting it brings back its menu, and C64 RAM '
                     'stays hidden from USB until you leave the menu on the C64.\n\nRestart anyway?'):
            return

        def job(ch, p):
            ch.start_core(slot)
            self.app.dev.last_started = slot
            time.sleep(1.5)
            return c64.wait_ready_any(ch, 20)
        self.run('Resetting the C64', job,
                 done=lambda mode: self.app.say(f'Slot {slot} restarted' + (
                     ', READY in C128 mode.' if mode == 'c128' else ', READY.' if mode else
                     '; no READY prompt seen over USB.')))

    def check(self):
        def job(ch, p):
            vis = c64.c64_ram_visible(ch)
            pcs, port = c64.cpu_samples(ch)
            ready = c64.at_ready(ch) if vis else False
            disk = chaco.disk_state(ch)
            return vis, pcs, port, ready, disk

        def done(res):
            vis, pcs, port, ready, disk = res
            self._disk_show(disk[1] if disk else None)
            if not vis:
                self.status.set('C64 RAM is not visible over USB: no C64 core running, or it has no USB memory '
                                'access, or (OEM core) its menu is still open: leave the menu to READY.')
            else:
                s = 'C64 RAM visible over USB'
                s += ', CPU samples available' if pcs else ', no CPU samples (core has no debug window)'
                s += ', at READY.' if ready else ', not at READY (a program is running).'
                self.status.set(s)
        self.run('Checking the C64', job, done=done)

    # -------------------------------------------------------------------- screen ---
    def read_screen(self, quiet=False):
        txt = self.scr_addr.get().strip().lower()
        try:
            fixed = None if txt in ('', 'auto') else parse_num(txt)
        except ValueError:
            messagebox.showerror(APP, f'Not an address: {txt}')
            return

        def job(ch, p):
            kind = 'vic'
            if fixed is not None:
                addr = fixed
            elif not c64.c64_ram_visible(ch) and c64.c128_mode(ch):
                kind, addr = c64.c128_screen(ch)         # C128 mode: from the C128 KERNAL's variables
            else:
                addr = ch.read_mem(0x0288, 1)[0] << 8
            cols = 80 if kind == 'vdc' else 40
            return addr, cols, kind, ch.read_mem(addr, cols * 25)

        def done(res):
            addr, cols, kind, data = res
            lower = bool(self.scr_lower.get())
            self.scr.configure(state='normal', width=cols + 2,
                               font=('Consolas', 14 if cols == 40 else 10))
            self.scr.delete('1.0', 'end')
            for row in range(25):
                for col in range(cols):
                    code = data[row * cols + col]
                    self.scr.insert('end', c64.screen_char(code, lower), ('rev',) if code & 0x80 else ())
                if row < 24:
                    self.scr.insert('end', '\n')
            self.scr.configure(state='disabled')
            if not quiet:
                self.app.say('Screen read from ' + (
                    f'VDC RAM ${addr - c64.VDC_RAM:04X} (80 columns, USB 0x{addr:06X}; the core\'s copy of VDC RAM '
                    'misses the VDC\'s block fills, so areas cleared since the start may show old characters)'
                    if kind == 'vdc' else f'${addr:04X}') + '.')
        self.run('Reading the screen', job, done=done, quiet=quiet)

    # -------------------------------------------------------------------- memory ---
    def _range(self):
        try:
            a = parse_num(self.mem_addr.get(), 0) & 0xFFFF
            n = max(1, min(parse_num(self.mem_len.get(), 0x100), 0x10000 - a))
        except ValueError:
            messagebox.showerror(APP, 'Address and length must be numbers ($C000, 0xC000 or 49152).')
            return None
        return a, n

    def _page(self, d):
        r = self._range()
        if r:
            a, n = r
            self.mem_addr.set(f'${(a + d * n) & 0xFFFF:04X}')
            self.read_memory()

    def read_memory(self):
        r = self._range()
        if not r:
            return
        a, n = r
        def done(res):
            data, note = res
            self._set(self.mem, self._hexdump(data, a))
            self.mem_note.set(f'${a:04X}-${a + n - 1:04X}: {note}')
        self.run(f'Reading ${a:04X}', lambda ch, p: self._read(ch, a, n), done=done)

    def _read(self, ch, a, n):
        if self.as_cpu.get():
            return c64.read_as_cpu(ch, a, n)
        return ch.read_mem(a, n), 'RAM'

    @staticmethod
    def _hexdump(data, base):
        out = []
        for i in range(0, len(data), 16):
            row = data[i:i + 16]
            hx = ' '.join(f'{b:02X}' for b in row[:8]) + '  ' + ' '.join(f'{b:02X}' for b in row[8:])
            asc = ''.join(chr(b) if 32 <= b < 127 else '.' for b in row)
            out.append(f'${base + i:04X}  {hx:<48}  {asc}')
        return '\n'.join(out)

    def write_bytes(self):
        ans = simpledialog.askstring(APP, 'Write bytes into C64 RAM.\nFormat: address followed by hex bytes, '
                                          'for example:\n  $D020 00\n  $C000 A9 00 8D 20 D0 60', parent=self.root)
        if not ans:
            return
        parts = ans.replace(',', ' ').split()
        try:
            addr = parse_num(parts[0])
            data = bytes(int(x.lstrip('$'), 16) for x in parts[1:])
        except (ValueError, IndexError):
            messagebox.showerror(APP, 'Could not read that. Example: $C000 A9 00 60')
            return
        if not data or addr + len(data) > 0x10000:
            messagebox.showerror(APP, 'Give an address and at least one byte, inside $0000-$FFFF.')
            return

        def done(_):
            self.app.say(f'Wrote {len(data)} bytes at ${addr:04X}.')
            self.app.history('write memory', addr=f'${addr:04X}', bytes=data.hex(' '))
            self.read_memory()
        self.run(f'Writing ${addr:04X}', lambda ch, p: ch.write_mem(addr, data), done=done)

    def save_memory(self):
        r = self._range()
        if not r:
            return
        a, n = r
        prg = messagebox.askyesno(APP, 'Save as a PRG (with the 2-byte load address)?\n\nNo = raw bytes.')
        path = filedialog.asksaveasfilename(title='Save C64 memory', defaultextension='.prg' if prg else '.bin',
                                            initialfile=f'mem_{a:04x}.{"prg" if prg else "bin"}')
        if not path:
            return

        def done(data):
            with open(path, 'wb') as f:
                f.write((bytes([a & 0xFF, a >> 8]) if prg else b'') + data)
            self.app.say(f'Saved ${a:04X}-${a + n - 1:04X} to {path}.')
        self.run(f'Reading ${a:04X}', lambda ch, p: ch.read_mem(a, n, lambda d: p(d, n, 'Reading memory')),
                 done=done)

    def load_file(self):
        path = filedialog.askopenfilename(title='Load a file into C64 RAM',
                                          filetypes=[('PRG or raw', '*.prg *.bin'), ('All files', '*.*')])
        if not path:
            return
        data = open(path, 'rb').read()
        is_prg = path.lower().endswith('.prg') and len(data) > 2
        default = f'${data[0] | data[1] << 8:04X}' if is_prg else self.mem_addr.get()
        ans = simpledialog.askstring(APP, f'Load {os.path.basename(path)} at which address?'
                                          + ('\n(PRG: its own load address is filled in)' if is_prg else ''),
                                     initialvalue=default, parent=self.root)
        if not ans:
            return
        addr = parse_num(ans)
        body = data[2:] if is_prg else data
        if addr + len(body) > 0x10000:
            messagebox.showerror(APP, 'That runs past $FFFF.')
            return
        self.run(f'Loading {os.path.basename(path)}',
                 lambda ch, p: ch.write_mem(addr, body, lambda d: p(d, len(body), 'Writing memory')),
                 done=lambda _: self.app.say(f'{os.path.basename(path)}: {len(body)} bytes at ${addr:04X}.'))

    # ----------------------------------------------------------------- disassembly ---
    def disassemble(self, addr=None, mark=None):
        try:
            a = parse_num(self.dis_addr.get(), 0) & 0xFFFF if addr is None else addr
        except ValueError:
            messagebox.showerror(APP, 'Not an address.')
            return
        self.dis_addr.set(f'${a:04X}')
        n = min(0x80, 0x10000 - a)

        def done(res):
            data, note = res
            self.dis.configure(state='normal')
            self.dis.delete('1.0', 'end')
            last = a
            for ad, b, text, ok in c64.disassemble(data, a, 40):
                tags = []
                if not ok:
                    tags.append('ill')
                if mark and ad in mark:
                    tags.append('pc')
                hits = f'   <- CPU x{mark[ad]}' if mark and ad in mark else ''
                self.dis.insert('end', f'${ad:04X}  {b.hex(" ").upper():<9} {text}{hits}\n', tuple(tags))
                last = ad + len(b)
            self.dis.insert('end', f'\n({note})')
            self.dis.configure(state='disabled')
            self.dis_end = last
        self.run(f'Reading ${a:04X}', lambda ch, p: self._read(ch, a, n), done=done)

    def dis_next(self):
        if self.dis_end is not None:
            self.disassemble(self.dis_end & 0xFFFF)

    def dis_cpu(self):
        def done(res):
            pcs, port = res
            if not pcs:
                messagebox.showinfo(APP, 'This core has no CPU samples.')
                return
            count = collections.Counter(pcs)
            start = max(0, min(pcs) - 8) if max(pcs) - min(pcs) < 0x60 else count.most_common(1)[0][0] - 8
            self.disassemble(start & 0xFFFF, count)
        self.run('Sampling the CPU', lambda ch, p: c64.cpu_samples(ch), done=done)

    # ------------------------------------------------------------------------ CPU ---
    def read_cpu(self, quiet=False):
        def done(res):
            pcs, port = res
            if not pcs:
                self._set(self.cpu, 'No CPU samples: this core has no debug window at $40000000.')
                return
            count = collections.Counter(pcs)
            lines = [f'CPU port $01 = ${port:02X}  (LORAM {port & 1}, HIRAM {port >> 1 & 1}, CHAREN {port >> 2 & 1})',
                     '', 'Samples (address bus):']
            lines.append('  ' + ' '.join(f'${p:04X}' for p in pcs))
            lines.append('')
            lines.append('Most frequent:')
            for addr, n in count.most_common(6):
                lines.append(f'  ${addr:04X}  x{n}  {region(addr)}')
            if all(p in c64.READY_LOOP for p in pcs):
                lines.append('\nThe CPU is in the KERNAL keyboard loop: BASIC is at READY.')
            self._set(self.cpu, '\n'.join(lines))
        self.run('Sampling the CPU', lambda ch, p: c64.cpu_samples(ch), done=done, quiet=quiet)


def region(a):
    if a < 0x100:
        return 'zero page'
    if a < 0x200:
        return 'stack'
    if a < 0x400:
        return 'system area'
    if a < 0x800:
        return 'screen (default)'
    if 0xA000 <= a < 0xC000:
        return 'BASIC ROM (or RAM)'
    if 0xD000 <= a < 0xE000:
        return 'I/O'
    if a >= 0xE000:
        return 'KERNAL ROM (or RAM)'
    return 'RAM'


def open_image(tab, data, name, path=None, then=None):
    """Show the directory of a disk image (.d64/.d71/.d81) or tape (.t64/.tap) to pick a PRG.
    A .tap is decoded in a thread (a long recording takes several seconds); then(picker)
    is called with the window, or None."""
    def show(img, err):
        picker = None
        if isinstance(err, tape.TurboTape):
            messagebox.showwarning(APP, str(err))
        elif isinstance(err, (ValueError, IndexError, struct_error)):
            messagebox.showerror(APP, f'{name}: {err}')
        elif err:
            raise err
        else:
            picker = DiskPicker(tab, img, name, path)
        if then:
            then(picker)

    if not name.lower().endswith('.tap'):
        try:
            img = tape.open_tape(data, name) if name.lower().endswith(TAPE_EXT) else c64.DiskImage(data, name)
        except Exception as e:      # noqa: BLE001 - show() sorts it out
            return show(None, e)
        return show(img, None)
    res = {}

    def work():
        try:
            res['img'] = tape.open_tape(data, name)
        except Exception as e:      # noqa: BLE001
            res['err'] = e
    th = threading.Thread(target=work, daemon=True)
    th.start()
    if getattr(tab, 'app', None):
        tab.app.say(f'Reading the tape {name}...')

    def poll():
        if th.is_alive():
            tab.root.after(100, poll)
        else:
            show(res.get('img'), res.get('err'))
    tab.root.after(100, poll)


class DiskPicker:
    """Directory of a disk image or tape; double-click (or Run) a PRG to run it."""

    def __init__(self, tab, disk, label, path=None):
        self.tab, self.disk, self.label, self.path = tab, disk, label, path
        w = self.win = tk.Toplevel(tab.root)
        name, did = disk.disk_name()
        w.title(f'{label} - {disk.kind.upper()}')
        w.geometry('520x420')
        w.transient(tab.root)
        what = disk.summary() if hasattr(disk, 'summary') else f'{disk.kind.upper()}, {disk.tracks} tracks'
        ttk.Label(w, text=f'"{name}" {did}    ({what})',
                  font=('Consolas', 11, 'bold')).pack(anchor='w', padx=8, pady=(8, 4))
        self.tv = ttk.Treeview(w, columns=('blocks', 'name', 'type'), show='headings', selectmode='browse')
        for c, t, wd in (('blocks', 'Blocks', 60), ('name', 'Name', 260), ('type', 'Type', 80)):
            self.tv.heading(c, text=t)
            self.tv.column(c, width=wd, anchor='w')
        self.tv.pack(fill='both', expand=True, padx=8)
        self.entries = disk.directory()
        first_prg = None
        for i, e in enumerate(self.entries):
            typ = (e['type'] + ('' if e['closed'] else '*') + ('<' if e['locked'] else '')
                   + ('!' if e.get('error') else ''))
            self.tv.insert('', 'end', iid=str(i), values=(e['blocks'], f'"{e["name"]}"', typ))
            if first_prg is None and e['type'] == 'PRG':
                first_prg = str(i)
        if first_prg:
            self.tv.selection_set(first_prg)
        if not self.entries:
            ttk.Label(w, text='No files.' if disk.kind in ('t64', 'tap') else
                      'No CBM directory entries (a CP/M disk, or an empty one).',
                      foreground='#a00').pack(anchor='w', padx=8)
        self.tv.bind('<Double-1>', lambda ev: self.go())
        bar = ttk.Frame(w)
        bar.pack(fill='x', padx=8, pady=8)
        ttk.Button(bar, text='Run', command=self.go).pack(side='left')
        mountable = getattr(disk, 'mountable', disk.kind != 'd81')
        ttk.Button(bar, text='Mount + LOAD', command=self.mount_load,
                   state='normal' if mountable else 'disabled').pack(side='left', padx=(6, 0))
        ttk.Button(bar, text='Mount only', command=self.mount_only,
                   state='normal' if mountable else 'disabled').pack(side='left', padx=(6, 0))
        ttk.Button(bar, text='Save PRG as...', command=self.save).pack(side='left', padx=6)
        ttk.Button(bar, text='Close', command=w.destroy).pack(side='right')
        hint = ('Run copies the PRG straight into memory (fast, one file only). Mount + LOAD puts '
                'the image on drive 8 and types LOAD, so loaders that read more files work.')
        if disk.kind in ('t64', 'tap'):
            hint = ('Run copies the PRG straight into memory (fast, one file only). A program that loads '
                    'more files from the tape will not find them: the cores have no tape drive over USB.')
        ttk.Label(w, text=hint,
                  foreground='#555', wraplength=500, justify='left').pack(anchor='w', padx=8, pady=(0, 8))

    def _selected(self):
        sel = self.tv.selection()
        if not sel:
            return None
        e = self.entries[int(sel[0])]
        if e['type'] != 'PRG':
            messagebox.showinfo(APP, 'Only PRG files can be run.', parent=self.win)
            return None
        try:
            return e, self.disk.read_file(e)
        except ValueError as ex:
            messagebox.showerror(APP, f'Could not read "{e["name"]}": {ex}', parent=self.win)
            return None

    def go(self):
        r = self._selected()
        if r:
            e, data = r
            self.win.destroy()
            self.tab.run_prg(data, f'{self.label}: {e["name"]}')

    def mount_only(self):
        self.win.destroy()
        self.tab.mount_data(self.disk.data, self.label, self.path)

    def mount_load(self):
        r = self._selected()
        if not r:
            return
        e, data = r
        name = e['name']
        load = data[0] | data[1] << 8 if len(data) >= 2 else None
        tab = self.tab
        reset = bool(tab.reset_first.get())
        slot = tab._target_slot() if reset else None
        if reset and slot is None:
            return
        if reset and tab._is_oem(slot):
            reset = False
        self.win.destroy()

        def then(ch, p):
            name_, secs, notes = tab._load_job(ch, p, name, load == 0x0801, load in (0x0801, 0x1C01),
                                               False, slot, mounted=True)
            return f'LOAD"{name_}" took {secs:.0f} s; ' + ', '.join(notes) + '.'

        def mount():
            tab.mount_data(self.disk.data, self.label, self.path, then=then)
        if not reset:
            mount()
            return
        # a restart drops the mounted image: settle a changed one first; the mount
        # then finds the drive empty and does not ask again

        def restart(ch, p):
            ch.start_core(slot)
            tab.app.dev.last_started = slot
            time.sleep(1.5)
            if not c64.wait_ready_any(ch, 20):
                raise ChacoError(f'slot {slot} did not reach READY with its RAM visible over USB.')
        tab.guarded(lambda: tab.run(f'Resetting slot {slot}', restart,
                                    done=lambda _: tab.root.after(100, mount), light=False))

    def save(self):
        r = self._selected()
        if r:
            e, data = r
            path = filedialog.asksaveasfilename(parent=self.win, defaultextension='.prg',
                                                initialfile=e['name'].lower().replace('/', '_') + '.prg')
            if path:
                with open(path, 'wb') as f:
                    f.write(data)
