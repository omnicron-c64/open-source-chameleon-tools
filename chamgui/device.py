"""Background worker that owns the Chameleon USB connection.

All USB work runs on one thread, one job at a time, so the GUI never blocks
and two operations never talk to the chip at once. Results, progress and
errors come back as events on a queue that the GUI polls.
"""
import os
import queue
import sys
import threading
import time
import traceback

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'chaco'))
import chaco  # noqa: E402

SLOT_SIZE = chaco.SLOT_SIZE
FLASH_SIZE = chaco.FLASH_SIZE
CONFIG_OFFSET = chaco.CONFIG_OFFSET
ChacoError = chaco.ChacoError
SETTLE_S = 8.0                      # how long a fresh connection may take to answer


class Chameleon(chaco.Chameleon):
    """chaco.Chameleon that waits out the USB chip's busy time after a (re)connect.

    When the cable is plugged in again, the chip reloads the running core, which
    takes a few seconds; a command sent meanwhile gets no reply. So a fresh
    connection first waits until the chip answers, and a core start that gets no
    reply is sent once more."""

    def __init__(self):
        super().__init__()
        end = time.monotonic() + SETTLE_S
        while True:
            try:
                self.version()
                break
            except ChacoError:
                if time.monotonic() > end:
                    raise
                self._drain()

    core_gen = 0        # counts core starts on this connection (the core0 link re-checks after one)

    def start_core(self, slot):
        self.core_gen += 1
        try:
            return super().start_core(slot)
        except ChacoError as e:
            if 'timeout' not in str(e):
                raise
        time.sleep(1.0)
        self._drain()
        return super().start_core(slot)


class Job:
    def __init__(self, name, fn, done=None, failed=None, quiet=False, light=False):
        self.name, self.fn, self.done, self.failed, self.quiet = name, fn, done, failed, quiet
        self.light = light              # short read/write that may wait in the queue


class Device:
    """fn(ch, progress) runs on the worker thread; progress(done, total, label)."""

    def __init__(self):
        self.jobs = queue.Queue()
        self.events = queue.Queue()
        self.ch = None
        self.busy = False
        self.user_jobs = 0              # queued or running jobs that are not background polls
        self.heavy_jobs = 0             # of those: flash, backup and other long jobs
        self.last_started = None        # slot this program last started (None = unknown)
        self.conn_id = 0                # counts USB connections opened
        threading.Thread(target=self._run, daemon=True).start()

    # --- called from the GUI thread ------------------------------------------------
    def submit(self, name, fn, done=None, failed=None, quiet=False, light=False):
        if not quiet:
            self.user_jobs += 1
            if not light:
                self.heavy_jobs += 1
        self.jobs.put(Job(name, fn, done, failed, quiet, light))

    def user_busy(self):
        return self.user_jobs > 0

    def heavy_busy(self):
        return self.heavy_jobs > 0

    def idle(self):
        return not self.busy and self.jobs.empty()

    # --- worker thread ---------------------------------------------------------------
    def _post(self, kind, *args):
        self.events.put((kind,) + args)

    def _connect(self):
        if self.ch is None:
            self.ch = Chameleon()
            self.conn_id += 1
            self._post('connected')
        return self.ch

    def _drop(self):
        if self.ch is not None:
            try:
                self.ch.close()
            except Exception:
                pass
        self.ch = None
        self._post('disconnected')

    def _run(self):
        while True:
            job = self.jobs.get()
            self.busy = True
            if not job.quiet:
                self._post('begin', job.name)
            try:
                ch = self._connect()

                def progress(done, total, label=job.name):
                    self._post('progress', label, done, total)
                result = job.fn(ch, progress)
                self._post('result', job, result)
            except Exception as e:      # noqa: BLE001 - report everything to the GUI
                if not isinstance(e, ChacoError):
                    detail = traceback.format_exc(limit=3)
                else:
                    detail = ''
                # Reopen the connection after any failure. When the cable is pulled and put
                # back, the old handle fails with 'USB write failed' (not only a timeout),
                # and reusing it kept failing; a fresh open also drops stale replies.
                if self.ch is not None:
                    self._drop()
                self._post('error', job, str(e), detail)
            finally:
                self.busy = False
                if not job.quiet:
                    self.user_jobs -= 1
                    if not job.light:
                        self.heavy_jobs -= 1
                    self._post('end', job.name)


# --- operations used by the GUI (run on the worker thread) ------------------------

def menu_first(ch):
    """Before writing flash: start the menu core, then reset the FPGA.
    Flashing while a USB-bridge core ran once timed out mid-write and hung USB."""
    ch.start_core(0)
    time.sleep(1.0)
    ch.fpga_reset(force=True)


def require_no_sd(ch):
    fw, sd = ch.version()
    if sd:
        raise ChacoError('An SD card is detected. Take it out before writing flash '
                         '(put it back afterwards; most cores need it).')


def device_info(ch, with_flash_id=False):
    fw, sd = ch.version()
    st = ch.status()
    info = {'firmware': fw, 'sd': sd, 'state23': ch.ident(), 'status': st}
    if with_flash_id:
        info['flash_id'] = ch.flash_id()
    return info


def read_slot_table(ch):
    out = []
    for slot in range(16):
        try:
            info = chaco.read_coreinfo(ch, slot)
        except ChacoError:
            info = None
        out.append(info)
    return out


def read_range(ch, addr, length, progress, label):
    data = bytearray()
    step = 0x4000
    while len(data) < length:
        n = min(step, length - len(data))
        data += ch.read_flash(addr + len(data), n)
        progress(len(data), length, label)
    return bytes(data)


def write_and_verify(ch, img, addr, progress, label='Flashing'):
    ln = len(img)
    ch.write_flash(img, addr, lambda d: progress(d, ln, label))
    back = read_range(ch, addr, ln, progress, 'Verifying')
    if back != img:
        bad = next(i for i in range(ln) if back[i] != img[i])
        raise ChacoError(f'VERIFY FAILED at {addr + bad:08x}: wrote {img[bad]:02x}, read {back[bad]:02x}')


def names_from_image(data, base=0):
    """Core names of the slots in a flash image (or one slot at base 0)."""
    def reader(addr, n):
        return data[addr:addr + n]
    names = []
    count = len(data) // SLOT_SIZE
    for slot in range(count):
        b = base + slot * SLOT_SIZE
        rom_off = int.from_bytes(reader(b, 3), 'big')
        name = None
        if 0x29 < rom_off <= 0xFFFFF:
            tail = reader(b + rom_off - 8, 8)
            info_off = int.from_bytes(tail[4:8], 'big')
            if 0x29 < info_off <= 0xFFFFF:
                info = chaco.parse_coreinfo(reader(b + info_off, 0x60))
                if info['magic'] == b'ch64':
                    name = info['name']
        if name is None and reader(b, SLOT_SIZE).count(0xFF) == SLOT_SIZE:
            name = ''
        names.append(name)
    return names
