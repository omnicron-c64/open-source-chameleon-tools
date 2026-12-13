"""The Console tab: bytes a core sends to the PC on its own, through the USB
chip's undocumented command 9Eh (see docs/USB-MICROCONTROLLER.md). Needs a core
with the chameleon_usb tx patch (hdl/chameleon_usb-tx.patch)."""
import threading
import time
import tkinter as tk
from tkinter import filedialog, ttk

APP = 'ChamGUI'


class ConsoleTab:
    def __init__(self, app, nb):
        self.app, self.root = app, app.root
        self.stop = threading.Event()
        self.buf, self.lock = bytearray(), threading.Lock()
        self.total, self.listening, self.outfile = 0, False, None
        f = ttk.Frame(nb, padding=8)
        nb.add(f, text='Console')
        bar = ttk.Frame(f)
        bar.pack(fill='x', pady=(0, 6))
        self.btn = ttk.Button(bar, text='Start listening', command=self.toggle)
        self.btn.pack(side='left')
        self.hex = tk.BooleanVar(value=False)
        ttk.Checkbutton(bar, text='Show as hex', variable=self.hex).pack(side='left', padx=10)
        ttk.Button(bar, text='Clear', command=self.clear).pack(side='left', padx=4)
        ttk.Button(bar, text='Save to file while listening...', command=self.pick_file).pack(side='left', padx=4)
        self.file_var = tk.StringVar(value='')
        ttk.Label(bar, textvariable=self.file_var, foreground='#444').pack(side='left', padx=6)
        self.stat = tk.StringVar(value='Not listening.')
        ttk.Label(f, textvariable=self.stat, foreground='#444').pack(anchor='w', pady=(0, 4))
        fr = ttk.Frame(f)
        fr.pack(fill='both', expand=True)
        self.text = tk.Text(fr, wrap='char', font=('Consolas', 10), state='disabled')
        sb = ttk.Scrollbar(fr, command=self.text.yview)
        self.text.configure(yscrollcommand=sb.set)
        self.text.pack(side='left', fill='both', expand=True)
        sb.pack(side='right', fill='y')
        ttk.Label(f, text='Shows bytes the running core sends to the PC on its own (USB command 9Eh). Only cores '
                         'built with the chameleon_usb transmit patch send anything. While listening, other USB '
                         'actions wait: stop listening first. The USB chip keeps only 32 bytes, so about '
                         '10 KB/s arrive without loss.', foreground='#666', wraplength=1000,
                  justify='left').pack(anchor='w', pady=(4, 0))
        self._pump()

    def pick_file(self):
        path = filedialog.asksaveasfilename(title='Append received bytes to', defaultextension='.bin',
                                            initialfile='console.bin')
        if path:
            self.outfile = path
            self.file_var.set(path)

    def clear(self):
        self.text.configure(state='normal')
        self.text.delete('1.0', 'end')
        self.text.configure(state='disabled')

    def toggle(self):
        if self.listening:
            self.stop.set()
            return
        if self.app.dev.user_busy():
            self.app.say('Busy; start listening when the current operation has finished.')
            return
        self.stop.clear()
        self.listening = True
        self.btn.configure(text='Stop listening')
        start, out = time.time(), self.outfile

        def job(ch, p):
            n = 0
            fh = open(out, 'ab') if out else None
            try:
                while not self.stop.is_set():
                    data = ch.fpga_rx()
                    if data:
                        n += len(data)
                        with self.lock:
                            self.buf += data
                        if fh:
                            fh.write(data)
            finally:
                if fh:
                    fh.close()
            return n, time.time() - start

        def done(res):
            n, secs = res
            self.listening = False
            self.btn.configure(text='Start listening')
            self.stat.set(f'Stopped: {n} bytes in {secs:.1f} s.')
            self.app.history('console', bytes=n, seconds=round(secs, 1), file=out)

        def failed(msg):
            self.listening = False
            self.btn.configure(text='Start listening')
            self.stat.set(f'Stopped: {msg}')
        self.app.dev.submit('Listening', job, done, failed, quiet=False, light=False)
        self.started = start

    def _pump(self):
        with self.lock:
            data, self.buf = bytes(self.buf), bytearray()
        if data:
            self.total += len(data)
            if self.hex.get():
                txt = ' '.join(f'{b:02X}' for b in data) + ' '
            else:
                txt = ''.join(chr(b) if 32 <= b < 127 or b in (10, 9) else '\n' if b == 13 else '.' for b in data)
            self.text.configure(state='normal')
            self.text.insert('end', txt)
            if int(self.text.index('end-1c').split('.')[0]) > 5000:
                self.text.delete('1.0', '1000.0')
            self.text.see('end')
            self.text.configure(state='disabled')
        if self.listening:
            self.stat.set(f'Listening: {self.total} bytes received this session.')
        self.root.after(100, self._pump)
