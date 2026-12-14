#!/usr/bin/env python3
"""chaco.py - Python replacement for chacocmd (Turbo Chameleon 64 USB tool).

Talks to the Chameleon's PIC over HID (VID 0x18D8, PID 0x201D) using the
34-byte packet protocol from "Chameleon USB Developer Guide" (Beta 9h) plus
the exact sequences of chacocmd (beta, Linux build Nov 24 2025): timeouts,
flash erase/write order, the 0xFF-run skipping "RLE", slot layout built by
--flashrbf, and the status/version byte meanings.

Needs the 'hidapi' Python package (pip install hidapi). No driver install on
Windows: the Chameleon is a plain HID device.

Run "chaco.py -h" for the command list. "chaco.py sd ..." reads and writes
SD card files while the core0 menu core runs. Commands that only read never touch
flash; flash commands reset the FPGA (the running core stops) and refuse to
run while an SD card is detected, like chacocmd.
"""
import argparse
import os
import sys
import time

VID, PID = 0x18D8, 0x201D
SLOT_SIZE = 0x100000
FLASH_SIZE = 0x1000000
SECTOR = 0x10000
CONFIG_OFFSET = 0xF0000          # last 64K of each slot: TC64 configuration data
DEBUG_BASE = 0x40000000          # Kawari cart core USB debug window
VRAM_BASE = 0x600000             # Kawari VRAM in SDRAM (Kawari cart core)


class ChacoError(Exception):
    pass


def log(msg):
    print(msg, file=sys.stderr, flush=True)


class Progress:
    def __init__(self, label, total, enabled=True):
        self.label, self.total, self.enabled = label, max(total, 1), enabled and sys.stderr.isatty()
        self.last = -1

    def __call__(self, done):
        if not self.enabled:
            return
        pct = done * 1000 // self.total
        if pct != self.last:
            self.last = pct
            sys.stderr.write(f'\r{self.label}: {pct // 10}.{pct % 10}% ({done} bytes).')
            if done >= self.total:
                sys.stderr.write('\n')
            sys.stderr.flush()


class Chameleon:
    """One open HID handle to the Chameleon microcontroller."""

    def __init__(self, debug=False):
        try:
            import hid
        except ImportError:
            raise ChacoError("python package 'hidapi' missing: python -m pip install hidapi")
        self.debug = debug
        self.dev = hid.device()
        try:
            self.dev.open(VID, PID)
        except OSError as e:
            raise ChacoError(f'no Chameleon found on USB ({e}); is it plugged in and is chacocmd/ChaCo closed?')
        self.fpga_running = True       # chacocmd starts with fpgarunning = -1: first flash op resets
        self._drain()

    def close(self):
        self.dev.close()

    def _drain(self):
        # drop stale input reports so replies line up with requests
        self.dev.set_nonblocking(1)
        while self.dev.read(64):
            pass
        self.dev.set_nonblocking(0)

    # --- packet layer: 34 bytes = cmd, ctrl, 32 data -------------------------
    def send(self, cmd, ctrl=0, data=b''):
        if len(data) > 32:
            raise ValueError('data > 32 bytes')
        pkt = bytes([cmd & 0xFF, ctrl & 0xFF]) + bytes(data) + bytes(32 - len(data))
        if self.debug:
            log('> ' + pkt.hex(' '))
        n = self.dev.write(b'\x00' + pkt)     # report ID 0 + 34 bytes
        if n < 0:
            raise ChacoError(f'USB write failed for command {cmd:02x}')

    def recv(self, timeout_ms):
        r = bytes(self.dev.read(64, timeout_ms))
        if self.debug:
            log('< ' + r.hex(' '))
        if len(r) < 34:
            raise ChacoError('receive timeout')
        return r

    def xfer(self, cmd, ctrl=0, data=b'', timeout_ms=2000, pre_sleep=0.0):
        self.send(cmd, ctrl, data)
        if pre_sleep:
            time.sleep(pre_sleep)
        return self.recv(timeout_ms)

    def xfer_expect(self, cmd, ctrl=0, data=b'', head=None, timeout_ms=2000):
        """xfer for the memory commands: skip replies that do not start with head (default:
        the command byte). On Windows every program with the Chameleon open receives every
        reply, so another tool's status polls (F0h, 00h, 23h replies) can land in our queue;
        taking one as our answer would leave every later reply one step behind."""
        head = bytes([cmd]) if head is None else head
        self.send(cmd, ctrl, data)
        for _ in range(16):
            r = self.recv(timeout_ms)
            if r[:len(head)] == head:
                return r
        raise ChacoError(f'no reply to command {cmd:02x} (only replies to other commands)')

    # --- microcontroller commands ---------------------------------------------
    def version(self):
        """Returns (firmware, sd_card_detected). chacocmd: data[0]==0 means SD detected."""
        r = self.xfer(0xF0, timeout_ms=2000, pre_sleep=0.01)
        return r[3], r[2] == 0

    def status(self):
        """Raw status bytes (PDF: SPI register, FPGA status, bricked status) plus chacocmd's reading."""
        self.send(0x04)                       # pointer reset, no reply (as chacocmd does)
        r = self.xfer(0x00, timeout_ms=100)
        d = r[2:]
        return {'spi_register': d[0], 'fpga_status': d[1], 'bricked_status': d[2],
                'spi_active': d[0] != 0, 'usb_capable': bool(d[1] & 1), 'core_valid': bool(d[2] & 0xF0),
                'cfgdone': d[9], 'nstatus': d[8]}

    def flash_id(self):
        self.fpga_reset()
        r = self.xfer(0x13, timeout_ms=2000, pre_sleep=0.01)
        return r[2], r[3]

    def fpga_reset(self, force=False):
        if self.fpga_running or force:
            self.send(0x07)
            self.fpga_running = False
            time.sleep(0.4)

    def start_core(self, slot):
        self.fpga_running = False
        self.send(0x06, slot)
        self.fpga_running = True
        time.sleep(0.4)
        r = self.recv(8000)
        return (r[2] << 16) | (r[3] << 8) | r[4]

    def set_jtag_slot(self, slot):
        r = self.xfer(0x08, 0, bytes([slot]), timeout_ms=400)
        if r[3] != slot:
            raise ChacoError('set jtag slot: reply error')

    def start_bootloader(self):
        self.send(0xF1)      # does nothing on firmware 0x10/0x11 (see docs/USB-MICROCONTROLLER.md)

    # --- undocumented commands (found by probing firmware 0x10) -----------------
    def ident(self):
        """Command 23h: echoes the control byte; data byte 0 is 02 with the FPGA
        held in reset and FF with a core running."""
        r = self.xfer(0x23, timeout_ms=300)
        return r[2]

    def fpga_rx(self):
        """Command 9Eh: bytes the FPGA sent that no reply used (up to 32,
        reading empties the buffer). Reply: 80h, count, data."""
        self._drain()
        r = self.xfer(0x9E, timeout_ms=300)
        if r[0] != 0x80:
            raise ChacoError(f'9E: unexpected reply {r[:4].hex(" ")}')
        return r[2:2 + min(r[1], 32)]

    # --- memory of the running core --------------------------------------------
    def read_mem(self, addr, length, progress=None):
        self._drain()                         # stale replies; see xfer_expect
        out = bytearray()
        while len(out) < length:
            n = min(32, length - len(out))
            r = self.xfer_expect(0x90, 0, (addr + len(out)).to_bytes(4, 'little'), head=b'\x80\x20',
                                 timeout_ms=4000)
            out += r[2:2 + n]
            if progress:
                progress(len(out))
        return bytes(out)

    def write_mem(self, addr, data, progress=None):
        self._drain()                         # see xfer_expect
        self.xfer_expect(0x92, 0, addr.to_bytes(4, 'little'))
        done = 0
        try:
            while done < len(data):
                chunk = data[done:done + 32]
                self.xfer_expect(0x93, len(chunk), chunk)
                done += len(chunk)
                if progress:
                    progress(done)
        finally:
            self.xfer_expect(0x9F)

    # --- flash ------------------------------------------------------------------
    def _set_read_ptr(self, addr):
        self.send(0xB0, 0, addr.to_bytes(4, 'little'))

    def _set_write_ptr(self, addr):
        self.send(0xB1, 0, addr.to_bytes(4, 'little'))

    def _flash_read32(self):
        return self.xfer(0x01, timeout_ms=500)[2:34]

    def read_flash(self, addr, length, progress=None):
        self.fpga_reset()
        self._set_read_ptr(addr)
        out = bytearray()
        while len(out) < length:
            out += self._flash_read32()
            if progress:
                progress(min(len(out), length))
        return bytes(out[:length])

    def _erase_sectors(self, first, count, progress=None):
        for i in range(count):
            self.send(0x03, 0, bytes([(first + i) & 0xFF]))
            time.sleep(0.001)
            r = self.recv(2200)
            if r[2] == 0xFF:
                raise ChacoError(f'sector {first + i:#06x} erase failed (status ff)')
            if progress:
                progress(i + 1)

    def erase_flash(self, addr, length, progress=None):
        if addr & 0xFFFF or addr > 0xFFFF0000:
            raise ChacoError('erase: bad address (must be 64K aligned)')
        if length & 0xFFFF or not length:
            raise ChacoError('erase: bad length (must be a multiple of 64K)')
        self.fpga_reset()
        self._set_write_ptr(addr)
        self._erase_sectors(addr >> 16, length >> 16, progress)

    def write_flash(self, data, addr, progress=None):
        """Erase the covered 64K sectors, then program 32-byte blocks.
        Like chacocmd, runs of more than 32 0xFF bytes are skipped (erased flash is 0xFF)."""
        length = len(data)
        if addr & 0xFFFF:
            raise ChacoError('write: bad address (must be 64K aligned)')
        if length & 0xFFFF or not length:
            raise ChacoError('write: bad length (must be a multiple of 64K)')
        self.fpga_reset()
        self._set_write_ptr(addr)
        self._erase_sectors(addr >> 16, length >> 16)
        pos, wptr = 0, addr
        while pos < length:
            run, b = 0, data[pos]
            while run < 0x200 and pos + run < length and data[pos + run] == b:
                run += 1
            if run > 32 and b == 0xFF:
                skip = run & ~31
                pos += skip
                wptr += skip
                self._set_write_ptr(wptr)
            else:
                blk = data[pos:pos + 32]
                self.xfer(0x02, 0, blk + b'\xff' * (32 - len(blk)), timeout_ms=500)
                pos += 32
                wptr += 32
            if progress:
                progress(min(pos, length))


