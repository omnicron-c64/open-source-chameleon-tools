"""SID tunes (.sid, PSID and RSID) played on a C64 core over USB.

The tune's data goes straight into C64 RAM at its load address. For a PSID tune
a small player stub goes next to it: it silences the SID, sets up a raster or
CIA timer interrupt (as the tune's speed bit asks), calls init with the song
number and then play once per interrupt, banking out the ROMs when init or play
sits under them. The stub is started by typing SYS into the keyboard buffer at
the READY prompt; it never returns, it waits for a stop flag that ChamGUI
writes over USB, then silences the SID, restores the KERNAL and goes back to
READY.

RSID tunes expect a plain C64 straight after reset: the same stub calls init
with interrupts on and then only idles in RAM (init often banks out the ROMs and
runs from its own vector at $FFFE, so it must not return into BASIC). A tune
with the C64 BASIC flag is loaded as a BASIC program, its song number goes into
$030C and RUN is typed. Tunes whose init never returns, and BASIC tunes, are
stopped by restarting the core.
"""
import hashlib
import time

from . import c64

HEADER_V1 = 0x76


class SidFile:
    def __init__(self, data, name=''):
        if len(data) < HEADER_V1 or data[:4] not in (b'PSID', b'RSID'):
            raise ValueError(f'{name or "file"}: not a .sid file (no PSID/RSID header)')
        be = lambda o, n=2: int.from_bytes(data[o:o + n], 'big')   # noqa: E731
        self.name = name
        self.kind = data[:4].decode()
        self.version = be(4)
        off = be(6)
        if off not in (0x76, 0x7C) or off > len(data):
            raise ValueError(f'{name}: bad data offset {off:#x}')
        self.load, self.init, self.play = be(8), be(10), be(12)
        self.songs = max(1, be(14))
        self.start_song = be(16) or 1
        self.speed = be(18, 4)
        text = lambda o: data[o:o + 32].split(b'\0')[0].decode('latin-1').strip()  # noqa: E731
        self.title, self.author, self.released = text(0x16), text(0x36), text(0x56)
        self.flags = be(0x76) if off >= 0x7C and self.version >= 2 else 0
        self.start_page = data[0x78] if off >= 0x7C and self.version >= 2 else 0
        self.page_length = data[0x79] if off >= 0x7C and self.version >= 2 else 0
        self.second_sid = data[0x7A] if off >= 0x7C and self.version >= 3 else 0
        self.third_sid = data[0x7B] if off >= 0x7C and self.version >= 4 else 0
        self.md5 = hashlib.md5(data).hexdigest()
        body = data[off:]
        if self.load == 0:
            if len(body) < 3:
                raise ValueError(f'{name}: no data')
            self.load, body = body[0] | body[1] << 8, body[2:]
        self.body = bytes(body)
        self.end = self.load + len(self.body)            # exclusive
        if self.end > 0x10000:
            raise ValueError(f'{name}: data from ${self.load:04X} runs past $FFFF')
        if self.load < 0x07E8:
            raise ValueError(f'{name}: loads at ${self.load:04X}, below $07E8 (not allowed for .sid files)')
        if self.init == 0:
            self.init = self.load
        if not 1 <= self.start_song <= self.songs:
            self.start_song = 1

    @property
    def rsid(self):
        return self.kind == 'RSID'

    @property
    def basic(self):
        """RSID with the C64 BASIC flag: a BASIC program, started with RUN."""
        return self.rsid and bool(self.flags & 2)

    def clock(self):
        return {0: 'unknown', 1: 'PAL', 2: 'NTSC', 3: 'PAL/NTSC'}[self.flags >> 2 & 3]

    def model(self):
        return {0: 'unknown', 1: '6581', 2: '8580', 3: '6581/8580'}[self.flags >> 4 & 3]

    def uses_cia(self, song):
        """PSID speed bit: True = CIA timer (60 Hz unless init changes it), False = raster."""
        if self.rsid:
            return True
        return bool(self.speed >> min(song - 1, 31) & 1)

    def sid_addresses(self):
        """$D400 plus the second and third SID the header names (valid: $D420-$DFE0, even)."""
        out = [0xD400]
        for b in (self.second_sid, self.third_sid):
            if (0x42 <= b <= 0x7F or 0xE0 <= b <= 0xFE) and not b & 1:
                out.append(0xD000 | b << 4)
        return out

    def timing(self, song, pal):
        """How the stub calls play: ('cia', timer value) or ('raster', None). A raster tune
        made for the other video standard is played from a CIA timer at its own frame rate,
        as SIDPlay64 does, so it keeps its speed."""
        if self.uses_cia(song):
            return 'cia', 0x4025 if pal else 0x4295               # the KERNAL's 60 Hz
        clock = self.flags >> 2 & 3
        if clock == 1 and not pal:
            return 'cia', 20403                                  # PAL 50.12 Hz in NTSC cycles
        if clock == 2 and pal:
            return 'cia', 16469                                  # NTSC 59.83 Hz in PAL cycles
        return 'raster', None

    def describe(self):
        return (f'{self.kind} v{self.version}, ${self.load:04X}-${self.end - 1:04X}, init ${self.init:04X}, '
                f'play ' + (f'${self.play:04X}' if self.play else 'from init') + f', {self.songs} song(s), '
                f'{self.clock()}, SID {self.model()}'
                + ''.join(f', extra SID at ${a:04X}' for a in self.sid_addresses()[1:]))


