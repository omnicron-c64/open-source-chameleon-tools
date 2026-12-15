"""The SID player tab: play .sid tunes (PSID/RSID) on a running C64 core (C64 port,
Kawari cart core, C128 core in C64 mode) through sid.py, with a playlist folder,
song selector and, with the HVSC song-length database, auto-advance."""
import os
import time
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from . import c64, sid
from .device import ChacoError

APP = 'ChamGUI'
ADVANCE = ('Manual', 'Next song', 'Next tune')


class SidTab:
    def __init__(self, app, nb):
        self.app, self.root = app, app.root
        st = app.store.settings
        self.tune = None                 # SidFile loaded in the tab
        self.playing = None              # {'tune', 'song', 'stub', 'start', 'length'} while playing
        self.lengths = {}
        self.playlist = []               # paths in the playlist folder
        f = ttk.Frame(nb, padding=8)
        nb.add(f, text='SID player')
        self.frame = f

        bar, self.btn = app._buttons(f, [
            ('Open .sid...', self.open_file), ('Play', self.play), ('Stop', self.stop), (None, None),
            ('Previous tune', lambda: self.step_tune(-1)), ('Next tune', lambda: self.step_tune(1)), (None, None),
            ('Playlist folder...', self.choose_folder), ('Song lengths...', self.choose_lengths)])

        info = ttk.LabelFrame(f, text='Tune', padding=6)
        info.pack(fill='x')
        self.vars = {}
        for r, (key, label) in enumerate((('title', 'Title'), ('author', 'Author'), ('released', 'Released'),
                                          ('format', 'Format'), ('file', 'File'))):
            ttk.Label(info, text=label + ':').grid(row=r, column=0, sticky='w')
            v = self.vars[key] = tk.StringVar(value='')
            ttk.Label(info, textvariable=v, font=('Segoe UI', 10, 'bold' if key == 'title' else 'normal')
                      ).grid(row=r, column=1, sticky='w', padx=6)
        ctl = ttk.Frame(f)
        ctl.pack(fill='x', pady=6)
        ttk.Label(ctl, text='Song').pack(side='left')
        self.song = tk.IntVar(value=1)
        self.song_box = ttk.Spinbox(ctl, from_=1, to=1, width=5, textvariable=self.song, command=self._song_changed)
        self.song_box.pack(side='left', padx=(4, 2))
        self.songs_lbl = tk.StringVar(value='of 1')
        ttk.Label(ctl, textvariable=self.songs_lbl).pack(side='left', padx=(0, 12))
        ttk.Label(ctl, text='When a song ends').pack(side='left')
        self.advance = tk.StringVar(value=st.get('sid_advance', 'Manual'))
        cb = ttk.Combobox(ctl, textvariable=self.advance, values=ADVANCE, width=10, state='readonly')
        cb.pack(side='left', padx=4)
        cb.bind('<<ComboboxSelected>>', lambda ev: self._save())
        ttk.Label(ctl, text='or after').pack(side='left', padx=(8, 2))
        self.default_len = tk.StringVar(value=str(st.get('sid_default_len', 180)))
        e = ttk.Entry(ctl, textvariable=self.default_len, width=5)
        e.pack(side='left')
        e.bind('<FocusOut>', lambda ev: self._save())
        ttk.Label(ctl, text='s without a known length').pack(side='left', padx=(2, 12))
        self.reset_first = tk.BooleanVar(value=st.get('sid_reset_first', True))
        ttk.Checkbutton(ctl, text='Restart the core before playing', variable=self.reset_first,
                        command=self._save).pack(side='left', padx=8)
        self.status = tk.StringVar(value='Stopped.')
        ttk.Label(f, textvariable=self.status, font=('Consolas', 10)).pack(anchor='w', pady=(0, 4))

        tf = ttk.Frame(f)
        tf.pack(fill='both', expand=True)
        cols = ('title', 'author', 'released', 'songs')
        self.tv = ttk.Treeview(tf, columns=cols, selectmode='browse')
        self.tv.heading('#0', text='File', anchor='w')
        for c, t, w in (('title', 'Title', 220), ('author', 'Author', 200), ('released', 'Released', 180),
                        ('songs', 'Songs', 60)):
            self.tv.heading(c, text=t, anchor='w')
            self.tv.column(c, width=w)
        self.tv.column('#0', width=220)
        sb = ttk.Scrollbar(tf, command=self.tv.yview)
        self.tv.configure(yscrollcommand=sb.set)
        self.tv.pack(side='left', fill='both', expand=True)
        sb.pack(side='right', fill='y')
        self.tv.bind('<<TreeviewSelect>>', self._pick)
        self.tv.bind('<Double-1>', lambda ev: self.play())
        self.tv.bind('<Return>', lambda ev: self.play())
        self.folder_var = tk.StringVar(value='No playlist folder.')
        ttk.Label(f, textvariable=self.folder_var, foreground='#555').pack(anchor='w', pady=(4, 0))
        hint = ('Plays on the running C64 core (C64 port, Kawari, C128 core in C64 mode): the tune goes into C64 '
                'RAM over USB with a small player stub, started from the READY prompt. Stop returns to READY; '
                'tunes that never give control back are stopped by restarting the core. '
                'Song lengths: HVSC Songlengths.md5.')
        if app.dnd:
            hint += ' Drop a .sid file or a folder here.'
            f.drop_target_register(app.dnd.DND_FILES)
            f.dnd_bind('<<Drop>>', self._drop)
        ttk.Label(f, text=hint, foreground='#666', wraplength=1000, justify='left').pack(anchor='w')

        if st.get('sid_lengths') and os.path.exists(st['sid_lengths']):
            self._load_lengths(st['sid_lengths'], quiet=True)
        if st.get('sid_folder') and os.path.isdir(st['sid_folder']):
            self._fill_folder(st['sid_folder'])
        self._tick()

    # ------------------------------------------------------------------ settings ---
    def _save(self):
        st = self.app.store.settings
        st['sid_reset_first'] = bool(self.reset_first.get())
        st['sid_advance'] = self.advance.get()
        try:
            st['sid_default_len'] = max(5, int(self.default_len.get()))
        except ValueError:
            pass
        self.app.store.save_settings()

    def choose_lengths(self):
        path = filedialog.askopenfilename(title='HVSC song-length database',
                                          filetypes=[('Songlengths.md5', '*.md5 *.txt'), ('All files', '*.*')])
        if path:
            self._load_lengths(path)

    def _load_lengths(self, path, quiet=False):
        try:
            self.lengths = sid.load_songlengths(path)
        except OSError as e:
            messagebox.showerror(APP, str(e))
            return
        self.app.store.settings['sid_lengths'] = path
        self.app.store.save_settings()
        if not quiet:
            self.app.say(f'Song lengths: {len(self.lengths)} tunes from {path}.')
        self._show()

    # ------------------------------------------------------------------ playlist ---
    def choose_folder(self):
        path = filedialog.askdirectory(title='Playlist folder (its .sid files, with subfolders)',
                                       initialdir=self.app.store.settings.get('sid_folder') or None)
        if path:
            self._fill_folder(path)

    def _fill_folder(self, folder):
        self.app.store.settings['sid_folder'] = folder
        self.app.store.save_settings()
        self.playlist = []
        for dirpath, dirs, files in os.walk(folder):
            dirs.sort()
            for name in sorted(files, key=str.lower):
                if name.lower().endswith('.sid'):
                    self.playlist.append(os.path.join(dirpath, name))
                    if len(self.playlist) >= 5000:
                        break
        self.tv.delete(*self.tv.get_children())
        for i, p in enumerate(self.playlist):
            try:
                with open(p, 'rb') as fh:
                    t = sid.SidFile(fh.read(), os.path.basename(p))
                vals = (t.title, t.author, t.released, t.songs)
            except (OSError, ValueError):
                vals = ('(not a valid .sid)', '', '', '')
            self.tv.insert('', 'end', iid=str(i), text=os.path.relpath(p, folder), values=vals)
        self.folder_var.set(f'Playlist: {folder} ({len(self.playlist)} tunes)')

    def _pick(self, _ev=None):
        sel = self.tv.selection()
        if sel:
            self.load_path(self.playlist[int(sel[0])], quiet=True)

    def _drop(self, ev):
        paths = self.root.tk.splitlist(ev.data)
        if paths and os.path.isdir(paths[0]):
            self._fill_folder(paths[0])
        elif paths:
            self.load_path(paths[0])
            self.play()

    def step_tune(self, d):
        if not self.playlist:
            messagebox.showinfo(APP, 'Choose a playlist folder first.')
            return
        sel = self.tv.selection()
        i = (int(sel[0]) + d) % len(self.playlist) if sel else 0
        self.tv.selection_set(str(i))
        self.tv.see(str(i))
        self.load_path(self.playlist[i], quiet=True)
        self.play()

    # --------------------------------------------------------------------- tunes ---
    def open_file(self):
        path = filedialog.askopenfilename(title='Open a SID tune', filetypes=[('SID tunes', '*.sid'),
                                                                              ('All files', '*.*')])
        if path:
            self.load_path(path)

    def load_path(self, path, quiet=False):
        try:
            with open(path, 'rb') as fh:
                data = fh.read()
            self.load_data(data, os.path.basename(path))
        except (OSError, ValueError) as e:
            if not quiet:
                messagebox.showerror(APP, str(e))
            return False
        sd = getattr(self.app, 'sd', None)
        if sd and not quiet:            # a tune opened or dropped, not each one of a playlist
            sd.auto_save(data, os.path.basename(path), 'local', from_path=path)
        return True

    def load_data(self, data, label):
        """Show a tune in the tab (raises ValueError if it is not a .sid). Used by the Assembly64 tab."""
        self.tune = sid.SidFile(data, label)
        self.song_box.configure(to=self.tune.songs)
        self.song.set(self.tune.start_song)
        self._show()

    def _length(self, tune, song):
        secs = self.lengths.get(tune.md5)
        if secs and song <= len(secs):
            return secs[song - 1]
        return None

    def _show(self):
        t = self.tune
        if not t:
            return
        self.vars['title'].set(t.title)
        self.vars['author'].set(t.author)
        self.vars['released'].set(t.released)
        self.vars['format'].set(t.describe())
        self.vars['file'].set(t.name)
        n = self._song()
        self.songs_lbl.set(f'of {t.songs}' + (f'  (start song {t.start_song})' if t.songs > 1 else '')
                           + (f'   length {sid.fmt_time(self._length(t, n))}' if self.lengths else ''))

    def _song(self):
        try:
            return max(1, min(int(self.song.get()), self.tune.songs if self.tune else 1))
        except (ValueError, tk.TclError):
            return 1

    def _song_changed(self):
        self._show()
        if self.playing and self.playing['tune'] is self.tune:
            self.play()

    # ------------------------------------------------------------------- playing ---
    def play(self, song=None):
        t = self.tune
        if not t:
            messagebox.showinfo(APP, 'Open a .sid file first.')
            return
        song = song or self._song()
        self.song.set(song)
        reset = bool(self.reset_first.get())
        c64tab = self.app.c64
        slot = c64tab._target_slot() if reset else None
        if reset and slot is None:
            return
        if reset and c64tab._is_oem(slot):
            reset = False
            self.app.say(f'Slot {slot} is the OEM core: not restarting it (that would bring back its menu).')
        old = self.playing
        self.playing = None

        def job(ch, p):
            if reset:
                ch.start_core(slot)
                self.app.dev.last_started = slot
                time.sleep(1.5)
                mode = c64.wait_ready_any(ch, 20)
                if not mode:
                    raise ChacoError(f'slot {slot} did not reach the READY prompt with its RAM visible over USB')
            elif old and old['stub'] is not None:
                if not sid.stop(ch, old['stub']):
                    raise ChacoError('the playing tune did not stop; tick "Restart the core before playing"')
                time.sleep(0.3)
                c64.wait_ready(ch, 5)
            go64 = not c64.c64_ram_visible(ch) and c64.c128_mode(ch)
            if go64:                         # C128 core in C128 mode: the player needs C64 mode
                if not c64.c128_at_ready(ch):
                    raise ChacoError('the C128 is not at the READY prompt, so it cannot be switched to C64 mode')
                c64.go64(ch)
            res = sid.play(ch, t, song, p)
            res['go64'] = go64
            return res

        def done(res):
            length = self._length(t, song)
            self.playing = {'tune': t, 'song': song, 'stub': res['stub'], 'start': time.time(),
                            'length': length, 'pal': res['pal'], 'count': None}
            self.app.say(f'Playing "{t.title}" song {song}/{t.songs} ({"PAL" if res["pal"] else "NTSC"} C64'
                         + (', switched from C128 mode with GO64' if res['go64'] else '') + f'): {res["how"]}.')
            self.app.history('sid play', name=t.name, title=t.title, song=song, slot=slot)
            self._show()
        self.run(f'Playing {t.title or t.name}', job, done=done, light=False)

    def stop(self):
        pl = self.playing
        self.playing = None
        if pl is None:
            self.status.set('Stopped.')
            return
        slot = self.app.dev.last_started
        can_reset = slot is not None and not self.app.c64._is_oem(slot)

        def job(ch, p):
            if pl['stub'] is not None and sid.stop(ch, pl['stub']):
                return 'stub'
            if can_reset:
                ch.start_core(slot)
                time.sleep(1.5)
                c64.wait_ready_any(ch, 20)
                return 'reset'
            return None

        def done(how):
            if how == 'stub':
                self.app.say('SID player stopped; the C64 is back at READY.')
            elif how == 'reset':
                self.app.say(f'Stopped by restarting slot {slot}.')
            else:
                self.app.say('Could not stop the tune: ChamGUI does not know which slot to restart. '
                             'Restart the core from the Slots tab.')
            self.status.set('Stopped.')
        self.run('Stopping the tune', job, done=done, light=False)

    def run(self, name, fn, done=None, light=True, quiet=False):
        self.app.run(name, fn, done=done, light=light, quiet=quiet)

    def _advance(self):
        pl = self.playing
        mode = self.advance.get()
        if mode == 'Next song' and pl['song'] < pl['tune'].songs:
            self.play(pl['song'] + 1)
        elif mode in ('Next song', 'Next tune') and self.playlist:
            self.step_tune(1)
        else:
            self.stop()

    def _tick(self):
        try:
            pl = self.playing
            if pl:
                el = time.time() - pl['start']
                length = pl['length']
                if length is None and self.advance.get() != 'Manual':
                    try:
                        length = float(self.default_len.get())
                    except ValueError:
                        length = None
                self.status.set(f'Playing song {pl["song"]}/{pl["tune"].songs}  {sid.fmt_time(el)}'
                                + (f' / {sid.fmt_time(length)}' if length else '')
                                + (f'   ({pl["count"]} play calls seen)' if pl['count'] is not None else ''))
                if pl['stub'] is not None and self.app.dev.idle() and not self.app.dev.user_busy():
                    org = pl['stub']

                    def got(state, p=pl):
                        if state and p is self.playing:
                            p['count'] = (p['count'] or 0) + ((state['count'] - p.get('raw', state['count'])) & 0xFF)
                            p['raw'] = state['count']
                    self.app.run('SID status', lambda ch, p: sid.stub_state(ch, org), done=got, quiet=True)
                if length and self.advance.get() != 'Manual' and el >= length and not self.app.dev.user_busy():
                    self._advance()
        finally:
            self.root.after(1000, self._tick)