# --- slot layout (Chameleon_USB.pdf section 3 and chacocmd prepareslot) -------------
def reverse_bits(b):
    return int(f'{b:08b}'[::-1], 2)


REV = bytes(reverse_bits(i) for i in range(256))


def core_name_from_path(path):
    base = os.path.basename(path.replace('\\', '/'))
    name = base.split('.', 1)[0].replace('_', ' ')
    return name[:63]


def build_slot_image(rbf, rom=b'', name=''):
    """Same bytes chacocmd --flashrbf writes: 3-byte ROM offset, bit-reversed rbf,
    0x60-byte coreinfo block, ROM data, rest 0xFF. Returns the used length."""
    n = len(rbf)
    if n + len(rom) > 0xFFFFD:
        raise ChacoError('binary size exceeds slot size')
    rom_off = 3 + n + 0x60
    img = bytearray(b'\xff' * SLOT_SIZE)
    img[0:3] = rom_off.to_bytes(3, 'big')
    img[3:3 + n] = rbf.translate(REV)
    nm = name.encode('ascii', 'replace')[:63]
    info = (b'ch64' + (1).to_bytes(4, 'big') + n.to_bytes(4, 'big') + (3).to_bytes(4, 'big') +
            len(rom).to_bytes(4, 'big') + rom_off.to_bytes(4, 'big') +
            nm + bytes(64 - len(nm)) + (0x60).to_bytes(4, 'big') + (3 + n).to_bytes(4, 'big'))
    assert len(info) == 0x60
    img[3 + n:rom_off] = info
    img[rom_off:rom_off + len(rom)] = rom
    return bytes(img), rom_off + len(rom)


def parse_coreinfo(blk):
    """blk = 0x60 bytes of coreinfo."""
    be = lambda o: int.from_bytes(blk[o:o + 4], 'big')
    return {'magic': blk[0:4], 'version': be(4), 'core_len': be(8), 'core_off': be(12),
            'rom_len': be(16), 'rom_off': be(20),
            'name': blk[24:88].split(b'\0', 1)[0].decode('latin-1').rstrip(),
            'info_len': be(88), 'info_off': be(92)}


def read_coreinfo(ch, slot):
    base = slot * SLOT_SIZE
    hdr = ch.read_flash(base, 32)
    rom_off = int.from_bytes(hdr[0:3], 'big')
    if not 0x29 < rom_off <= 0xFFFFF:
        return None
    tail = ch.read_flash(base + rom_off - 8, 32)
    info_len, info_off = int.from_bytes(tail[0:4], 'big'), int.from_bytes(tail[4:8], 'big')
    if not (0x29 < info_off <= 0xFFFFF and 0xF < info_len <= 0xFFFFF):
        return None
    info = parse_coreinfo(ch.read_flash(base + info_off, 0x60))
    if info['magic'] != b'ch64' or info['version'] not in (0, 1):
        return None
    if not (0x29 < info['core_len'] <= 0xFFFFF and 2 < info['core_off'] <= 0xFFFFF and info['rom_len'] <= 0xFFFFF):
        return None
    return info