# ================================================================== the stub ===
class _Asm:
    """A tiny two-pass 6502 assembler for the stub: emit bytes, labels and fixups."""

    def __init__(self, org):
        self.org, self.out, self.labels, self.fix = org, bytearray(), {}, []

    @property
    def pc(self):
        return self.org + len(self.out)

    def label(self, name):
        self.labels[name] = self.pc

    def b(self, *bs):
        self.out += bytes(bs)

    def op_abs(self, op, target):
        """target: an int or a label name (fixed up later)."""
        self.out.append(op)
        if isinstance(target, str):
            self.fix.append((len(self.out), target, 'abs'))
            self.out += b'\0\0'
        else:
            self.out += bytes([target & 0xFF, target >> 8 & 0xFF])

    def branch(self, op, target):
        self.out.append(op)
        self.fix.append((len(self.out), target, 'rel'))
        self.out.append(0)

    def imm_lo(self, op, label):
        self.out.append(op)
        self.fix.append((len(self.out), label, 'lo'))
        self.out.append(0)

    def imm_hi(self, op, label):
        self.out.append(op)
        self.fix.append((len(self.out), label, 'hi'))
        self.out.append(0)

    def done(self):
        for pos, name, kind in self.fix:
            a = self.labels[name]
            if kind == 'abs':
                self.out[pos:pos + 2] = bytes([a & 0xFF, a >> 8])
            elif kind == 'lo':
                self.out[pos] = a & 0xFF
            elif kind == 'hi':
                self.out[pos] = a >> 8
            else:
                d = a - (self.org + pos + 1)
                if not -128 <= d <= 127:
                    raise ValueError('branch out of range')
                self.out[pos] = d & 0xFF
        return bytes(self.out)


LDA_I, LDX_I, LDY_I = 0xA9, 0xA2, 0xA0
STA, LDA, INC, JSR, JMP, JMPI = 0x8D, 0xAD, 0xEE, 0x20, 0x4C, 0x6C
SEI, CLI, PHA, PLA, DEX = 0x78, 0x58, 0x48, 0x68, 0xCA
STA_X, BEQ, BPL = 0x9D, 0xF0, 0x10

STUB_FLAG = 0       # offsets of the stub's data bytes from its start
STUB_COUNT = 1      # play calls (low byte), for "is it playing?"
STUB_STATE = 2      # 1 = playing, 2 = stopped and back at READY


def bank_for(addr):
    """$01 value that maps RAM at addr (the PSID rule)."""
    if addr < 0xA000:
        return 0x37
    if addr < 0xD000:
        return 0x36
    if addr >= 0xE000:
        return 0x35
    return 0x34


