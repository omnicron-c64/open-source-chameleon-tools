"""The SD tab: browse and change the files on the Chameleon's SD card while the
core0 menu core runs (chaco.Core0FS over the core's mailbox). Upload, download,
new folder, rename and delete; drop files or folders from the desktop to upload.
Below it: a copy of the card on the PC (mirror.py), new files saved into it, and Sync to
SD for what is new or changed."""
import os
import time
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk

from . import mirror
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
        self._build_mirror(f)
        nb.bind('<<NotebookTabChanged>>', self._tab_changed, add='+')

    # ------------------------------------------------------------- PC mirror ---
    def _build_mirror(self, f):
        st = self.app.store.settings
        self.mirror = self.app.mirror = mirror.Mirror(self.app.store.root)
        self.mirror_stop = False
        box = ttk.LabelFrame(f, text='Copy of the SD card on the PC', padding=6)
        box.pack(fill='x', pady=(8, 0))
        row = ttk.Frame(box)
        row.pack(fill='x')
        ttk.Label(row, text='Folder').pack(side='left')
        self.m_folder = tk.StringVar(value=self.mirror.folder)
        ttk.Entry(row, textvariable=self.m_folder, state='readonly').pack(side='left', fill='x', expand=True,
                                                                         padx=4)
        ttk.Button(row, text='Choose...', command=self.choose_mirror).pack(side='left')
        ttk.Label(row, text='Card folder').pack(side='left', padx=(12, 2))
        self.m_card = tk.StringVar(value=self.mirror.card_dir)
        ce = ttk.Entry(row, textvariable=self.m_card, width=16)
        ce.pack(side='left')
        ce.bind('<Return>', lambda ev: self.set_card_dir())
        ce.bind('<FocusOut>', lambda ev: self.set_card_dir())
        row2 = ttk.Frame(box)
        row2.pack(fill='x', pady=(4, 0))
        for text, cmd in (('This folder is a copy of the card', self.mark_copy), ('Scan', self.mirror_scan),
                          ('Sync to SD...', self.sync), ('Stop sync', self.stop_sync),
                          ('Open folder', self.open_mirror)):
            ttk.Button(row2, text=text, command=cmd).pack(side='left', padx=(0, 4))
        self.m_a64 = tk.BooleanVar(value=st.get('mirror_auto_a64', False))
        self.m_local = tk.BooleanVar(value=st.get('mirror_auto_local', False))
        self.m_sort = tk.BooleanVar(value=st.get('mirror_sort', True))
        row3 = ttk.Frame(box)
        row3.pack(fill='x', pady=(4, 0))
        for text, var in (('Save Assembly64 downloads here', self.m_a64),
                          ('Save files I run or play here', self.m_local),
                          ('Sort into category/type folders (Games/D64/..., Music/HVSC/...)', self.m_sort)):
            ttk.Checkbutton(row3, text=text, variable=var, command=self._save_mirror_opts).pack(side='left',
                                                                                               padx=(0, 12))
        self.m_info = tk.StringVar()
        ttk.Label(box, textvariable=self.m_info, foreground='#555', wraplength=1000,
                  justify='left').pack(anchor='w', pady=(4, 0))
        self._mirror_status()

    def _save_mirror_opts(self):
        st = self.app.store.settings
        st['mirror_auto_a64'], st['mirror_auto_local'] = bool(self.m_a64.get()), bool(self.m_local.get())
        st['mirror_sort'] = bool(self.m_sort.get())
        self.app.store.save_settings()

    def _mirror_status(self, plan=None):
        m = self.mirror
        if not m.folder:
            self.m_info.set('Copy the card into a PC folder with a card reader, choose that folder, and press '
                            '"This folder is a copy of the card". New files saved into it then go to the card '
                            'with Sync to SD (only what is new or changed: the card takes about 13 KB/s).')
            return
        n, size = m.summary()
        text = f'{n} files, {mirror_human(size)}; on the card under {m.card_dir}. '
        text += f'Marked as a copy of the card {m.baseline}.' if m.baseline else \
            'Not yet marked as a copy of the card: every file counts as new.'
        if plan:
            text += (f'  To sync: {len(plan["new"])} new, {len(plan["changed"])} changed '
                     f'({mirror_human(plan["bytes"])}, about {fmt_secs(plan["seconds"])}); '
                     f'{len(plan["gone"])} gone from the folder.')
        self.m_info.set(text)

    def choose_mirror(self):
        path = filedialog.askdirectory(title='Folder with a copy of the SD card', mustexist=True)
        if not path:
            return
        self.mirror.set_folder(path, self.m_card.get())
        self.m_folder.set(self.mirror.folder)
        self.mirror_scan()

    def set_card_dir(self):
        if self.m_card.get().strip() in ('', self.mirror.card_dir):
            self.m_card.set(self.mirror.card_dir)
            return
        if self.mirror.files and not messagebox.askyesno(
                APP, 'A new card folder starts a new list of what is on the card (the folder\'s files then '
                     'count as new until marked as a copy). Change it?'):
            self.m_card.set(self.mirror.card_dir)
            return
        self.mirror.set_folder(self.mirror.folder, self.m_card.get())
        self.m_card.set(self.mirror.card_dir)
        self._mirror_status()

    def open_mirror(self):
        if self.mirror.folder:
            self.app.open_path(self.mirror.folder)

    def mirror_scan(self):
        if not self.mirror.folder:
            messagebox.showinfo(APP, 'Choose the folder with the copy of the card first.')
            return
        self._mirror_status(self.mirror.plan())

    def mark_copy(self):
        m = self.mirror
        if not m.folder:
            messagebox.showinfo(APP, 'Choose the folder with the copy of the card first.')
            return
        if not messagebox.askyesno(APP, f'Is {m.folder} a current copy of the card (made with a card reader), '
                                        f'with the card\'s {m.card_dir} in it?\n\nEvery file in it then counts '
                                        'as already on the card; only files saved or changed afterwards go to '
                                        'the card with Sync to SD.'):
            return
        m.mark_baseline()
        self.app.history('sd mirror baseline', folder=m.folder, files=m.summary()[0])
        self.mirror_scan()

    def auto_save(self, data, name, kind, subcat=None, from_path=None):
        """Called by the other tabs: kind 'a64' (a download) or 'local' (a file run or played)."""
        on = self.m_a64.get() if kind == 'a64' else self.m_local.get()
        if not on or not self.mirror.folder:
            return
        try:
            rel, wrote = self.mirror.save_file(data, name, subcat, bool(self.m_sort.get()), from_path)
        except OSError as e:
            self.app.say(f'Could not save {name} into the SD card copy: {e}')
            return
        if wrote:
            self.app.say(f'Saved {name} into the SD card copy as {rel} (Sync to SD puts it on the card).')
            self._mirror_status()

    def stop_sync(self):
        self.mirror_stop = True

    def sync(self):
        m = self.mirror
        if not m.folder:
            messagebox.showinfo(APP, 'Choose the folder with the copy of the card first.')
            return
        plan = m.plan()
        self._mirror_status(plan)
        if not plan['new'] and not plan['changed'] and not plan['gone']:
            messagebox.showinfo(APP, 'The card is up to date: nothing new or changed in the folder.')
            return
        SyncDialog(self, plan)

    def run_sync(self, plan, delete):
        m = self.mirror
        uploads = [(rel, size, 'new') for rel, size in plan['new']] + \
                  [(rel, size, 'changed') for rel, size in plan['changed']]
        total = plan['bytes'] or 1
        self.mirror_stop = False

        def job(fs, p):
            made, sent, done_bytes, skipped, deleted = set(), 0, 0, 0, 0
            parts = [x for x in m.card_dir.strip('/').split('/') if x]
            for i in range(len(parts)):
                d = '/' + '/'.join(parts[:i + 1])
                fs.mkdir(d, exist_ok=True)
                made.add(d)
            for k, (rel, size, why) in enumerate(uploads):
                if self.mirror_stop:
                    break
                cp = m.card_path(rel)
                dirs = cp.split('/')[1:-1]
                for i in range(len(dirs)):
                    d = '/' + '/'.join(dirs[:i + 1])
                    if d not in made:
                        fs.mkdir(d, exist_ok=True)
                        made.add(d)
                local = os.path.join(m.folder, *rel.split('/'))
                try:
                    st = os.stat(local)
                    with open(local, 'rb') as fh:
                        data = fh.read()
                except OSError:
                    continue                    # gone since the plan
                if why == 'new':
                    on = fs.stat(cp)
                    if on and not on[1] & DIR and on[0] == len(data):
                        m.mark_on_card(rel, st.st_size, st.st_mtime)   # already there (same size)
                        skipped += 1
                        done_bytes += size
                        continue
                label = f'{k + 1}/{len(uploads)} {rel}'
                base = done_bytes
                fs.write_file(cp, data, lambda d, b=base, lb=label: p(b + d, total, lb))
                m.mark_on_card(rel, st.st_size, st.st_mtime)
                done_bytes += size
                sent += 1
                if sent % 20 == 0:
                    m.save()
            if delete and not self.mirror_stop:
                for rel in plan['gone']:
                    cp = m.card_path(rel)
                    on = fs.stat(cp)
                    if on and not on[1] & DIR:
                        fs.remove(cp)
                        deleted += 1
                    m.forget(rel)
            m.save()
            return sent, skipped, deleted, self.mirror_stop

        def done(res):
            sent, skipped, deleted, stopped = res
            msg = (f'Sync to SD: {sent} file(s) uploaded' + (f', {skipped} already on the card' if skipped else '')
                   + (f', {deleted} deleted on the card' if deleted else '') + (' (stopped)' if stopped else '')
                   + '.')
            self.app.say(msg)
            self.app.history('sd sync', uploaded=sent, already=skipped, deleted=deleted, stopped=stopped,
                             folder=m.folder, card=m.card_dir)
            self.mirror_scan()

        def failed(msg):
            m.save()
            self.mirror_scan()
        self.app.run(f'Sync to SD ({len(uploads)} file(s))', lambda ch, p: job(chaco.Core0FS(ch), p),
                     done=done, failed=failed)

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