def hexdump(data, base):
    lines = []
    for i in range(0, len(data), 16):
        row = data[i:i + 16]
        hx = ' '.join(f'{b:02x}' for b in row[:8]) + '  ' + ' '.join(f'{b:02x}' for b in row[8:])
        asc = ''.join(chr(b) if 32 <= b < 127 else '.' for b in row)
        lines.append(f'{base + i:08x}: {hx:<48}  {asc}')
    return '\n'.join(lines)


# --- Kawari cart core helpers ------------------------------------------------------
PC_PAIRS = (0x00, 0x08, 0x0A, 0x0C, 0x0E, 0x12, 0x14, 0x16, 0x18, 0x1A, 0x1C, 0x1E)


def decode_debug(b):
    w = lambda o: b[o] | (b[o + 1] << 8)
    f, k, wa = b[0x20], b[0x25], b[0x28]
    return [
        ('CPU samples', ' '.join(f'${w(o):04X}' for o in PC_PAIRS)),
        ('CPU port $01', f'${b[2]:02X}'),
        ('cart/EXROM/GAME', f'{b[3] >> 7 & 1}/{b[3] >> 6 & 1}/{b[3] >> 5 & 1}'),
        ('turbo', f'reg06 ${b[6]:02X} (iec_hold {b[6] >> 7 & 1}, turbo_en {b[6] >> 6 & 1}, sel {b[6] & 3}), '
                  f'usb override {b[0x10] & 3}, frames {w(4)}'),
        ('real bus', f'aligned {f >> 7 & 1} run {f >> 6 & 1} ext_bus {f >> 5 & 1} IRQ_n {f >> 4 & 1} '
                     f'NMI_n {f >> 3 & 1} cpu_pause {f >> 2 & 1}; misalign {b[0x21]}, accesses {w(0x22)}'),
        ('dot PLL locked', str(b[0x24] & 1)),
        ('Kawari lock', f'locked {k >> 7}, relocks {k & 0x7F}'),
        ('Kawari reg reads/writes', f'{b[0x26]} / {b[0x27]} (8-bit counters)'),
        ('Kawari last write', f'$D0{wa & 0x3F:02X} <- ${b[0x29]:02X} (AEC {wa >> 7}, BA {wa >> 6 & 1})'),
        ('VRAM misaligned', str(b[0x3D])),
        ('NTSC', f'measured {b[0x2F] & 1}, OSD {b[0x2F] >> 1 & 1}'),
    ]


def trace_entries(ch, n):
    idx = ch.read_mem(DEBUG_BASE + 0x3A, 1)[0]
    ring = ch.read_mem(DEBUG_BASE + 0x400, 1024)
    out = []
    for i in range(n, 0, -1):
        e = (idx - i) % 256
        a_hi, a_lo, d, fl = ring[e * 4:e * 4 + 4]
        kind = 'scan' if fl & 0x40 else 'usb' if fl & 0x20 else 'dma' if fl & 0x10 else 'cpu'
        out.append(f"{kind:4} {'W' if fl & 0x80 else 'R'} ${a_hi:02X}{a_lo:02X} {d:02X}")
    return out


def bus_access(ch, addr, value=0, write=False):
    ch.write_mem(DEBUG_BASE + 0x14, bytes([addr & 0xFF, addr >> 8, value & 0xFF, 1 if write else 0]))
    for _ in range(20):
        st = ch.read_mem(DEBUG_BASE + 0x3C, 1)[0]
        if (st >> 1 & 1) == (st & 1):
            break
        time.sleep(0.01)
    else:
        raise ChacoError('real-bus access not acknowledged')
    return ch.read_mem(DEBUG_BASE + 0x3B, 1)[0]


# C64 keyboard matrix: KEYS[column][row], column = $DC00 bit driven low,
# row = $DC01 bit read back.
KEYS = (
    ('INST/DEL', 'RETURN', 'CRSR RIGHT', 'F7', 'F1', 'F3', 'F5', 'CRSR DOWN'),
    ('3', 'W', 'A', '4', 'Z', 'S', 'E', 'LEFT SHIFT'),
    ('5', 'R', 'D', '6', 'C', 'F', 'T', 'X'),
    ('7', 'Y', 'G', '8', 'B', 'H', 'U', 'V'),
    ('9', 'I', 'J', '0', 'M', 'K', 'O', 'N'),
    ('+', 'P', 'L', '-', '.', ':', '@', ','),
    ('POUND', '*', ';', 'CLR/HOME', 'RIGHT SHIFT', '=', 'UP ARROW', '/'),
    ('1', 'LEFT ARROW', 'CTRL', '2', 'SPACE', 'C=', 'Q', 'RUN/STOP'),
)
JOY_BITS = ('up', 'down', 'left', 'right', 'fire')


def set_pause(ch, on):
    """Kawari core: 0x40000011 bit 0 forces the keyboard scanner on, which
    pauses the C64 CPU. Clearing it resumes the CPU and restores $DC00."""
    ch.write_mem(DEBUG_BASE + 0x11, bytes([1 if on else 0]))


def read_keys(ch):
    """Debug window 0x30-0x37 (byte = matrix row, bit = column) and 0x38/0x39
    (joystick 1/2, bits 0-4). All active low. The core only updates them while
    its scanner runs: OSD menu open or CPU paused."""
    raw = ch.read_mem(DEBUG_BASE + 0x30, 10)
    keys = [KEYS[c][r] for r in range(8) for c in range(8) if not raw[r] >> c & 1]
    joy = [[n for b, n in enumerate(JOY_BITS) if not raw[8 + j] >> b & 1] for j in (0, 1)]
    return raw, keys, joy


# --- CLI ------------------------------------------------------------------------------
def num(s):
    return int(s, 0)


def need_no_sd(ch, args):
    fw, sd = ch.version()
    if sd:
        raise ChacoError('please remove the sd card before flashing (the core needs it back in afterwards)')


def guard_slot(slot, args):
    if not 0 <= slot <= 15:
        raise ChacoError('slot must be 0-15')
    if slot == 0 and not args.allow_slot0:
        raise ChacoError('slot 0 holds the Chameleon menu core; add --allow-slot0 if you really mean it')


def confirm(args, what):
    if not args.yes:
        raise ChacoError(f'{what}: this changes flash. Re-run with --yes to proceed.')