def build_stub(org, sid, song, pal=True):
    """The player stub at org; the entry point is org + 3. Returns bytes.

    PSID: the stub owns the interrupt and calls play. RSID (and a PSID with play address 0):
    init is called in the C64's state after reset with interrupts on, as SYS would, and the
    stub then only idles in RAM: such inits often bank out the ROMs ($01=$35) and run from
    their own IRQ vector at $FFFE, so they must not return into BASIC. Some never return.
    The state byte is 3 while init runs, 1 when it has returned, 2 when stopped."""
    a = _Asm(org)
    a.b(0, 0, 0)                                    # flag, counter, state
    a.label('start')
    a.b(SEI)
    own_irq = sid.play != 0 and not sid.rsid
    if own_irq:
        a.b(LDA_I, 0x7F); a.op_abs(STA, 0xDC0D); a.op_abs(STA, 0xDD0D)   # noqa: E702 CIA IRQs off
        a.op_abs(LDA, 0xDC0D); a.op_abs(LDA, 0xDD0D)                        # noqa: E702 and acked
        a.b(LDA_I, 0); a.op_abs(STA, 0xD01A)                                # noqa: E702 raster IRQ off
        a.b(LDA_I, 0xFF); a.op_abs(STA, 0xD019)                             # noqa: E702
    _silence(a, 'sil1', sid)
    mode, t = sid.timing(song, pal)
    if own_irq:
        if mode == 'cia':                       # the timer value first: a multispeed init may change it
            a.b(LDA_I, t & 0xFF); a.op_abs(STA, 0xDC04)                     # noqa: E702
            a.b(LDA_I, t >> 8); a.op_abs(STA, 0xDC05)                       # noqa: E702
        a.imm_lo(LDA_I, 'irq'); a.op_abs(STA, 0x0314)                       # noqa: E702
        a.imm_hi(LDA_I, 'irq'); a.op_abs(STA, 0x0315)                       # noqa: E702
        if sid.end <= 0xFFFA:
            # interrupts while init or play run with the KERNAL banked out ($01=$35) come through
            # the RAM vectors: point them at the stub (as libsidplayfp's driver does)
            a.imm_lo(LDA_I, 'irqram'); a.op_abs(STA, 0xFFFE)                # noqa: E702
            a.imm_hi(LDA_I, 'irqram'); a.op_abs(STA, 0xFFFF)                # noqa: E702
            a.imm_lo(LDA_I, 'nmi'); a.op_abs(STA, 0xFFFA)                   # noqa: E702
            a.imm_hi(LDA_I, 'nmi'); a.op_abs(STA, 0xFFFB)                   # noqa: E702
    a.b(LDA_I, 3); a.op_abs(STA, org + STUB_STATE)                          # noqa: E702 init running
    a.b(LDA_I, bank_for(sid.init) if own_irq else 0x37); a.b(0x85, 0x01)    # noqa: E702 STA $01
    if not own_irq:
        a.b(CLI)
    a.b(LDA_I, song - 1, LDX_I, 0, LDY_I, 0)
    a.op_abs(JSR, sid.init)
    if own_irq:
        a.b(LDA_I, 0x37); a.b(0x85, 0x01)                                   # noqa: E702
        # only now our interrupt: play must not run before init has finished
        if mode == 'cia':
            a.b(LDA_I, 0x81); a.op_abs(STA, 0xDC0D)                         # noqa: E702
            a.b(LDA_I, 0x11); a.op_abs(STA, 0xDC0E)                         # noqa: E702
        else:
            a.b(LDA_I, 0x1B); a.op_abs(STA, 0xD011)                         # noqa: E702 line < 256
            a.b(LDA_I, 0x30); a.op_abs(STA, 0xD012)                         # noqa: E702
            a.b(LDA_I, 0xFF); a.op_abs(STA, 0xD019)                         # noqa: E702
            a.b(LDA_I, 0x01); a.op_abs(STA, 0xD01A)                         # noqa: E702
    a.b(LDA_I, 1); a.op_abs(STA, org + STUB_STATE)                          # noqa: E702 init returned
    a.b(CLI)
    a.label('main')
    a.op_abs(LDA, org + STUB_FLAG)
    a.branch(BEQ, 'main')
    # stop: back to a quiet C64 at READY
    a.b(SEI)
    a.b(LDA_I, 0x37); a.b(0x85, 0x01)                                       # noqa: E702
    a.b(LDA_I, 0); a.op_abs(STA, 0xD01A)                                    # noqa: E702
    a.b(LDA_I, 0xFF); a.op_abs(STA, 0xD019)                                 # noqa: E702
    _silence(a, 'sil2', sid)
    a.b(LDA_I, 2); a.op_abs(STA, org + STUB_STATE)                          # noqa: E702
    # The tune may have used zero page and $0200-$03FF (the PSID rules allow it), so a BASIC
    # warm start can leave a broken BASIC behind: reset through the KERNAL instead, as a
    # restart would (RAM above $0400 is kept, the stub included).
    a.op_abs(JMPI, 0xFFFC)
    if own_irq:
        a.label('irqram')                       # via $FFFE: push A X Y as the KERNAL's $FF48 does
        a.b(PHA, 0x8A, PHA, 0x98, PHA)                                      # PHA TXA PHA TYA PHA
        a.label('irq')                          # via $0314 (KERNAL) or from irqram
        a.b(0xA5, 0x01, PHA)                                                # LDA $01, PHA
        a.b(LDA_I, 0x35); a.b(0x85, 0x01)                                   # noqa: E702 I/O in to acknowledge
        if mode == 'cia':
            a.op_abs(LDA, 0xDC0D)
        else:
            a.b(LDA_I, 0xFF); a.op_abs(STA, 0xD019)                         # noqa: E702
        a.b(LDA_I, bank_for(sid.play)); a.b(0x85, 0x01)                     # noqa: E702
        a.op_abs(JSR, sid.play)
        a.b(PLA); a.b(0x85, 0x01)                                           # noqa: E702
        a.op_abs(INC, org + STUB_COUNT)
        a.b(PLA, 0xA8, PLA, 0xAA, PLA)                                      # PLA TAY PLA TAX PLA
        a.label('nmi')
        a.b(0x40)                                                           # RTI (also the NMI handler)
    return a.done()


