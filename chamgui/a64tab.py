"""The Assembly64 tab: search the Assembly64 database like the Ultimate's "Assembly 64"
menu, list an item's files and download them. A downloaded .prg, disk image or .crt
runs on the C64 core through the C64 tab, a .sid plays in the SID player tab, and any
file can be saved on the PC or (with the core0 menu core running) on the SD card."""
import os
import queue
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk

from . import assembly64, c64, c64tab
from .device import chaco

APP = 'ChamGUI'
PAGE = 100


def human(n):
    return f'{n:,} bytes' if n < 10240 else f'{n / 1024:.0f} KB'


class A64Tab:
    def __init__(self, app, nb):
        self.app, self.root = app, app.root
        st = app.store.settings
        self.results, self.files = [], []
        self.query, self.offset = None, 0
        self.item = None
        self.cache = {}                  # (item id, category, file id) -> bytes
        self.cats = {}
        self.net = queue.Queue()
        self.net_busy = False
        f = ttk.Frame(nb, padding=8)
        nb.add(f, text='Assembly64')
        self.frame = f

        # Like the Ultimate's search screen: four text fields, then the presets (drop-down
        # lists the server supplies, so they follow the database without a ChamGUI update).
        form = ttk.Frame(f)
        form.pack(fill='x')
        self.v = {k: tk.StringVar(value='') for k, _ in assembly64.TEXT_FIELDS}
        self.v['aql'] = tk.StringVar(value='')
        col = 0
        for key, label in assembly64.TEXT_FIELDS:
            ttk.Label(form, text=label).grid(row=0, column=col, sticky='w')
            e = ttk.Entry(form, textvariable=self.v[key], width=22 if key == 'name' else 14)
            e.grid(row=0, column=col + 1, sticky='w', padx=(2, 8))
            e.bind('<Return>', lambda ev: self.search())
            col += 2
        ttk.Button(form, text='Search', command=self.search).grid(row=0, column=col, padx=4)
        ttk.Button(form, text='Clear', command=self.clear_form).grid(row=0, column=col + 1, padx=4)
        pre = ttk.Frame(f)
        pre.pack(fill='x', pady=(4, 0))
        self.pv, self.combos, self.preset_keys = {}, {}, {}   # preset type -> var, combobox, {shown name: aqlKey}
        labels = {'category': 'Category', 'subcat': 'Subcategory', 'repo': 'Repository', 'type': 'Type',
                  'rating': 'Rating', 'date': 'Year', 'latest': 'Latest', 'sort': 'Sort by', 'order': 'Order'}
        widths = {'subcat': 20, 'repo': 18, 'category': 10, 'latest': 9, 'type': 5, 'rating': 5, 'date': 5}
        for i, key in enumerate(assembly64.PRESET_FIELDS):
            ttk.Label(pre, text=labels[key]).grid(row=0, column=2 * i, sticky='w')
            self.pv[key] = tk.StringVar(value='')
            cb = ttk.Combobox(pre, textvariable=self.pv[key], width=widths.get(key, 8), values=('',), state='readonly',
                              postcommand=self._ensure_presets)
            cb.grid(row=0, column=2 * i + 1, sticky='w', padx=(2, 8))
            self.combos[key] = cb
        adv = ttk.Frame(f)
        adv.pack(fill='x', pady=(4, 6))
        ttk.Label(adv, text='More AQL').pack(side='left')
        e = ttk.Entry(adv, textvariable=self.v['aql'], width=40)
        e.pack(side='left', padx=(2, 12))
        e.bind('<Return>', lambda ev: self.search())
        ttk.Label(adv, text='added as is, e.g. (name:"x") | (name:"y")', foreground='#666').pack(side='left')
        ttk.Label(adv, text='Client id').pack(side='left', padx=(20, 2))
        self.client_id = tk.StringVar(value=st.get('a64_client_id', assembly64.DEFAULT_CLIENT_ID))
        ce = ttk.Entry(adv, textvariable=self.client_id, width=10)
        ce.pack(side='left')
        ce.bind('<FocusOut>', lambda ev: self._save())

        pan = ttk.PanedWindow(f, orient='vertical')
        pan.pack(fill='both', expand=True)
        top = ttk.Frame(pan)
        pan.add(top, weight=3)
        cols = ('group', 'year', 'rating', 'cat', 'updated')
        self.rtv = ttk.Treeview(top, columns=cols, selectmode='browse')
        self.rtv.heading('#0', text='Name', anchor='w')
        self.rtv.column('#0', width=300)
        for c, t, w in (('group', 'Group / author', 220), ('year', 'Year', 50), ('rating', 'Rating', 55),
                        ('cat', 'Category', 150), ('updated', 'Updated', 90)):
            self.rtv.heading(c, text=t, anchor='w')
            self.rtv.column(c, width=w)
        sb = ttk.Scrollbar(top, command=self.rtv.yview)
        self.rtv.configure(yscrollcommand=sb.set)
        self.rtv.pack(side='left', fill='both', expand=True)
        sb.pack(side='right', fill='y')
        self.rtv.bind('<<TreeviewSelect>>', self._item_selected)

        bot = ttk.Frame(pan)
        pan.add(bot, weight=2)
        bar, self.btn = app._buttons(bot, [
            ('More results', self.more), (None, None),
            ('Run on the C64', self.run_file), ('Play SID', self.play_sid), (None, None),
            ('Save to PC...', self.save_pc), ('Save to SD card...', self.save_sd)])
        self.ftv = ttk.Treeview(bot, columns=('size',), selectmode='browse', height=6)
        self.ftv.heading('#0', text='File', anchor='w')
        self.ftv.heading('size', text='Size', anchor='e')
        self.ftv.column('#0', width=420)
        self.ftv.column('size', width=110, anchor='e')
        self.ftv.pack(fill='both', expand=True)
        self.ftv.bind('<Double-1>', lambda ev: self.run_file())
        self.ftv.bind('<Return>', lambda ev: self.run_file())
        self.info = tk.StringVar(value='Search the Assembly64 database (CSDb, Gamebase64, HVSC and more).')
        ttk.Label(f, textvariable=self.info, foreground='#444').pack(anchor='w', pady=(4, 0))
        ttk.Label(f, text='Double-click a file to run it: a .prg or a program on a disk image runs like the C64 '
                         'tab\'s Run, a .crt goes in over the USB download port, a .sid plays in the SID player. '
                         'Data from hackerswithstyle.se; ChamGUI sends the client id above.',
                  foreground='#666', wraplength=1000, justify='left').pack(anchor='w')
        nb.bind('<<NotebookTabChanged>>', self._tab_changed, add='+')
        self._pump()

    def _save(self):
        self.app.store.settings['a64_client_id'] = self.client_id.get().strip() or assembly64.DEFAULT_CLIENT_ID
        self.app.store.save_settings()

    def client(self):
        return assembly64.Assembly64(self.client_id.get().strip() or assembly64.DEFAULT_CLIENT_ID)

    # ------------------------------------------------------- network (own thread) ---
    def bg(self, label, fn, done):
        """Run fn() off the GUI thread (network, not USB); done(result) on the GUI thread."""
        if self.net_busy:
            messagebox.showinfo(APP, 'Still waiting for Assembly64; try again in a moment.')
            return
        self.net_busy = True
        self.info.set(label + '...')

        def work():
            try:
                self.net.put((done, fn(), None))
            except Exception as e:          # noqa: BLE001 - shown to the user
                self.net.put((done, None, e))
        threading.Thread(target=work, daemon=True).start()

    def _pump(self):
        try:
            while True:
                done, res, err = self.net.get_nowait()
                self.net_busy = False
                if err:
                    self.info.set(str(err))
                    self.app.say(str(err))
                    messagebox.showerror(APP, str(err))
                else:
                    done(res)
        except queue.Empty:
            pass
        self.root.after(100, self._pump)

    def _tab_changed(self, _ev):
        if self.app.nb.select() == str(self.frame) and not self.cats and not self.net_busy:
            self.load_presets()

    def _ensure_presets(self):
        """A filter list opened before the filters arrived: fetch them (once at a time)."""
        if not self.cats and not self.net_busy:
            self.load_presets()

    def load_presets(self):
        cl = self.client()

        def done(res):
            presets, cats = res
            self.cats = cats
            for p in presets:
                key = p.get('type')
                if key in self.combos:
                    names = {}
                    for v in p.get('values', []):
                        shown = v.get('name') or v['aqlKey']
                        if shown in names:                  # keep the list unambiguous
                            shown = f"{shown} ({v['aqlKey']})"
                        names[shown] = v['aqlKey']
                    self.preset_keys[key] = names
                    self.combos[key].configure(values=[''] + list(names))
            self.info.set('Assembly64 ready: type a name and press Search.')
        self.bg('Reading Assembly64 filters', lambda: (cl.presets(), cl.categories()), done)

    # ------------------------------------------------------------------- search ---
    def search(self):
        if not self.cats and not self.net_busy:
            self.load_presets()
        text = {k: x.get() for k, x in self.v.items() if k != 'aql'}
        presets = {k: self.preset_keys.get(k, {}).get(x.get(), x.get()) for k, x in self.pv.items()}
        q = assembly64.build_query(text, presets, self.v['aql'].get())
        if not q:
            if not self.cats:       # the filter lists are still empty: say so instead of a dialog
                self.info.set('Loading the filters from Assembly64; type a name or pick a filter when the lists fill.')
            else:
                messagebox.showinfo(APP, 'Type a name, a group, a handle or an event, or pick a filter first.')
            return
        self._save()
        self.query, self.offset = q, 0
        self.results = []
        self.rtv.delete(*self.rtv.get_children())
        self.ftv.delete(*self.ftv.get_children())
        self._fetch()

    def clear_form(self):
        for x in list(self.v.values()) + list(self.pv.values()):
            x.set('')

    def more(self):
        if self.query and len(self.results) == self.offset and self.offset:
            self._fetch()
        else:
            messagebox.showinfo(APP, 'No more results.')

    def _fetch(self):
        cl, q, off = self.client(), self.query, self.offset
        if not self.cats:
            cats_fn = cl.categories
        else:
            cats_fn = lambda: self.cats      # noqa: E731

        def done(res):
            items, cats = res
            self.cats = cats
            for it in items:
                i = len(self.results)
                self.results.append(it)
                who, h = it.get('group', ''), it.get('handle')
                if h and h != who:
                    who = f'{who} / {h}' if who else h
                self.rtv.insert('', 'end', iid=str(i), text=it.get('name', '?'), values=(
                    who, it.get('year') or '', it.get('rating') or '',
                    cats.get(it.get('category'), it.get('category')), (it.get('updated') or '')[:10]))
            self.offset = off + PAGE
            more = ' (More results for the next page)' if len(items) == PAGE else ''
            self.info.set(f'{len(self.results)} result(s) for {q}{more}')
            self.app.history('assembly64 search', query=q, results=len(self.results))
        self.bg('Searching Assembly64', lambda: (cl.search(q, off, PAGE), cats_fn()), done)

    def _item_selected(self, _ev=None):
        sel = self.rtv.selection()
        if not sel:
            return
        it = self.results[int(sel[0])]
        cl = self.client()

        def done(files):
            self.item, self.files = it, files
            self.ftv.delete(*self.ftv.get_children())
            first = None
            for i, e in enumerate(files):
                self.ftv.insert('', 'end', iid=str(i), text=e.get('path', '?'), values=(human(e.get('size', 0)),))
                if first is None and e.get('path', '').lower().endswith(assembly64.RUNNABLE):
                    first = str(i)
            if first:
                self.ftv.selection_set(first)
            self.info.set(f'"{it.get("name")}": {len(files)} file(s).')
        self.bg(f'Reading files of {it.get("name")}', lambda: cl.entries(it['id'], it['category']), done)

    # ---------------------------------------------------------------- downloads ---
    def _with_file(self, then):
        """Download the selected file (cached) and call then(data, name)."""
        sel = self.ftv.selection()
        if not sel or not self.item:
            messagebox.showinfo(APP, 'Select a search result and one of its files first.')
            return
        e = self.files[int(sel[0])]
        it = self.item
        key = (it['id'], it['category'], e['id'])
        name = os.path.basename(e.get('path', 'file'))
        if key in self.cache:
            then(self.cache[key], name)
            return
        cl = self.client()

        def done(data):
            self.cache[key] = data
            if len(self.cache) > 40:
                self.cache.pop(next(iter(self.cache)))
            self.info.set(f'Downloaded {name}, {human(len(data))}.')
            self.app.history('assembly64 download', item=it.get('name'), file=name, size=len(data))
            then(data, name)
        self.bg(f'Downloading {name}', lambda: cl.download(it['id'], it['category'], e['id']), done)

    def run_file(self):
        def go(data, name):
            low = name.lower()
            tab = self.app.c64
            if low.endswith('.sid'):
                self._play(data, name)
            elif low.endswith('.crt'):
                tab.insert_crt(data, name)
            elif low.endswith('.g64'):
                tab.mount_data(data, name)
            elif low.endswith(c64tab.DISK_EXT):
                try:
                    disk = c64.DiskImage(data, name)
                except ValueError as ex:
                    messagebox.showerror(APP, str(ex))
                    return
                c64tab.DiskPicker(tab, disk, name)
            elif low.endswith('.prg'):
                tab.run_prg(data, name)
            else:
                messagebox.showinfo(APP, f'{name}: ChamGUI runs .prg, .d64, .d71, .d81, .g64, .crt and .sid files. '
                                         'Save it instead.')
        self._with_file(go)

    def play_sid(self):
        self._with_file(self._play)

    def _play(self, data, name):
        try:
            self.app.sid.load_data(data, name)
        except ValueError as ex:
            messagebox.showerror(APP, str(ex))
            return
        self.app.nb.select(self.app.sid.frame)
        self.app.sid.play()

    def save_pc(self):
        def go(data, name):
            d = self.app.store.settings.get('a64_save_dir')
            path = filedialog.asksaveasfilename(title='Save the file', initialfile=name, initialdir=d or None)
            if path:
                with open(path, 'wb') as fh:
                    fh.write(data)
                self.app.store.settings['a64_save_dir'] = os.path.dirname(path)
                self.app.store.save_settings()
                self.app.say(f'Saved {name} ({human(len(data))}) to {path}.')
        self._with_file(go)

    def save_sd(self):
        def go(data, name):
            folder = simpledialog.askstring(
                APP, f'Save {name} on the SD card (needs the core0 menu core running).\n\nFolder on the card:',
                initialvalue=self.app.store.settings.get('a64_sd_dir', '/'), parent=self.root)
            if not folder:
                return
            folder = chaco.Core0FS.norm(folder.strip())
            self.app.store.settings['a64_sd_dir'] = folder
            self.app.store.save_settings()
            path = folder.rstrip('/') + '/' + name

            def job(ch, p):
                fs = chaco.Core0FS(ch)
                if folder != '/':
                    fs.mkdir(folder, exist_ok=True)
                fs.write_file(path, data, lambda d: p(d, len(data), f'Writing {name} to SD'))
                return path
            self.app.run(f'Saving {name} to SD', job, done=lambda pth: (
                self.app.say(f'Saved {name} ({human(len(data))}) to SD {pth}.'),
                self.app.history('sd upload', files=1, bytes=len(data), folder=folder, source='assembly64')))
        self._with_file(go)
