"""The SD tab: browse and change the files on the Chameleon's SD card while the
core0 menu core runs (chaco.Core0FS over the core's mailbox). Upload, download,
new folder, rename and delete; drop files or folders from the desktop to upload."""
import os
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk

from .device import chaco

APP = 'ChamGUI'
DIR = chaco.SD_ATTR_DIR


def human(n):
    for unit in ('bytes', 'KB', 'MB', 'GB'):
        if n < 1024 or unit == 'GB':
            return f'{n} {unit}' if unit == 'bytes' else f'{n:.1f} {unit}'
        n /= 1024


def join(folder, name):
    return folder.rstrip('/') + '/' + name


class SDTab:
    def __init__(self, app, nb):
        self.app, self.root = app, app.root
        self.cwd = '/'
        self.entries = []               # (name, size, attr, fdate, ftime) of self.cwd
        f = ttk.Frame(nb, padding=8)
        nb.add(f, text='SD card')
        self.frame = f
        ttk.Label(f, text='For the core0 menu core (v0.3 or later): the files on the SD card, read and written '
                         'through the running core. About 13 KB/s.', foreground='#444').pack(anchor='w',
                                                                                         pady=(0, 6))
        nav = ttk.Frame(f)
        nav.pack(fill='x', pady=(0, 4))
        ttk.Button(nav, text='Up', width=5, command=self.go_up).pack(side='left')
        ttk.Button(nav, text='Root', width=5, command=lambda: self.go('/')).pack(side='left', padx=(4, 0))
        self.path_var = tk.StringVar(value='/')
        e = ttk.Entry(nav, textvariable=self.path_var, font=('Consolas', 10))
        e.pack(side='left', fill='x', expand=True, padx=6)
        e.bind('<Return>', lambda ev: self.go(self.path_var.get()))
        ttk.Button(nav, text='Refresh', command=self.refresh).pack(side='left')

        bar, self.btn = self.app._buttons(f, [
            ('Upload files...', self.upload_files), ('Upload folder...', self.upload_folder),
            ('Download...', self.download), (None, None),
            ('New folder...', self.new_folder), ('Rename...', self.rename), ('Delete...', self.delete),
            (None, None), ('Free space', self.free_space)])

        tf = ttk.Frame(f)
        tf.pack(fill='both', expand=True)
        cols = ('size', 'date')
        self.tv = ttk.Treeview(tf, columns=cols, selectmode='extended')
        self.tv.heading('#0', text='Name', anchor='w')
        self.tv.heading('size', text='Size', anchor='e')
        self.tv.heading('date', text='Modified', anchor='w')
        self.tv.column('#0', width=420)
        self.tv.column('size', width=110, anchor='e')
        self.tv.column('date', width=150)
        sb = ttk.Scrollbar(tf, command=self.tv.yview)
        self.tv.configure(yscrollcommand=sb.set)
        self.tv.pack(side='left', fill='both', expand=True)
        sb.pack(side='right', fill='y')
        self.tv.bind('<Double-1>', self._open)
        self.tv.bind('<Return>', self._open)
        self.tv.bind('<BackSpace>', lambda ev: self.go_up())
        self.tv.bind('<Delete>', lambda ev: self.delete())
        self.tv.bind('<F2>', lambda ev: self.rename())
        self.tv.bind('<F5>', lambda ev: self.refresh())

        self.info_var = tk.StringVar(value='Not read yet: open the tab with core0 running, or press Refresh.')
        ttk.Label(f, textvariable=self.info_var, foreground='#555').pack(anchor='w', pady=(4, 0))
        hint = ('Double-click a folder to open it; Backspace goes up, Delete deletes, F2 renames. '
                'Writing flash needs the card out, so close this tab\'s work first.')
        if self.app.dnd:
            hint += ' Drop files or folders here to upload them into the shown folder.'
            self.tv.drop_target_register(self.app.dnd.DND_FILES)
            self.tv.dnd_bind('<<Drop>>', self._drop)
        ttk.Label(f, text=hint, foreground='#666').pack(anchor='w')
        nb.bind('<<NotebookTabChanged>>', self._tab_changed, add='+')

    # ------------------------------------------------------------------ helpers ---
    def run(self, name, fn, done=None, light=False):
        def job(ch, p):
            return fn(chaco.Core0FS(ch), p)
        self.app.run(name, job, done=done, light=light)

    def _tab_changed(self, _ev):
        # list the card on opening the tab only when the core0 menu is known to run (otherwise
        # the read would end in an error dialog); Refresh still works by hand
        if self.app.nb.select() == str(self.frame) and not self.entries and not self.app.dev.user_busy() \
                and getattr(self.app, '_link_core0', False):
            self.refresh()

    def selected(self):
        """Selected entries as (name, size, attr)."""
        out = []
        by_name = {e[0]: e for e in self.entries}
        for iid in self.tv.selection():
            e = by_name.get(self.tv.item(iid, 'text').rstrip('/'))
            if e:
                out.append(e)
        return out

    # --------------------------------------------------------------- browsing ---
    def go(self, path):
        path = chaco.Core0FS.norm(path.strip() or '/')

        def job(fs, p):
            return fs.version, fs.listdir(path)

        def done(res):
            version, entries = res
            self.cwd = path
            self.path_var.set(path)
            self.entries = entries
            self._fill()
            files = sum(1 for e in entries if not e[2] & DIR)
            self.info_var.set(f'{version}: {path}  ({len(entries) - files} folders, {files} files, '
                              f'{human(sum(e[1] for e in entries if not e[2] & DIR))})')
        self.run(f'Reading SD folder {path}', job, done=done, light=True)

    def refresh(self):
        self.go(self.cwd)

    def go_up(self):
        if self.cwd != '/':
            self.go(self.cwd.rsplit('/', 1)[0] or '/')

    def _open(self, _ev=None):
        sel = self.selected()
        if len(sel) == 1 and sel[0][2] & DIR:
            self.go(join(self.cwd, sel[0][0]))
        elif len(sel) >= 1:
            self.download()

    def _fill(self):
        self.tv.delete(*self.tv.get_children())
        for name, size, attr, fdate, ftime in sorted(self.entries, key=lambda e: (not e[2] & DIR, e[0].lower())):
            isdir = attr & DIR
            self.tv.insert('', 'end', text=name + ('/' if isdir else ''),
                           values=('' if isdir else f'{size:,}', chaco.sd_fmt_date(fdate, ftime).strip()))

    # ----------------------------------------------------------------- upload ---
    def upload_files(self):
        paths = filedialog.askopenfilenames(title=f'Upload to SD {self.cwd}')
        if paths:
            self._upload(list(paths))

    def upload_folder(self):
        path = filedialog.askdirectory(title=f'Upload a folder into SD {self.cwd}')
        if path:
            self._upload([path])

    def _drop(self, ev):
        paths = [p for p in self.root.tk.splitlist(ev.data) if os.path.exists(p)]
        if paths:
            self._upload(paths)

    def _upload(self, paths):
        existing = {e[0].lower() for e in self.entries}
        clash = [os.path.basename(os.path.normpath(p)) for p in paths
                 if os.path.basename(os.path.normpath(p)).lower() in existing]
        if clash and not messagebox.askyesno(
                APP, 'Already on the card in ' + self.cwd + ':\n\n' + '\n'.join(clash[:12])
                + ('\n...' if len(clash) > 12 else '') + '\n\nReplace them (folders are merged)?'):
            return
        plan = []                       # (local file or None for a folder, remote path)
        total = 0
        for p in paths:
            base = os.path.basename(os.path.normpath(p))
            if os.path.isdir(p):
                plan.append((None, join(self.cwd, base)))
                for dirpath, dirs, files in os.walk(p):
                    dirs.sort()
                    rel = os.path.relpath(dirpath, p).replace('\\', '/')
                    rdir = join(self.cwd, base) if rel == '.' else join(join(self.cwd, base), rel)
                    for d in dirs:
                        plan.append((None, join(rdir, d)))
                    for name in sorted(files):
                        lp = os.path.join(dirpath, name)
                        plan.append((lp, join(rdir, name)))
                        total += os.path.getsize(lp)
            else:
                plan.append((p, join(self.cwd, base)))
                total += os.path.getsize(p)
        nfiles = sum(1 for lp, _ in plan if lp)

        def job(fs, p):
            done_bytes = 0
            for lp, rp in plan:
                if lp is None:
                    fs.mkdir(rp, exist_ok=True)
                    continue
                data = open(lp, 'rb').read()
                label = f'Uploading {os.path.basename(lp)}'
                base = done_bytes
                fs.write_file(rp, data, lambda d, b=base, lb=label: p(b + d, total, lb))
                done_bytes += len(data)
            return done_bytes

        def done(n):
            self.app.say(f'Uploaded {nfiles} file(s), {human(n)}, to SD {self.cwd}.')
            self.app.history('sd upload', files=nfiles, bytes=n, folder=self.cwd)
            self.refresh()
        self.run(f'Uploading {nfiles} file(s) to SD', job, done=done)

    # --------------------------------------------------------------- download ---
    def download(self):
        sel = self.selected()
        if not sel:
            messagebox.showinfo(APP, 'Select files or folders on the card first.')
            return
        dest = filedialog.askdirectory(title='Download into this folder',
                                       initialdir=self.app.store.settings.get('sd_download_dir') or None)
        if not dest:
            return
        self.app.store.settings['sd_download_dir'] = dest
        self.app.store.save_settings()
        cwd = self.cwd

        def job(fs, p):
            plan = []                   # (remote, local, size)

            def walk(remote, local):
                os.makedirs(local, exist_ok=True)
                for name, size, attr, _, _ in fs.listdir(remote):
                    if attr & DIR:
                        walk(join(remote, name), os.path.join(local, name))
                    else:
                        plan.append((join(remote, name), os.path.join(local, name), size))
            for name, size, attr, _, _ in sel:
                if attr & DIR:
                    walk(join(cwd, name), os.path.join(dest, name))
                else:
                    plan.append((join(cwd, name), os.path.join(dest, name), size))
            total = sum(s for _, _, s in plan) or 1
            got = 0
            for rp, lp, size in plan:
                base = got
                label = f'Downloading {os.path.basename(lp)}'
                data = fs.read_file(rp, lambda d, b=base, lb=label: p(b + d, total, lb))
                with open(lp, 'wb') as fh:
                    fh.write(data)
                got += len(data)
            return len(plan), got

        def done(res):
            n, got = res
            self.app.say(f'Downloaded {n} file(s), {human(got)}, from SD {cwd} to {dest}.')
        self.run('Downloading from SD', job, done=done)

    # ---------------------------------------------------------------- changes ---
    def new_folder(self):
        name = simpledialog.askstring(APP, f'New folder in {self.cwd}:', parent=self.root)
        if not name or not name.strip():
            return
        path = join(self.cwd, name.strip())

        def done(_):
            self.app.history('sd mkdir', path=path)
            self.refresh()
        self.run('Creating SD folder', lambda fs, p: fs.mkdir(path), done=done, light=True)

    def rename(self):
        sel = self.selected()
        if len(sel) != 1:
            messagebox.showinfo(APP, 'Select one file or folder to rename.')
            return
        old = sel[0][0]
        new = simpledialog.askstring(APP, f'New name for {old}\n(a path starting with / moves it):',
                                     initialvalue=old, parent=self.root)
        if not new or new.strip() == old:
            return
        new = new.strip()
        src = join(self.cwd, old)
        dst = new if new.startswith('/') else join(self.cwd, new)

        def done(_):
            self.app.history('sd rename', old=src, new=dst)
            self.refresh()
        self.run('Renaming on SD', lambda fs, p: fs.cmd(fs.RENAME, fs.norm(src), fs.norm(dst)), done=done,
                 light=True)

    def delete(self):
        sel = self.selected()
        if not sel:
            return
        dirs = [e[0] for e in sel if e[2] & DIR]
        names = '\n'.join(e[0] + ('/' if e[2] & DIR else '') for e in sel[:15]) + ('\n...' if len(sel) > 15 else '')
        warn = '\n\nFolders are deleted with everything in them.' if dirs else ''
        if not messagebox.askyesno(APP, f'Delete from the SD card ({self.cwd})?\n\n{names}{warn}\n\n'
                                        'This cannot be undone.', icon='warning'):
            return
        cwd = self.cwd

        def job(fs, p):
            for i, (name, _, attr, _, _) in enumerate(sel):
                p(i, len(sel), f'Deleting {name}')
                fs.remove(join(cwd, name), recursive=bool(attr & DIR))
            return len(sel)

        def done(n):
            self.app.say(f'Deleted {n} item(s) from SD {cwd}.')
            self.app.history('sd delete', folder=cwd, items=[e[0] for e in sel])
            self.refresh()
        self.run('Deleting on SD', job, done=done)

    def free_space(self):
        def done(res):
            free, total = res
            self.app.say(f'SD card: {free / 1024:.1f} MB free of {total / 1024:.1f} MB.')
            messagebox.showinfo(APP, f'SD card\n\n{human(free * 1024)} free of {human(total * 1024)}')
        self.run('Reading SD free space', lambda fs, p: tuple(fs.cmd(fs.DF, timeout=180)[1][:2]), done=done,
                 light=True)