def _silence(a, name, sid):
    a.b(LDX_I, 0x18, LDA_I, 0)
    a.label(name)
    for base in sid.sid_addresses():
        a.op_abs(STA_X, base)
    a.b(DEX)
    a.branch(BPL, name)


def stub_address(sid, size):
    """Where the stub goes. With a free-memory hint in the PSID header (start page and
    length), inside it, preferring RAM above the screen; otherwise $C000, else the first
    free page from $0800 up. The PSID rules leave $0000-$03FF to the tune, and the stub
    stays off the ROM areas so the KERNAL's SYS can reach it and the IRQ can run it.
    Returns the address; one below $0800 means the stub is on the screen."""
    def ok(a):
        e = a + size
        return a >= 0x0400 and (e <= 0xA000 or 0xC000 <= a and e <= 0xD000) and not (a < sid.end and e > sid.load)
    if sid.start_page not in (0, 0xFF) and sid.page_length:
        lo, hi = sid.start_page << 8, (sid.start_page + sid.page_length) << 8
        for a in [p << 8 for p in range(max(sid.start_page, 8), sid.start_page + sid.page_length)] + [lo]:
            if a + size <= hi and ok(a):
                return a
    for a in [0xC000] + [p << 8 for p in range(0x08, 0xA0)] + [0xCF00 - 0x100 * i for i in range(15)]:
        if ok(a):
            return a
    raise ValueError('no free RAM for the player stub outside the tune')


# ============================================================ jobs (USB thread) ===
def screen_codes(text):
    out = bytearray()
    for c in text.upper():
        o = ord(c)
        if 0x41 <= o <= 0x5A:
            out.append(o - 0x40)
        elif 0x20 <= o <= 0x3F:
            out.append(o)
        else:
            out.append(0x2E)
    return bytes(out)


def show_info(ch, sid, song):
    """Title, author and song on the C64 screen (.sid data never loads below $07E8)."""
    lines = ['CHAMGUI SID PLAYER', '', sid.title, sid.author, sid.released, '',
             f'SONG {song} OF {sid.songs}', '', sid.kind + ' ' + sid.timing(song, True)[0].upper()]
    scr = bytearray(b' ' * 1000)
    for i, ln in enumerate(lines):
        codes = screen_codes(ln[:38])
        scr[(i + 2) * 40 + 1:(i + 2) * 40 + 1 + len(codes)] = codes
    ch.write_mem(0x0400, bytes(scr))