def mirror_human(n):
    return human(n)


def fmt_secs(s):
    s = int(s + 0.5)
    if s < 60:
        return f'{s} s'
    if s < 3600:
        return f'{s // 60} min {s % 60} s'
    return f'{s // 3600} h {s % 3600 // 60} min'


class SyncDialog:
    """The plan for Sync to SD: what will be uploaded, and (only if ticked) deleted."""

    def __init__(self, tab, plan):
        self.tab, self.plan = tab, plan
        w = self.win = tk.Toplevel(tab.root)
        w.title('Sync to SD')
        w.geometry('760x460')
        w.transient(tab.root)
        m = tab.mirror
        ttk.Label(w, text=f'From {m.folder} to the card\'s {m.card_dir}: {len(plan["new"])} new and '
                          f'{len(plan["changed"])} changed file(s), {human(plan["bytes"])}, about '
                          f'{fmt_secs(plan["seconds"])} at 13 KB/s.', wraplength=740,
                  justify='left').pack(anchor='w', padx=8, pady=(8, 4))
        tf = ttk.Frame(w)
        tf.pack(fill='both', expand=True, padx=8)
        tv = ttk.Treeview(tf, columns=('what', 'size'), selectmode='none')
        tv.heading('#0', text='File', anchor='w')
        tv.heading('what', text='Action', anchor='w')
        tv.heading('size', text='Size', anchor='e')
        tv.column('#0', width=480)
        tv.column('what', width=150)
        tv.column('size', width=90, anchor='e')
        sb = ttk.Scrollbar(tf, command=tv.yview)
        tv.configure(yscrollcommand=sb.set)
        tv.pack(side='left', fill='both', expand=True)
        sb.pack(side='right', fill='y')
        rows = ([(r, 'upload (new)', human(s)) for r, s in plan['new']]
                + [(r, 'upload (changed)', human(s)) for r, s in plan['changed']]
                + [(r, 'gone from the PC', '') for r in plan['gone']])
        for i, (r, what, size) in enumerate(rows[:5000]):
            tv.insert('', 'end', iid=str(i), text=r, values=(what, size))
        if len(rows) > 5000:
            tv.insert('', 'end', text=f'... and {len(rows) - 5000} more', values=('', ''))
        self.delete = tk.BooleanVar(value=False)
        if plan['gone']:
            ttk.Checkbutton(w, variable=self.delete,
                            text=f'Also delete on the card the {len(plan["gone"])} file(s) that are gone from '
                                 f'the folder').pack(anchor='w', padx=8, pady=(6, 0))
        ttk.Label(w, text='A new file that is already on the card with the same size is not sent again. '
                          'Nothing on the card is deleted unless the box above is ticked. Needs the core0 menu '
                          'core running; Stop sync stops after the file being sent.',
                  foreground='#555', wraplength=740, justify='left').pack(anchor='w', padx=8, pady=(4, 0))
        bar = ttk.Frame(w)
        bar.pack(fill='x', padx=8, pady=8)
        ttk.Button(bar, text='Start', command=self.start).pack(side='left')
        ttk.Button(bar, text='Cancel', command=w.destroy).pack(side='right')

    def start(self):
        delete = bool(self.delete.get())
        if not self.plan['new'] and not self.plan['changed'] and not delete:
            self.win.destroy()
            return
        if delete and not messagebox.askyesno(
                APP, f'Delete {len(self.plan["gone"])} file(s) on the SD card? They are gone from the PC folder, '
                     'so this cannot be undone.', parent=self.win):
            return
        self.win.destroy()
        self.tab.run_sync(self.plan, delete)