# --- core0 menu core: SD card files through the mailbox ------------------------
# Protocol (core0 firmware usbfs.h): the mailbox is core memory 0x000-0xFFF.
#   000 signature "CORE0 v..", 010 protocol version, 014 data offset, 018 data size
#   040 command sequence (written last), 041 command, 044/048/04C arg0-2
#   050 reply sequence, 051 status, 054/058/05C res0-2, 060 file time stamp (FAT),
#   100 path 1, 200 path 2
FRESULT_NAMES = ['ok', 'disk error', 'internal error', 'not ready', 'no such file', 'no such path',
                 'invalid name', 'access denied (exists, read-only or not empty)', 'already exists',
                 'invalid object', 'write protected', 'invalid drive', 'not mounted', 'no filesystem',
                 'mkfs aborted', 'timeout', 'locked', 'out of memory', 'too many open files',
                 'invalid parameter']
SD_ATTR_DIR = 0x10


class Core0FS:
    """SD card access through the core0 menu core (slot running core0 v0.3 or later)."""
    PING, DIR, READ, WRITE, DELETE, MKDIR, RENAME, STAT, DF, MOUNT = range(1, 11)

    def __init__(self, ch):
        self.ch = ch
        head = ch.read_mem(0, 0x1C)
        if not head.startswith(b'CORE0'):
            raise ChacoError('the running core is not the core0 menu (no CORE0 signature in the mailbox)')
        self.version = head[:16].split(b'\0')[0].decode('latin-1')
        proto = int.from_bytes(head[0x10:0x14], 'little')
        if proto != 1:
            raise ChacoError(f'{self.version}: no SD file protocol (version {proto}); core0 v0.3 or later needed')
        self.data_off = int.from_bytes(head[0x14:0x18], 'little')
        self.data_size = int.from_bytes(head[0x18:0x1C], 'little')
        t = time.localtime()       # time stamp for files the core writes (it has no clock)
        fat = ((max(t.tm_year, 1980) - 1980) << 25 | t.tm_mon << 21 | t.tm_mday << 16
               | t.tm_hour << 11 | t.tm_min << 5 | t.tm_sec // 2)
        ch.write_mem(0x60, fat.to_bytes(4, 'little'))

    @staticmethod
    def norm(path):
        path = path.replace('\\', '/')
        return '/' + path.strip('/') if path.strip('/') else '/'

    def cmd(self, op, p1=None, p2=None, a0=0, a1=0, a2=0, data=None, timeout=60.0, check=True):
        ch = self.ch
        if p1 is not None:
            ch.write_mem(0x100, p1.encode('cp437') + b'\0')
        if p2 is not None:
            ch.write_mem(0x200, p2.encode('cp437') + b'\0')
        if data:
            ch.write_mem(self.data_off, data)
        ch.write_mem(0x41, bytes([op, 0, 0]) + a0.to_bytes(4, 'little') + a1.to_bytes(4, 'little')
                     + a2.to_bytes(4, 'little'))
        seq = (ch.read_mem(0x40, 1)[0] + 1) & 0xFF
        ch.write_mem(0x40, bytes([seq]))
        end = time.time() + timeout
        while True:
            r = ch.read_mem(0x50, 16)
            if r[0] == seq:
                break
            if time.time() > end:
                raise ChacoError('core0 did not answer (menu busy or core changed?)')
            time.sleep(0.01)
        st = r[1]
        res = [int.from_bytes(r[4 + 4 * i:8 + 4 * i], 'little') for i in range(3)]
        if check and st:
            raise ChacoError(f'{p1 or "SD"}: {self.errname(st)}')
        return st, res

    @staticmethod
    def errname(st):
        if st == 0xFD:
            return 'no SD card (or it cannot be mounted)'
        if st == 0xFE:
            return 'command not supported by this core0 version'
        return FRESULT_NAMES[st] if st < len(FRESULT_NAMES) else f'error {st}'

    def stat(self, path):
        """(size, attr, date, time) or None when missing."""
        path = self.norm(path)
        if path == '/':
            return (0, SD_ATTR_DIR, 0, 0)
        st, res = self.cmd(self.STAT, path, check=False)
        if st in (4, 5):
            return None
        if st:
            raise ChacoError(f'{path}: {self.errname(st)}')
        return res[0], res[1], res[2] >> 16, res[2] & 0xFFFF

    def listdir(self, path):
        """List of (name, size, attr, fdate, ftime)."""
        path = self.norm(path)
        out, first = [], 0
        while True:
            st, (n, more, _) = self.cmd(self.DIR, path, a0=first)
            raw = self.ch.read_mem(self.data_off, self.data_size) if n else b''
            pos = 0
            for _ in range(n):
                size = int.from_bytes(raw[pos:pos + 4], 'little')
                fdate = int.from_bytes(raw[pos + 4:pos + 6], 'little')
                ftime = int.from_bytes(raw[pos + 6:pos + 8], 'little')
                attr = raw[pos + 8]
                end = raw.index(b'\0', pos + 9)
                out.append((raw[pos + 9:end].decode('cp437'), size, attr, fdate, ftime))
                pos = end + 1
            first += n
            if not more:
                return out

    def read_file(self, path, progress=None):
        path = self.norm(path)
        data = bytearray()
        while True:
            st, (got, size, _) = self.cmd(self.READ, path, a0=len(data), a1=self.data_size)
            if got:
                data += self.ch.read_mem(self.data_off, got)
            if progress:
                progress(len(data))
            if not got or len(data) >= size:
                return bytes(data)

    def write_file(self, path, data, progress=None):
        path = self.norm(path)
        off = 0
        while True:
            chunk = data[off:off + self.data_size]
            last = off + len(chunk) >= len(data)
            st, (put, _, _) = self.cmd(self.WRITE, path, a0=off, a1=len(chunk),
                                       a2=(1 if off == 0 else 0) | (2 if last else 0), data=chunk)
            off += put
            if progress:
                progress(off)
            if last:
                return

    def remove(self, path, recursive=False):
        path = self.norm(path)
        if recursive:
            s = self.stat(path)
            if s and s[1] & SD_ATTR_DIR:
                for name, _, attr, _, _ in self.listdir(path):
                    self.remove(path.rstrip('/') + '/' + name, True)
        self.cmd(self.DELETE, path)

    def mkdir(self, path, exist_ok=False):
        path = self.norm(path)
        st, _ = self.cmd(self.MKDIR, path, check=False)
        if st == 8 and exist_ok:
            return
        if st:
            raise ChacoError(f'{path}: {self.errname(st)}')


def sd_fmt_date(fdate, ftime):
    if not fdate:
        return '                '
    return (f'{(fdate >> 9) + 1980:04d}-{(fdate >> 5) & 15:02d}-{fdate & 31:02d} '
            f'{ftime >> 11:02d}:{(ftime >> 5) & 63:02d}')


def sd_command(ch, args, prog):
    fs = Core0FS(ch)
    a = args.sdcmd
    if a == 'ls':
        path = fs.norm(args.path)
        s = fs.stat(path)
        if s is None:
            raise ChacoError(f'{path}: no such file or directory')
        if not s[1] & SD_ATTR_DIR:
            print(f'{s[0]:>10}  {sd_fmt_date(s[2], s[3])}  {path}')
            return
        entries = fs.listdir(path)
        entries.sort(key=lambda e: (not e[2] & SD_ATTR_DIR, e[0].lower()))
        for name, size, attr, fdate, ftime in entries:
            sz = '<DIR>' if attr & SD_ATTR_DIR else str(size)
            print(f'{sz:>10}  {sd_fmt_date(fdate, ftime)}  {name}{"/" if attr & SD_ATTR_DIR else ""}')
        print(f'{len(entries)} entries in {path}')
    elif a == 'df':
        st, (free, total, _) = fs.cmd(fs.DF, timeout=180)
        print(f'{free} KB free of {total} KB ({free / 1024:.1f} of {total / 1024:.1f} MB)')
    elif a == 'mkdir':
        fs.mkdir(args.path)
    elif a == 'rm':
        fs.remove(args.path, args.recursive)
    elif a == 'mv':
        fs.cmd(fs.RENAME, fs.norm(args.old), fs.norm(args.new))
    elif a == 'get':
        def get_one(remote, local, size):
            data = fs.read_file(remote, prog(f'Reading {os.path.basename(remote)}', size))
            with open(local, 'wb') as f:
                f.write(data)
            log(f'{remote} -> {local} ({len(data)} bytes)')

        def get_tree(remote, local):
            os.makedirs(local, exist_ok=True)
            for name, size, attr, _, _ in fs.listdir(remote):
                r, l = remote.rstrip('/') + '/' + name, os.path.join(local, name)
                get_tree(r, l) if attr & SD_ATTR_DIR else get_one(r, l, size)

        remote = fs.norm(args.remote)
        s = fs.stat(remote)
        if s is None:
            raise ChacoError(f'{remote}: no such file or directory')
        local = args.local or (os.path.basename(remote.rstrip('/')) or 'sdroot')
        if s[1] & SD_ATTR_DIR:
            if not args.recursive:
                raise ChacoError(f'{remote} is a directory: use -r')
            get_tree(remote, local)
        else:
            if os.path.isdir(local):
                local = os.path.join(local, os.path.basename(remote))
            get_one(remote, local, s[0])
    elif a == 'put':
        def put_one(local, remote):
            data = open(local, 'rb').read()
            fs.write_file(remote, data, prog(f'Writing {os.path.basename(local)}', len(data)))
            if args.verify:
                if fs.read_file(remote) != data:
                    raise ChacoError(f'VERIFY FAILED: {remote}')
            log(f'{local} -> {remote} ({len(data)} bytes{", verified" if args.verify else ""})')

        def put_tree(local, remote):
            fs.mkdir(remote, exist_ok=True)
            for name in sorted(os.listdir(local)):
                l, r = os.path.join(local, name), remote.rstrip('/') + '/' + name
                put_tree(l, r) if os.path.isdir(l) else put_one(l, r)

        local = args.local
        base = os.path.basename(os.path.normpath(local))
        remote = fs.norm(args.remote or '/')
        s = fs.stat(remote)
        if s and s[1] & SD_ATTR_DIR:
            remote = remote.rstrip('/') + '/' + base
        if os.path.isdir(local):
            if not args.recursive:
                raise ChacoError(f'{local} is a directory: use -r')
            put_tree(local, remote)
        else:
            put_one(local, remote)


# --- USB disk (usb_disk.vhd): a disk image in SDRAM serves the core's internal drive ---
DISK_IMAGE_ADDR = 0x800000       # SDRAM byte address of the image (1 MB window)
DISK_WINDOW = 0x100000
DISK_REG_BASES = (0xB0, 0x8B0)   # debug window offset: C64/Kawari cores, C128 core
DISK_SIZES = {174848: 'D64 35 tracks', 175531: 'D64 35 tracks + error info',
              196608: 'D64 40 tracks', 197376: 'D64 40 tracks + error info',
              349696: 'D71', 351062: 'D71 + error info'}


def disk_regs(ch):
    """(register base, 16 register bytes) of the core's USB disk, or ChacoError."""
    for base in DISK_REG_BASES:
        r = ch.read_mem(DEBUG_BASE + base, 16)
        if r[0x0E] == 0x55 and r[0] & 0x80 and 1 <= r[0x0F] < 0x10:
            return base, r
    raise ChacoError('the running core has no USB disk drive (needs a usb_disk build)')


def disk_type(data):
    """(description, flags) for an image; flags b0 = G64, b1 = double sided."""
    if data[:8] == b'GCR-1541':
        return 'G64', 1
    kind = DISK_SIZES.get(len(data))
    if kind is None:
        raise ChacoError(f'{len(data)} bytes is not a .d64, .d71 or .g64 image size')
    return kind, 2 if kind.startswith('D71') else 0


def disk_status_text(r):
    st = r[0]
    size = r[2] | r[3] << 8 | r[4] << 16
    if not st & 0x40:
        return 'drive: OSD image (not USB)'
    if not st & 1:
        return 'drive: USB, empty (ejected)'
    kind = 'G64' if st & 8 else DISK_SIZES.get(size, f'{size} bytes')
    flags = [f for f, b in (('modified', 2), ('read-only', 0x20), ('busy', 4)) if st & b]
    return (f'drive: USB, {kind}, {size} bytes' + (', ' + ', '.join(flags) if flags else '') +
            f'; last block {r[5] | r[6] << 8}, blocks served {r[7]}')


def disk_wait(ch, base, want_mounted, timeout=3.0):
    t0 = time.time()
    while time.time() - t0 < timeout:
        r = ch.read_mem(DEBUG_BASE + base, 16)
        if not r[0] & 4 and bool(r[0] & 1) == want_mounted:
            return r
        time.sleep(0.05)
    raise ChacoError('the drive did not take the command (is it busy? drive switched off in the OSD?)')


def disk_state(ch):
    """(register base, registers) of the core's USB disk, or None when the core has none."""
    try:
        return disk_regs(ch)
    except ChacoError:
        return None


def disk_modified(r):
    """A USB image is mounted and the drive has written to it since the last save."""
    return r[0] & 0x41 == 0x41 and bool(r[0] & 2)


def disk_mount(ch, data, read_only=False, discard=False, verify=False, progress=None):
    """Upload an image to SDRAM and give it to the drive. Returns (kind, seconds, registers)."""
    base, r = disk_regs(ch)
    reg = lambda off, d: ch.write_mem(DEBUG_BASE + base + off, bytes(d))
    kind, flags = disk_type(data)
    if len(data) > DISK_WINDOW:
        raise ChacoError(f'{len(data)} bytes is larger than the {DISK_WINDOW // 1024} KB image window')
    if flags & 2 and base != 0x8B0:
        raise ChacoError('a .d71 needs the 1571 of the C128 core')
    if disk_modified(r) and not discard:
        raise ChacoError('the mounted USB disk was modified: save it first, or discard the changes')
    if r[0] & 0x41 == 0x41:
        reg(0, [2])                                  # eject before the image changes under the drive
        disk_wait(ch, base, False)
    t0 = time.time()
    ch.write_mem(DISK_IMAGE_ADDR, data, progress)
    dt = time.time() - t0
    if verify and ch.read_mem(DISK_IMAGE_ADDR, len(data)) != data:
        raise ChacoError('VERIFY FAILED: the image in SDRAM differs; not mounted')
    if read_only:
        flags |= 4
    n = len(data)
    reg(1, [flags, n & 0xFF, n >> 8 & 0xFF, n >> 16 & 0xFF])
    reg(0, [1])
    return kind, dt, disk_wait(ch, base, True)


def disk_eject(ch, discard=False):
    base, r = disk_regs(ch)
    if disk_modified(r) and not discard:
        raise ChacoError('the USB disk was modified: save it first, or discard the changes')
    ch.write_mem(DEBUG_BASE + base, bytes([2]))
    return disk_wait(ch, base, False)


def disk_read(ch, progress=None, note=None):
    """The mounted image as the drive has it now. Returns (data, complete); complete is False
    when the drive kept writing during three reads (it then stays marked modified)."""
    base, r = disk_regs(ch)
    if r[0] & 0x41 != 0x41:
        raise ChacoError('no USB disk is mounted')
    n = r[2] | r[3] << 8 | r[4] << 16
    # Clear "modified" before reading: a drive write during the read sets it again,
    # and then the image is read once more so the file has every write.
    for attempt in range(3):
        ch.write_mem(DEBUG_BASE + base, bytes([3]))
        data = ch.read_mem(DISK_IMAGE_ADDR, n, progress)
        time.sleep(0.2)                              # a block write in flight sets the flag at its end
        if not ch.read_mem(DEBUG_BASE + base, 16)[0] & 2:
            return data, True
        if note:
            note('the drive wrote during the read; reading again...')
    return data, False


def disk_command(ch, args, prog):
    a = args.diskcmd
    if a == 'status':
        print(disk_status_text(disk_regs(ch)[1]))
    elif a == 'mount':
        data = open(args.file, 'rb').read()
        kind, dt, r = disk_mount(ch, data, args.ro, args.discard, args.verify,
                                 prog(f'Uploading {os.path.basename(args.file)}', len(data)))
        log(f"mounted '{os.path.basename(args.file)}' ({kind}) in {dt:.1f} s "
            f"({len(data) / 1024 / max(dt, 0.001):.1f} KB/s)")
        print(disk_status_text(r))
    elif a == 'eject':
        print(disk_status_text(disk_eject(ch, args.discard)))
    elif a == 'save':
        base, r = disk_regs(ch)
        n = r[2] | r[3] << 8 | r[4] << 16
        data, complete = disk_read(ch, prog('Reading', n) if r[0] & 0x41 == 0x41 else None, log)
        if not complete:
            log('warning: the drive kept writing; the file may miss its last writes (still marked modified)')
        with open(args.file, 'wb') as f:
            f.write(data)
        log(f"saved '{args.file}' ({len(data)} bytes)")


def main(argv=None):
    p = argparse.ArgumentParser(description='Turbo Chameleon 64 USB tool (chacocmd replacement).')
    p.add_argument('--debug', action='store_true', help='print every USB packet')
    p.add_argument('--noprogress', action='store_true', help='no progress output')
    sub = p.add_subparsers(dest='cmd', required=True, metavar='command')

    def sp(name, helptext):
        return sub.add_parser(name, help=helptext, description=helptext)

    sp('version', 'firmware version and SD card state')
    sp('status', 'core status (raw bytes and chacocmd labels)')
    sp('flashid', 'flash manufacturer/device ID (resets the FPGA)')
    sp('info', 'list the 16 flash slots (resets the FPGA)')
    s = sp('start', 'start the core in a slot'); s.add_argument('slot', type=num)
    s = sp('jtagslot', 'set the FPGA JTAG slot'); s.add_argument('slot', type=num)
    sp('reset', 'reset/clear the FPGA (stops the core, frees the SPI bus)')
    sp('bootloader', 'start the microcontroller bootloader (broken on early firmware)')
    sp('ident', 'undocumented command 23h: FPGA state byte (02 = held in reset, FF = core running)')
    s = sp('listen', 'collect bytes a core sends on its own (undocumented command 9Eh)')
    s.add_argument('--seconds', type=float, default=0, help='stop after this many seconds (default: until Ctrl-C)')
    s.add_argument('--hex', action='store_true', help='print hex instead of text')
    s.add_argument('--out', help='also append the raw bytes to this file')

    s = sp('dumpmem', 'hex dump of core memory'); s.add_argument('addr', type=num); s.add_argument('len', type=num)
    s = sp('readmem', 'read core memory to a file'); s.add_argument('addr', type=num); s.add_argument('len', type=num); s.add_argument('file')
    s = sp('writemem', 'write a file to core memory'); s.add_argument('addr', type=num); s.add_argument('file')

    s = sp('dumpflash', 'hex dump of flash (resets the FPGA)'); s.add_argument('addr', type=num); s.add_argument('len', type=num)
    s = sp('readslot', 'read a 1 MB slot image to a file'); s.add_argument('slot', type=num); s.add_argument('file')
    s = sp('readimage', 'read the full 16 MB flash to a file'); s.add_argument('file')

    for name, helptext in (('eraseslot', 'erase a whole 1 MB slot (incl. its config block)'),
                           ('flashslot', 'flash a slot image file (from readslot)'),
                           ('flashrbf', 'flash a core .rbf (+ optional ROM file) into a slot'),
                           ('flashimage', 'flash a full 16 MB image (all slots)')):
        s = sp(name, helptext)
        if name != 'flashimage':
            s.add_argument('slot', type=num)
        if name in ('flashslot', 'flashimage'):
            s.add_argument('file')
        if name == 'flashrbf':
            s.add_argument('rbf')
            s.add_argument('rom', nargs='?')
            s.add_argument('--name', help='core name (default: rbf file name, _ -> space)')
        s.add_argument('--yes', action='store_true', help='required: confirm the flash change')
        s.add_argument('--allow-slot0', action='store_true', help='allow writing slot 0 (menu core)')
        s.add_argument('--no-menu-first', action='store_true',
                       help='skip starting slot 0 before flashing (default starts it, then resets the FPGA)')
        if name != 'eraseslot':
            s.add_argument('--no-verify', action='store_true', help='skip read-back verification')
            s.add_argument('--start', action='store_true', help='start the slot afterwards')

    sp('debug', 'Kawari core: decode the 0x40000000 debug window')
    s = sp('kwt', 'Kawari bench: read $C000-$C7FF and decode the results')
    s.add_argument('--out', help='also save the 2048-byte dump here')
    s.add_argument('--manifest', help='bench build/manifest.json for case names')
    s.add_argument('--no-skips', action='store_true')
    s.add_argument('--all', action='store_true')
    s = sp('vram', 'Kawari core: read video RAM (0x600000 + vaddr)')
    s.add_argument('vaddr', type=num); s.add_argument('len', type=num); s.add_argument('file', nargs='?')
    s = sp('trace', 'Kawari core: last real-bus accesses from the trace ring')
    s.add_argument('n', type=num, nargs='?', default=16)
    s.add_argument('--filter', type=num, help='set the address-high-byte filter first (0 = all; writes 0x40000012)')
    sp('pause', 'Kawari core: pause the C64 CPU (video keeps running; writes 0x40000011)')
    sp('resume', 'Kawari core: resume the C64 CPU after pause')
    s = sp('keys', 'Kawari core: keys held on the real C64 keyboard and joysticks')
    s.add_argument('--scan', action='store_true',
                   help='pause the CPU briefly so the core scans now, then resume (also ends an earlier pause)')
    s = sp('busread', 'Kawari core: read a real C64 bus address (SID/CIA side)'); s.add_argument('addr', type=num)
    s = sp('buswrite', 'Kawari core: write a real C64 bus address'); s.add_argument('addr', type=num); s.add_argument('value', type=num)

    s = sp('sd', 'core0 menu core: files on the SD card (ls, get, put, rm, mkdir, mv, df)')
    sds = s.add_subparsers(dest='sdcmd', required=True, metavar='action')
    t = sds.add_parser('ls', help='list a directory (default /)'); t.add_argument('path', nargs='?', default='/')
    t = sds.add_parser('get', help='copy a file (or with -r a directory) from the SD card')
    t.add_argument('remote'); t.add_argument('local', nargs='?'); t.add_argument('-r', '--recursive', action='store_true')
    t = sds.add_parser('put', help='copy a file (or with -r a directory) to the SD card; remote default /')
    t.add_argument('local'); t.add_argument('remote', nargs='?'); t.add_argument('-r', '--recursive', action='store_true')
    t.add_argument('--verify', action='store_true', help='read each file back and compare')
    t = sds.add_parser('rm', help='delete a file or empty directory (-r: a whole directory tree)')
    t.add_argument('path'); t.add_argument('-r', '--recursive', action='store_true')
    t = sds.add_parser('mkdir', help='create a directory'); t.add_argument('path')
    t = sds.add_parser('mv', help='rename or move a file or directory'); t.add_argument('old'); t.add_argument('new')
    sds.add_parser('df', help='free and total space (can take a while on a big card)')

    s = sp('disk', 'USB disk: mount a .d64/.g64 (.d71 on the C128 core) from the PC in the internal drive')
    dks = s.add_subparsers(dest='diskcmd', required=True, metavar='action')
    t = dks.add_parser('mount', help='upload an image to SDRAM and mount it')
    t.add_argument('file'); t.add_argument('--ro', action='store_true', help='write-protected')
    t.add_argument('--verify', action='store_true', help='read the upload back before mounting')
    t.add_argument('--discard', action='store_true', help='replace a modified USB disk without saving it')
    t = dks.add_parser('eject', help='eject the USB disk (the drive stays empty)')
    t.add_argument('--discard', action='store_true', help='eject a modified disk without saving it')
    dks.add_parser('status', help='what the drive holds')
    t = dks.add_parser('save', help='save the mounted image (with the drive\'s writes) to a file')
    t.add_argument('file')

    args = p.parse_args(argv)
    prog = lambda label, total: Progress(label, total, not args.noprogress)

    ch = Chameleon(debug=args.debug)
    try:
        c = args.cmd
        if c == 'version':
            fw, sd = ch.version()
            print(f'Firmware Version: {fw:02x}\nsd card detected: {"yes" if sd else "no"}')
        elif c == 'status':
            st = ch.status()
            yn = lambda v: 'yes' if v else 'no'
            print(f"raw: SPI register {st['spi_register']:02x}, FPGA status {st['fpga_status']:02x}, "
                  f"bricked status {st['bricked_status']:02x}")
            print(f"core is valid:        {yn(st['core_valid'])}\ncore is USB capable:  {yn(st['usb_capable'])}\n"
                  f"SPI currently active: {yn(st['spi_active'])}\ncfgdone: {st['cfgdone']:02x}\nnstatus: {st['nstatus']:02x}")
        elif c == 'flashid':
            m, i = ch.flash_id()
            print(f'manufacturer {m:02x}, device {i:02x}')
        elif c == 'info':
            print('Slot Core                                     Core Data     Core Info     ROM Data')
            print('Nr   Name                                     Offs   Len    Offs   Len    Offs   Len')
            for slot in range(16):
                info = read_coreinfo(ch, slot)
                if not info:
                    print(f'{slot:2d}:  empty.')
                else:
                    print(f"{slot:2d}:  {info['name']:<41} {info['core_off']:06x} {info['core_len']:06x} "
                          f"{info['info_off']:06x} {info['info_len']:06x} {info['rom_off']:06x} {info['rom_len']:06x}")
        elif c == 'start':
            size = ch.start_core(args.slot)
            print(f'Started Core in Slot {args.slot} (Size: {size})')
        elif c == 'jtagslot':
            ch.set_jtag_slot(args.slot)
        elif c == 'reset':
            ch.fpga_reset(force=True)
        elif c == 'bootloader':
            ch.start_bootloader()
        elif c == 'ident':
            print(f'23h data byte: {ch.ident():02x}')
        elif c == 'listen':
            out = open(args.out, 'ab') if args.out else None
            t0, total = time.time(), 0
            try:
                while not args.seconds or time.time() - t0 < args.seconds:
                    data = ch.fpga_rx()
                    if not data:
                        continue
                    total += len(data)
                    if out:
                        out.write(data); out.flush()
                    if args.hex:
                        print(data.hex(' '), flush=True)
                    else:
                        sys.stdout.write(data.decode('latin-1')); sys.stdout.flush()
            except KeyboardInterrupt:
                pass
            log(f'{total} bytes in {time.time() - t0:.1f} s')
        elif c == 'dumpmem':
            print(hexdump(ch.read_mem(args.addr, args.len, prog('Reading', args.len)), args.addr))
        elif c == 'readmem':
            data = ch.read_mem(args.addr, args.len, prog('Reading', args.len))
            with open(args.file, 'wb') as f:
                f.write(data)
            log(f"got '{args.file}' ({len(data)} bytes from {args.addr:08x})")
        elif c == 'writemem':
            data = open(args.file, 'rb').read()
            ch.write_mem(args.addr, data, prog('Writing', len(data)))
            log(f"sent '{args.file}' ({len(data)} bytes to {args.addr:08x})")
        elif c == 'dumpflash':
            print(hexdump(ch.read_flash(args.addr, args.len, prog('Reading Flash', args.len)), args.addr))
        elif c in ('readslot', 'readimage'):
            addr, ln = (args.slot * SLOT_SIZE, SLOT_SIZE) if c == 'readslot' else (0, FLASH_SIZE)
            data = ch.read_flash(addr, ln, prog('Reading Flash', ln))
            with open(args.file, 'wb') as f:
                f.write(data)
            log(f"got '{args.file}' ({ln} bytes from {addr:08x})")
        elif c in ('eraseslot', 'flashslot', 'flashrbf', 'flashimage'):
            if c != 'flashimage':
                guard_slot(args.slot, args)
            elif not args.allow_slot0:
                raise ChacoError('flashimage rewrites slot 0 (menu core) too; add --allow-slot0 if you really mean it')
            confirm(args, c)
            need_no_sd(ch, args)
            if not args.no_menu_first:
                # Flashing while a chameleon_usb core (Kawari/C64 port) ran once timed out
                # mid-write, erased the slot and hung USB; start the menu core, then reset.
                log('starting slot 0 (menu core) before flashing...')
                ch.start_core(0)
                time.sleep(1.0)
                ch.fpga_reset(force=True)
            if c == 'eraseslot':
                ch.erase_flash(args.slot * SLOT_SIZE, SLOT_SIZE, prog('Erasing', 16))
                print(f'slot {args.slot} erased')
                return 0
            if c == 'flashrbf':
                rbf = open(args.rbf, 'rb').read()
                rom = open(args.rom, 'rb').read() if args.rom else b''
                name = args.name or core_name_from_path(args.rbf)
                img, used = build_slot_image(rbf, rom, name)
                if used > CONFIG_OFFSET:
                    raise ChacoError(f'core+ROM end at {used:#x}, past the config block at {CONFIG_OFFSET:#x}; refusing')
                log(f"core name '{name}': rbf {len(rbf)} bytes, rom {len(rom)} bytes, used {used:#x}")
                addr = args.slot * SLOT_SIZE
            else:
                raw = open(args.file, 'rb').read()
                limit = SLOT_SIZE if c == 'flashslot' else FLASH_SIZE
                if len(raw) > limit:
                    raise ChacoError(f'file is {len(raw)} bytes, larger than {limit}')
                img, used = raw + b'\xff' * (limit - len(raw)), len(raw)
                addr = args.slot * SLOT_SIZE if c == 'flashslot' else 0
            ln = (used + 0xFFFF) & ~0xFFFF
            log(f'erasing + writing {ln:#x} bytes at {addr:08x} (sectors {addr >> 16:#04x}-{(addr + ln >> 16) - 1:#04x})')
            ch.write_flash(img[:ln], addr, prog('Flashing', ln))
            if not args.no_verify:
                back = ch.read_flash(addr, ln, prog('Verifying', ln))
                if back != img[:ln]:
                    bad = next(i for i in range(ln) if back[i] != img[i])
                    raise ChacoError(f'VERIFY FAILED at {addr + bad:08x}: wrote {img[bad]:02x}, read {back[bad]:02x}')
                log('verify ok')
            print('Flashing complete')
            if args.start:
                if c == 'flashimage':
                    raise ChacoError('--start needs a slot')
                print(f'Started Core in Slot {args.slot} (Size: {ch.start_core(args.slot)})')
        elif c == 'debug':
            for k, v in decode_debug(ch.read_mem(DEBUG_BASE, 0x40)):
                print(f'{k:<24} {v}')
        elif c == 'kwt':
            sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
            import json
            import kwt_decode
            raw = ch.read_mem(0xC000, 0x800, prog('Reading', 0x800))
            if args.out:
                with open(args.out, 'wb') as f:
                    f.write(raw)
                log(f'saved {args.out}')
            manifest = json.load(open(args.manifest)) if args.manifest else None
            try:
                res = kwt_decode.decode(raw, manifest)
            except ValueError as e:
                raise ChacoError(str(e))
            print(kwt_decode.report(res, args.all, args.no_skips))
            return 0 if res['complete'] and res['failed'] == 0 else 1
        elif c == 'vram':
            data = ch.read_mem(VRAM_BASE + args.vaddr, args.len, prog('Reading', args.len))
            if args.file:
                with open(args.file, 'wb') as f:
                    f.write(data)
            else:
                print(hexdump(data, args.vaddr))
        elif c == 'trace':
            if args.filter is not None:
                ch.write_mem(DEBUG_BASE + 0x12, bytes([args.filter & 0xFF]))
            print('\n'.join(trace_entries(ch, min(args.n, 256))))
        elif c in ('pause', 'resume'):
            set_pause(ch, c == 'pause')
            print('C64 CPU paused' if c == 'pause' else 'C64 CPU resumed')
        elif c == 'keys':
            if args.scan:
                set_pause(ch, True)
                time.sleep(0.15)          # a few scan rounds; a key counts after two
            try:
                raw, keys, joy = read_keys(ch)
            finally:
                if args.scan:
                    set_pause(ch, False)
            print('matrix rows 0-7: ' + ' '.join(f'{b:02X}' for b in raw[:8]) + '  (active low)')
            print('keys:       ' + (', '.join(keys) or 'none'))
            print('joystick 1: ' + (', '.join(joy[0]) or 'none'))
            print('joystick 2: ' + (', '.join(joy[1]) or 'none'))
            if not args.scan:
                print('(values are from the last scan: OSD menu open or CPU paused; use --scan for a fresh one)')
        elif c == 'busread':
            print(f'${bus_access(ch, args.addr):02X}')
        elif c == 'buswrite':
            bus_access(ch, args.addr, args.value, write=True)
        elif c == 'sd':
            sd_command(ch, args, prog)
        elif c == 'disk':
            disk_command(ch, args, prog)
        return 0
    finally:
        ch.close()


if __name__ == '__main__':
    try:
        sys.exit(main())
    except ChacoError as e:
        print(f'error: {e}', file=sys.stderr)
        sys.exit(2)
    except KeyboardInterrupt:
        sys.exit(130)