def play(ch, sid, song, progress=None):
    """At READY in C64 mode: load the tune and start it. Returns a dict for the GUI."""
    if not c64.c64_ram_visible(ch):
        if c64.c128_mode(ch):
            raise c64_error('the C128 core is in C128 mode; switch it to C64 mode first (GO64)')
        raise c64_error('C64 RAM is not visible over USB: is a C64 core running?')
    if not c64.wait_ready(ch, 3):
        raise c64_error('the C64 is not at the READY prompt')
    pal = ch.read_mem(0x02A6, 1)[0] == 1
    lbl = sid.title or sid.name
    if sid.basic:
        prg = bytes([sid.load & 0xFF, sid.load >> 8]) + sid.body
        c64.load_prg(ch, prg, lambda d: progress and progress(d, len(sid.body), f'Writing {lbl}'))
        ch.write_mem(0x030C, bytes([song - 1]))
        c64.type_keys(ch, 'RUN\r')
        return {'stub': None, 'pal': pal, 'how': 'RUN (RSID BASIC tune)'}
    ch.write_mem(sid.load, sid.body, lambda d: progress and progress(d, len(sid.body), f'Writing {lbl}'))
    org = stub_address(sid, len(build_stub(0x1000, sid, song, pal)))
    stub = build_stub(org, sid, song, pal)
    ch.write_mem(org, stub)
    c64.type_keys(ch, f'SYS{org + 3}\r')
    end = time.time() + 3
    while True:                       # the stub sets its state to 1 once init has run
        st = stub_state(ch, org)
        if st and (st['state'] == 1 or sid.rsid and st['state'] == 3):
            break
        if time.time() > end:
            raise c64_error(f'the player stub at ${org:04X} did not start (or the tune\'s init did not return)')
        time.sleep(0.1)
    if org >= 0x0800 and not sid.rsid:   # only now: BASIC has read the SYS line from the screen
        show_info(ch, sid, song)
    if sid.rsid or not sid.play:
        how = 'the tune runs its own interrupt' + (' (RSID)' if sid.rsid else '')
    else:
        how = ('CIA timer' if sid.timing(song, pal)[0] == 'cia' else 'raster') + ' interrupt'
    return {'stub': org, 'pal': pal, 'how': f'player stub at ${org:04X}-${org + len(stub) - 1:04X}, {how}'}


def stub_state(ch, org):
    """The stub's flag, play counter and state, or None. Two reads must agree and make
    sense: with another program polling the Chameleon at the same time, replies can be
    out of step."""
    for _ in range(3):
        a, b = ch.read_mem(org, 3), ch.read_mem(org, 3)
        if a[0] == b[0] and a[2] == b[2] and a[0] in (0, 1) and a[2] in (1, 2, 3):
            return {'flag': a[0], 'count': b[1], 'state': a[2]}
    return None


def stop(ch, org, timeout=2.0):
    """Ask the stub to stop. True when it got back to READY (seen twice, for the reason above)."""
    ch.write_mem(org + STUB_FLAG, b'\1')
    end, seen = time.time() + timeout, 0
    while time.time() < end:
        seen = seen + 1 if ch.read_mem(org + STUB_STATE, 1)[0] == 2 else 0
        if seen >= 2:
            return c64.wait_ready(ch, 5)        # the stub resets through $FFFC: wait for READY
        time.sleep(0.1)
    return False


def c64_error(msg):
    from .device import ChacoError
    return ChacoError(msg)


# ===================================================== HVSC song-length database ===
def load_songlengths(path):
    """HVSC Songlengths.md5: {md5 of the whole .sid file: [seconds per song]}."""
    out = {}
    with open(path, encoding='latin-1') as fh:
        for line in fh:
            line = line.strip()
            if not line or line[0] in ';[' or '=' not in line:
                continue
            md5, times = line.split('=', 1)
            secs = []
            for t in times.split():
                t = t.split('(')[0]
                try:
                    m, rest = t.split(':')
                    secs.append(int(m) * 60 + float(rest))
                except ValueError:
                    secs.append(None)
            out[md5.strip().lower()] = secs
    return out


def fmt_time(secs):
    if secs is None:
        return '?'
    secs = int(secs)
    return f'{secs // 60}:{secs % 60:02d}'
