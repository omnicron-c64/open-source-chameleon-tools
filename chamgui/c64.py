"""C64 helpers: disk images, loading and starting PRGs over USB, a 6502
disassembler and screen-code conversion.

Works with any core that puts C64 RAM at USB address 0x000000 (the C64 port
and the Kawari cart core; the manual says the same for the OEM core). Nothing
here needs the C64's I/O area: only RAM is read and written, and programs are
started by typing RUN or SYS into the KERNAL keyboard buffer.
"""
import time

DEBUG_WINDOW = 0x40000000
SAMPLE_PAIRS = (0x00, 0x08, 0x0A, 0x0C, 0x0E, 0x12, 0x14, 0x16, 0x18, 0x1A, 0x1C, 0x1E)
KERNAL_VECTORS = bytes.fromhex('8be383a47ca51aa7e4a786ae')   # $0300-$030B after a normal start
READY_LOOP = range(0xE5CD, 0xE5D7)                               # KERNAL waits for a key here

# =================================================================== disk images ===
D64_SECTORS = [21] * 17 + [19] * 7 + [18] * 6 + [17] * 10       # tracks 1-40
FILE_TYPES = {0: 'DEL', 1: 'SEQ', 2: 'PRG', 3: 'USR', 4: 'REL', 5: 'CBM', 6: 'DIR'}


class DiskImage:
    """Read-only access to .d64 (35/40 tracks), .d71 and .d81 images."""

    def __init__(self, data, name=''):
        self.data, self.name = data, name
        n = len(data)
        if n in (174848, 175531, 196608, 197376):
            self.kind, self.tracks = 'd64', 35 if n < 190000 else 40
            self.dir_ts = (18, 1)
        elif n in (349696, 351062):
            self.kind, self.tracks = 'd71', 70
            self.dir_ts = (18, 1)
        elif n in (819200, 822400):
            self.kind, self.tracks = 'd81', 80
            self.dir_ts = (40, 3)
        else:
            raise ValueError(f'{name or "image"}: {n} bytes is not a .d64, .d71 or .d81 size')

    def offset(self, track, sector):
        if self.kind == 'd81':
            if not (1 <= track <= 80 and sector < 40):
                raise ValueError(f'bad track/sector {track}/{sector}')
            return ((track - 1) * 40 + sector) * 256
        side, t = (0, track) if track <= 35 or self.kind == 'd64' else (1, track - 35)
        if not (1 <= t <= (self.tracks if self.kind == 'd64' else 35)) or sector >= D64_SECTORS[t - 1]:
            raise ValueError(f'bad track/sector {track}/{sector}')
        off = sum(D64_SECTORS[:t - 1]) + sector
        if side:
            off += sum(D64_SECTORS[:35])
        return off * 256

    def sector(self, track, sector):
        o = self.offset(track, sector)
        return self.data[o:o + 256]

    def disk_name(self):
        if self.kind == 'd81':
            hdr = self.sector(40, 0)
            return petscii_to_text(hdr[4:20]), petscii_to_text(hdr[22:27])
        bam = self.sector(18, 0)
        return petscii_to_text(bam[0x90:0xA0]), petscii_to_text(bam[0xA2:0xA7])

    def directory(self):
        """List of dicts: name (text), raw (bytes), type, closed, locked, blocks, ts."""
        out, seen = [], set()
        t, s = self.dir_ts
        while t and (t, s) not in seen and len(seen) < 300:
            seen.add((t, s))
            try:
                sec = self.sector(t, s)
            except ValueError:
                break                       # broken link (or not a CBM disk, e.g. CP/M)
            for i in range(8):
                e = sec[i * 32:(i + 1) * 32]
                ftype = e[2]
                if ftype == 0:
                    continue
                raw = e[5:21].rstrip(b'\xa0')
                if not self._valid_entry(ftype, raw, e[3], e[4]):
                    continue                # not a CBM entry (CP/M disks keep other data here)
                out.append({'name': petscii_to_text(raw), 'raw': raw, 'type': FILE_TYPES.get(ftype & 7, '???'),
                            'closed': bool(ftype & 0x80), 'locked': bool(ftype & 0x40),
                            'blocks': e[30] | e[31] << 8, 'ts': (e[3], e[4])})
            t, s = sec[0], sec[1]
        return out

    def _valid_entry(self, ftype, raw, t, s):
        if ftype & 0x30 or (ftype & 0x0F) > (6 if self.kind == 'd81' else 4):
            return False
        bad = sum(1 for c in raw if not (0x20 <= c <= 0x5F or 0xC1 <= c <= 0xDA or c == 0xA0))
        if not raw or bad > 2:
            return False
        if t == 0:
            return (ftype & 7) == 0
        try:
            self.offset(t, s)
        except ValueError:
            return False
        return True

    def read_file(self, entry):
        out, seen = bytearray(), set()
        t, s = entry['ts']
        while t:
            if (t, s) in seen or len(seen) > 4000:
                raise ValueError('broken sector chain')
            seen.add((t, s))
            sec = self.sector(t, s)
            if sec[0] == 0:
                out += sec[2:sec[1] + 1]
                break
            out += sec[2:]
            t, s = sec[0], sec[1]
        return bytes(out)


def petscii_to_text(b):
    out = []
    for c in b:
        if 0x41 <= c <= 0x5A or 0x30 <= c <= 0x39 or 0x20 <= c <= 0x2F or 0x3A <= c <= 0x40:
            out.append(chr(c))
        elif 0xC1 <= c <= 0xDA:
            out.append(chr(c - 0x80))
        elif c == 0xA0:
            out.append(' ')
        else:
            out.append('·')
    return ''.join(out).rstrip()


# =================================================================== USB helpers ===
def c64_ram_visible(ch):
    """True when USB address 0 is C64 RAM (KERNAL vectors in place)."""
    return ch.read_mem(0x0300, 12) == KERNAL_VECTORS


def cpu_samples(ch):
    """Sampled CPU addresses from the debug window, or None if the core has none."""
    d = ch.read_mem(DEBUG_WINDOW, 0x20)
    pcs = [d[o] | d[o + 1] << 8 for o in SAMPLE_PAIRS]
    if all(p == 0xFFFF for p in pcs) or all(p == 0 for p in pcs):
        return None, None
    if d == ch.read_mem(0, 0x20) or ch.read_mem(DEBUG_WINDOW + 0x300, 12) == KERNAL_VECTORS:
        return None, None           # the OEM core shows a copy of C64 RAM there, not a debug window
    return pcs, d[2]


ROM_IMAGE = 0x0F0000       # C64 port / Kawari: BASIC at +0, KERNAL at +$2000
CRT_MEMORY = 0x200000      # C64 port: .crt ROM banks, 8 KB each, in file order


IFROM_MEMORY = 0x110000    # C128 core: internal function ROM, 32 KB ($8000-$FFFF)


def c128_state(ch):
    """C128 core: {'c64': in C64 mode, 'cr': MMU configuration ($FF00)}; None on other cores
    (download port $8AC bit 7 = C128 core, bit 6 = C64 mode; $8AD = CR)."""
    d = ch.read_mem(DOWNLOAD + 0x0C, 4)
    if d[2] != 0x44 or not d[0] & 0x80:
        return None
    return {'c64': bool(d[0] & 0x40), 'cr': d[1]}


def read_as_c128(ch, addr, n, cr):
    """C128 mode: memory as the 8502 sees it under MMU configuration cr. RAM bank 1 keeps the
    bottom 1K common (the KERNAL's $D506 setting); $FF00-$FF04 are the MMU registers."""
    bank = (cr >> 6) & 1
    lo_sel, hi_sel = (cr >> 2) & 3, (cr >> 4) & 3
    dl = download_state(ch)
    out = bytearray()
    edges = [0x400, 0x4000, 0x8000, 0xC000, 0xD000, 0xE000, 0xFF00, 0xFF05, 0x10000]
    a, end = addr, addr + n
    while a < end:
        b = min([e for e in edges if e > a] + [end])
        if a >= 0xFF00 and a < 0xFF05:
            src = a                                               # MMU registers: RAM shown
        elif 0x4000 <= a < 0x8000 and not cr & 2:
            src = ROM_IMAGE + 0xC000 + a - 0x4000                 # BASIC LO
        elif 0x8000 <= a < 0xC000 and lo_sel != 3:
            src = (ROM_IMAGE + 0x10000 + a - 0x8000, IFROM_MEMORY + (a & 0x7FFF),
                   dl.get('roml', CRT_MEMORY) + (a & 0x3FFF))[lo_sel]
        elif 0xD000 <= a < 0xE000 and not cr & 1:
            src = bank << 16 | a                                  # I/O: RAM shown
        elif a >= 0xC000 and hi_sel != 3:
            if 0xD000 <= a < 0xE000 and hi_sel == 0:
                src = ROM_IMAGE + 0x14000 + a - 0xD000            # character ROM
            else:
                src = (ROM_IMAGE + 0x8000 + a - 0xC000, IFROM_MEMORY + (a & 0x7FFF),
                       dl.get('romh', CRT_MEMORY) + (a & 0x3FFF))[hi_sel]
        else:
            src = (bank if a >= 0x400 else 0) << 16 | a
        out += ch.read_mem(src, b - a)
        a = b
    names = ('system', 'internal', 'external', 'RAM')
    note = (f'C128 mode, MMU $FF00=${cr:02X}: RAM bank {bank}, $8000 {names[lo_sel]}, $C000 {names[hi_sel]}'
            + (', I/O at $D000' if not cr & 1 else '') + ('' if cr & 2 else ', BASIC LO at $4000'))
    return bytes(out), note


def read_as_cpu(ch, addr, n):
    """Read C64 memory as the CPU sees it: BASIC and KERNAL ROM where $01 maps them in
    (on the C128 core in C128 mode, as its MMU maps it). Needs the ROM copy the C64
    port, Kawari and C128 cores keep at 0x0F0000; otherwise (and for the I/O area)
    the RAM is returned. Returns (data, note)."""
    if ch.read_mem(DOWNLOAD + 0x0E, 1)[0] == 0x44:
        st = c128_state(ch)
        if st and not st['c64']:
            return read_as_c128(ch, addr, n, st['cr'])
    data = bytearray(ch.read_mem(addr, n))
    if ch.read_mem(ROM_IMAGE + 4, 8) != b'CBMBASIC':
        return bytes(data), 'RAM only (this core has no ROM copy at $0F0000)'
    pcs, port = cpu_samples(ch)
    if port is None:
        port = 0x37
    hiram, loram = port & 2, port & 1
    for lo, hi, img, on in ((0xA000, 0xC000, ROM_IMAGE, hiram and loram),
                            (0xE000, 0x10000, ROM_IMAGE + 0x2000, hiram)):
        a, b = max(addr, lo), min(addr + n, hi)
        if on and a < b:
            data[a - addr:b - addr] = ch.read_mem(img + a - lo, b - a)
    io = addr < 0xE000 and addr + n > 0xD000 and (port & 3) and port & 4
    note = f'$01=${port:02X}' + ('; I/O area shows RAM' if io else '')
    if addr + n > 0x8000 and ch.read_mem(DOWNLOAD + 0x0E, 1)[0] == 0x44:
        cart = ch.read_mem(DEBUG_WINDOW + 3, 1)[0]      # bit 7 attached, 6 EXROM, 5 GAME (low = active)
        dl = download_state(ch)
        roml = dl.get('roml', CRT_MEMORY)
        romh = dl.get('romh', CRT_MEMORY + 0x2000)
        if cart & 0x80:
            exrom, game = cart & 0x40, cart & 0x20
            ultimax = exrom and not game
            areas = []
            if not exrom or ultimax:
                areas.append((0x8000, 0xA000, roml, ultimax or (hiram and loram)))
            if not exrom and not game:
                areas.append((0xA000, 0xC000, romh, hiram))
            if ultimax:
                areas.append((0xE000, 0x10000, romh, True))
            hit = False
            for lo, hi, img, on in areas:
                a, b = max(addr, lo), min(addr + n, hi)
                if on and a < b:
                    data[a - addr:b - addr] = ch.read_mem(img + a - lo, b - a)
                    hit = True
            if hit:
                note += (f"; cartridge ROM: ROML ${roml:06X}, ROMH ${romh:06X} in SDRAM (live banks)"
                         if 'roml' in dl else '; cartridge ROM shown from its first banks')
    return bytes(data), note


def at_ready(ch):
    """BASIC waiting for input: CPU in the KERNAL key loop (or, without CPU samples,
    an empty keyboard buffer and the cursor enabled)."""
    pcs, _ = cpu_samples(ch)
    zp = ch.read_mem(0xC6, 8)
    if zp[0] != 0:
        return False
    if pcs is None:
        return ch.read_mem(0xCC, 1)[0] == 0
    return sum(1 for p in pcs if p in READY_LOOP) >= len(pcs) // 2


def wait_ready(ch, timeout=10.0):
    end = time.time() + timeout
    while time.time() < end:
        try:
            if c64_ram_visible(ch) and at_ready(ch):
                return True
        except Exception:      # noqa: BLE001 - core still starting
            pass
        time.sleep(0.4)
    return False


def type_keys(ch, text, c128=False):
    """Put up to 10 characters into the KERNAL keyboard buffer (C128 mode: $034A, count $D0)."""
    b = text.encode('latin-1')
    if len(b) > 10:
        raise ValueError('the keyboard buffer holds 10 characters')
    ch.write_mem(0x034A if c128 else 0x0277, b)
    ch.write_mem(0x00D0 if c128 else 0x00C6, bytes([len(b)]))


def c128_mode(ch):
    """C128 core in C128 mode: the MMU says so (download port $8AC), or, on older builds,
    the C128 KERNAL's IRQ vector ($FA65) is in RAM at $0314."""
    if ch.read_mem(DOWNLOAD + 0x0E, 1)[0] == 0x44:
        st = c128_state(ch)
        if st:
            return not st['c64']
    return ch.read_mem(0x0314, 2) == b'\x65\xfa'


C128_READY_LOOP = range(0xC25E, 0xC264)                          # C128 screen editor waits for a key


def c128_at_ready(ch):
    """C128 mode at READY: the CPU sits in the screen editor's key loop with the buffer
    empty (after a reset the C128 first tries to autoboot from disk, which takes a while)."""
    if not c128_mode(ch) or ch.read_mem(0x00D0, 1)[0]:
        return False
    pcs, port = cpu_samples(ch)
    if not pcs:
        return True
    return sum(pc in C128_READY_LOOP for pc in pcs) * 2 >= len(pcs)


def wait_ready_any(ch, timeout=20.0):
    """Wait for READY after a start: 'c64' or 'c128' (C128 core in C128 mode)."""
    end = time.time() + timeout
    while time.time() < end:
        try:
            if c64_ram_visible(ch) and at_ready(ch):
                return 'c64'
            if c128_at_ready(ch):
                return 'c128'
        except Exception:      # noqa: BLE001 - core still starting
            pass
        time.sleep(0.3)
    return None


C128_VM1 = 0x0A2C          # C128 KERNAL: $D018 value of the 40-column text screen
C128_VM3 = 0x0A2E          # C128 KERNAL: VDC text screen start, high byte
C128_MODE = 0x00D7         # C128 KERNAL: bit 7 = the 80-column (VDC) screen is the active one
VDC_RAM = 0x610000         # C128 core: the VDC's 64 KB RAM in SDRAM


def c128_screen(ch):
    """C128 mode: ('vic', address) of the 40-column screen, or ('vdc', USB address) of the
    80-column screen when that is the active one."""
    if ch.read_mem(C128_MODE, 1)[0] & 0x80:
        return 'vdc', VDC_RAM + (ch.read_mem(C128_VM3, 1)[0] << 8)
    return 'vic', (ch.read_mem(C128_VM1, 1)[0] >> 4) * 0x400


def go64(ch, timeout=10.0):
    """C128 core in C128 mode at READY: type GO64, answer Y, wait for the C64 READY prompt."""
    from .device import ChacoError
    type_keys(ch, 'GO64\r', c128=True)
    time.sleep(0.5)
    end = time.time() + 5
    while not c128_at_ready(ch):                 # waiting at "ARE YOU SURE?"
        if not c128_mode(ch):
            break
        if time.time() > end:
            raise ChacoError('GO64 did not ask "ARE YOU SURE?"')
        time.sleep(0.2)
    if c128_mode(ch):
        type_keys(ch, 'Y\r', c128=True)
    time.sleep(1.0)
    if not wait_ready(ch, timeout):
        raise ChacoError('the C128 did not reach the C64 READY prompt after GO64')


def basic_start_line(prg_body, load):
    """If the PRG is a BASIC program starting with 'SYS nnnn', return nnnn."""
    if load != 0x0801 or len(prg_body) < 8:
        return None
    line = prg_body[4:prg_body.find(b'\0', 4)]
    if line[:1] == b'\x9e':
        digits = bytes(c for c in line[1:].lstrip(b' (') if 0x30 <= c <= 0x39)[:5]
        if digits:
            return int(digits)
    return None


def load_prg(ch, prg, progress=None):
    """Write a PRG into C64 RAM like LOAD"name",8,1 would, set the BASIC pointers.
    Returns (load address, end address)."""
    if len(prg) < 3:
        raise ValueError('PRG too short')
    load = prg[0] | prg[1] << 8
    body = prg[2:]
    end = load + len(body)
    if end > 0x10000:
        raise ValueError(f'PRG from ${load:04X} with {len(body)} bytes runs past $FFFF')
    ch.write_mem(load, body, progress)
    lo, hi = end & 0xFF, end >> 8
    ch.write_mem(0x00AE, bytes([lo, hi]))                     # end of load (KERNAL)
    if load == 0x0801:
        ch.write_mem(0x002D, bytes([lo, hi, lo, hi, lo, hi]))  # VARTAB, ARYTAB, STREND
    return load, end


# =================================================================== screen codes ===
def screen_char(code, lower=False):
    """Approximate text for a C64 screen code (reverse bit ignored)."""
    c = code & 0x7F
    if c == 0:
        return '@'
    if 1 <= c <= 26:
        return chr(0x60 + c) if lower else chr(0x40 + c)
    if 27 <= c <= 63:
        return {28: '£', 30: '↑', 31: '←'}.get(c, chr(c))
    if lower and 65 <= c <= 90:
        return chr(c)
    if c == 64:
        return '─'
    if c in (93, 66):
        return '│'
    if c == 96 or c == 32 + 64:
        return ' '
    if c in (102, 104, 127):
        return '▒'
    if c in (97, 98, 117, 116, 101, 103, 106, 118):
        return '▌'
    if c == 81:
        return '●'
    if c == 83:
        return '♥'
    if c == 90:
        return '♦'
    if c == 88:
        return '♣'
    if c == 65:
        return '♠'
    return '▒'


# =================================================================== disassembler ===
_MODES = {
    'imp': (1, '{m}'), 'acc': (1, '{m} A'), 'imm': (2, '{m} #${b:02X}'), 'zp': (2, '{m} ${b:02X}'),
    'zpx': (2, '{m} ${b:02X},X'), 'zpy': (2, '{m} ${b:02X},Y'), 'izx': (2, '{m} (${b:02X},X)'),
    'izy': (2, '{m} (${b:02X}),Y'), 'abs': (3, '{m} ${w:04X}'), 'abx': (3, '{m} ${w:04X},X'),
    'aby': (3, '{m} ${w:04X},Y'), 'ind': (3, '{m} (${w:04X})'), 'rel': (2, '{m} ${t:04X}'),
}
_OPS = {}


def _def(spec):
    for item in spec.split():
        op, m, mode = item.split(':')
        _OPS[int(op, 16)] = (m, mode)


_def('00:BRK:imp 01:ORA:izx 05:ORA:zp 06:ASL:zp 08:PHP:imp 09:ORA:imm 0A:ASL:acc 0D:ORA:abs 0E:ASL:abs '
     '10:BPL:rel 11:ORA:izy 15:ORA:zpx 16:ASL:zpx 18:CLC:imp 19:ORA:aby 1D:ORA:abx 1E:ASL:abx '
     '20:JSR:abs 21:AND:izx 24:BIT:zp 25:AND:zp 26:ROL:zp 28:PLP:imp 29:AND:imm 2A:ROL:acc 2C:BIT:abs '
     '2D:AND:abs 2E:ROL:abs 30:BMI:rel 31:AND:izy 35:AND:zpx 36:ROL:zpx 38:SEC:imp 39:AND:aby 3D:AND:abx '
     '3E:ROL:abx 40:RTI:imp 41:EOR:izx 45:EOR:zp 46:LSR:zp 48:PHA:imp 49:EOR:imm 4A:LSR:acc 4C:JMP:abs '
     '4D:EOR:abs 4E:LSR:abs 50:BVC:rel 51:EOR:izy 55:EOR:zpx 56:LSR:zpx 58:CLI:imp 59:EOR:aby 5D:EOR:abx '
     '5E:LSR:abx 60:RTS:imp 61:ADC:izx 65:ADC:zp 66:ROR:zp 68:PLA:imp 69:ADC:imm 6A:ROR:acc 6C:JMP:ind '
     '6D:ADC:abs 6E:ROR:abs 70:BVS:rel 71:ADC:izy 75:ADC:zpx 76:ROR:zpx 78:SEI:imp 79:ADC:aby 7D:ADC:abx '
     '7E:ROR:abx 81:STA:izx 84:STY:zp 85:STA:zp 86:STX:zp 88:DEY:imp 8A:TXA:imp 8C:STY:abs 8D:STA:abs '
     '8E:STX:abs 90:BCC:rel 91:STA:izy 94:STY:zpx 95:STA:zpx 96:STX:zpy 98:TYA:imp 99:STA:aby 9A:TXS:imp '
     '9D:STA:abx A0:LDY:imm A1:LDA:izx A2:LDX:imm A4:LDY:zp A5:LDA:zp A6:LDX:zp A8:TAY:imp A9:LDA:imm '
     'AA:TAX:imp AC:LDY:abs AD:LDA:abs AE:LDX:abs B0:BCS:rel B1:LDA:izy B4:LDY:zpx B5:LDA:zpx B6:LDX:zpy '
     'B8:CLV:imp B9:LDA:aby BA:TSX:imp BC:LDY:abx BD:LDA:abx BE:LDX:aby C0:CPY:imm C1:CMP:izx C4:CPY:zp '
     'C5:CMP:zp C6:DEC:zp C8:INY:imp C9:CMP:imm CA:DEX:imp CC:CPY:abs CD:CMP:abs CE:DEC:abs D0:BNE:rel '
     'D1:CMP:izy D5:CMP:zpx D6:DEC:zpx D8:CLD:imp D9:CMP:aby DD:CMP:abx DE:DEC:abx E0:CPX:imm E1:SBC:izx '
     'E4:CPX:zp E5:SBC:zp E6:INC:zp E8:INX:imp E9:SBC:imm EA:NOP:imp EC:CPX:abs ED:SBC:abs EE:INC:abs '
     'F0:BEQ:rel F1:SBC:izy F5:SBC:zpx F6:INC:zpx F8:SED:imp F9:SBC:aby FD:SBC:abx FE:INC:abx')
# common undocumented opcodes
_def('03:SLO:izx 07:SLO:zp 0F:SLO:abs 13:SLO:izy 17:SLO:zpx 1B:SLO:aby 1F:SLO:abx 23:RLA:izx 27:RLA:zp '
     '2F:RLA:abs 33:RLA:izy 37:RLA:zpx 3B:RLA:aby 3F:RLA:abx 43:SRE:izx 47:SRE:zp 4F:SRE:abs 53:SRE:izy '
     '57:SRE:zpx 5B:SRE:aby 5F:SRE:abx 63:RRA:izx 67:RRA:zp 6F:RRA:abs 73:RRA:izy 77:RRA:zpx 7B:RRA:aby '
     '7F:RRA:abx 83:SAX:izx 87:SAX:zp 8F:SAX:abs 97:SAX:zpy A3:LAX:izx A7:LAX:zp AF:LAX:abs B3:LAX:izy '
     'B7:LAX:zpy BF:LAX:aby C3:DCP:izx C7:DCP:zp CF:DCP:abs D3:DCP:izy D7:DCP:zpx DB:DCP:aby DF:DCP:abx '
     'E3:ISC:izx E7:ISC:zp EF:ISC:abs F3:ISC:izy F7:ISC:zpx FB:ISC:aby FF:ISC:abx 0B:ANC:imm 4B:ALR:imm '
     '6B:ARR:imm CB:AXS:imm EB:SBC:imm')


def disassemble(data, base, count=None):
    """Yield (address, bytes, text, documented) for data starting at base."""
    i, n = 0, 0
    while i < len(data) and (count is None or n < count):
        op = data[i]
        m, mode = _OPS.get(op, ('???', 'imp'))
        size, fmt = _MODES[mode]
        if i + size > len(data):
            break
        b = data[i + 1] if size > 1 else 0
        w = data[i + 1] | data[i + 2] << 8 if size == 3 else 0
        t = (base + i + 2 + (b - 256 if b & 0x80 else b)) & 0xFFFF
        text = fmt.format(m=m, b=b, w=w, t=t)
        documented = op in _OPS and op not in _ILLEGAL
        yield base + i, bytes(data[i:i + size]), text, documented
        i += size
        n += 1


_ILLEGAL = {op for op in _OPS if _OPS[op][0] in ('SLO', 'RLA', 'SRE', 'RRA', 'SAX', 'LAX', 'DCP', 'ISC',
                                                  'ANC', 'ALR', 'ARR', 'AXS')} | {0xEB}


# =================================================================== monitor ===
# Cores built with the USB monitor (C64 port, branch "monitor") answer in the debug
# window at $40000080-$4000009F:
#   write $80: 1 = break at the next instruction, 2 = run, 3 = step one instruction
#   write $81: breakpoint enable mask (bit n = breakpoint n), $84-$8B: breakpoints 0-3 (lo, hi)
#   write $83 (version 2): two bits per breakpoint, 0 execute, 1 read, 2 write, 3 read or write
#   read  $80 bit 0 = stopped, $81 mask, $82 break counter, $84-$8B breakpoints,
#         $8E/$8F = 'M', version, $90/$91 break PC, $92-$96 A X Y S P, $97 = $01,
#         $98/$99 live PC; version 2: $8C why it stopped (1 breakpoint, 2 break, 3 step,
#         4 watch), $9A/$9B watched access address, $9C data, $9D bit 0 write, $9E/$9F its PC
MONITOR = DEBUG_WINDOW + 0x880    # C128 core at $880; the C64 port and Kawari decode the low byte ($80)


def monitor_present(ch):
    return ch.read_mem(MONITOR + 0x0E, 2)[0] == 0x4D


def monitor_state(ch):
    d = ch.read_mem(MONITOR, 0x20)
    return {'stopped': bool(d[0] & 1), 'mask': d[1] & 15, 'count': d[2],
            'bps': [d[4 + 2 * i] | d[5 + 2 * i] << 8 for i in range(4)],
            'pc': d[0x10] | d[0x11] << 8, 'a': d[0x12], 'x': d[0x13], 'y': d[0x14], 's': d[0x15],
            'p': d[0x16], 'port': d[0x17], 'version': d[0x0F], 'live': d[0x18] | d[0x19] << 8,
            'mode': d[3] if d[0x0F] >= 2 else 0, 'cause': d[0x0C] if d[0x0F] >= 2 else 0,
            'w_addr': d[0x1A] | d[0x1B] << 8, 'w_data': d[0x1C], 'w_write': bool(d[0x1D] & 1),
            'w_pc': d[0x1E] | d[0x1F] << 8}


WATCH_MODES = ('exec', 'read', 'write', 'access')
CAUSES = {1: 'breakpoint', 2: 'break', 3: 'step', 4: 'watch'}


def monitor_cmd(ch, what):
    ch.write_mem(MONITOR, bytes([{'break': 1, 'run': 2, 'step': 3}[what]]))


def monitor_set_bps(ch, mask, addrs, mode=None):
    """mode: two bits per breakpoint (WATCH_MODES index); None leaves it as it is."""
    data = b''.join(bytes([a & 0xFF, a >> 8 & 0xFF]) for a in addrs)
    ch.write_mem(MONITOR + 1, b'\0')
    ch.write_mem(MONITOR + 4, data)
    if mode is not None:
        ch.write_mem(MONITOR + 3, bytes([mode & 0xFF]))
    ch.write_mem(MONITOR + 1, bytes([mask & 15]))


def flags(p):
    return ''.join(c if p >> (7 - i) & 1 else '-' for i, c in enumerate('NV-BDIZC'))


# ============================================================ USB file download ===
# Cores built with the USB download port (branch "monitor" of the C64 port and the
# Kawari cart core, branch "usb-download" of the C128 core) feed a file through the
# same path as the OSD file loader. Registers at $8A0 (the C64 port and Kawari
# also answer at $A0; the C128 core uses $80-$FF for its Z80 log):
#   write $8A0 = file index (2 = CRT, 6 = C128 internal function ROM, $42 = PRG)
#   opens a download, writes anywhere in $1000-$1FFF are the file's bytes in order,
#   write $8A1 closes it, write $8A2 detaches the cartridge. Read $8A0: bit 0 open,
#   bit 1 cartridge attached; $8A4-$8A6 bytes received; version 2: $8A8/$8A9 and
#   $8AA/$8AB = the live ROML / ROMH 8K block in SDRAM (address >> 13);
#   $8AE/$8AF = 'D', version.
DOWNLOAD = DEBUG_WINDOW + 0x8A0
DOWNLOAD_DATA = DEBUG_WINDOW + 0x1000
FILE_CRT = 0x02
FILE_IFR = 0x06
FILE_PRG = 0x42

CRT_TYPES = {
    0: 'Normal cartridge', 1: 'Action Replay', 3: 'Final Cartridge III', 4: 'Simons BASIC',
    5: 'Ocean', 7: 'Fun Play / Power Play', 8: 'Super Games', 10: 'Epyx Fastload',
    13: 'Final Cartridge I', 15: 'C64 Game System', 17: 'Dinamic', 18: 'Zaxxon / Super Zaxxon',
    19: 'Magic Desk', 20: 'Super Snapshot 5', 21: 'Comal-80', 28: 'Mikro Assembler',
    32: 'EasyFlash', 33: 'EasyFlash XBank', 36: 'Retro Replay', 43: 'Kingsoft Business BASIC',
    54: 'RGCD', 57: 'RGCD (Hucky)', 79: 'Magic Desk 2'}


C128_CRT_TYPES = {0: 'C128 function ROM', 4: 'Magic Desk 128'}   # VICE C128 CRT ids the C128 core knows


def fix_md128_banks(data):
    """Magic Desk 128 .crt: VICE reads its 16K CHIP packets in order and ignores their bank
    numbers, while the C128 core's loader files each chip under its bank number. Number
    the chips 0, 1, 2... so both agree. Returns the (possibly changed) file."""
    out, pos, n = bytearray(data), 0x40, 0
    while pos + 16 <= len(out) and out[pos:pos + 4] == b'CHIP':
        if int.from_bytes(out[pos + 12:pos + 14], 'big') != 0x8000 or \
                int.from_bytes(out[pos + 14:pos + 16], 'big') != 0x4000:
            raise ValueError('a Magic Desk 128 cartridge has 16K chips at $8000 only')
        out[pos + 10:pos + 12] = n.to_bytes(2, 'big')
        n += 1
        pos += int.from_bytes(out[pos + 4:pos + 8], 'big')
    if n > 64:
        raise ValueError(f'{n} banks; Magic Desk 128 has at most 64')
    return bytes(out)


def parse_crt(data):
    """Check a .crt file and describe it: name, hardware type, EXROM/GAME and its CHIP packets."""
    if len(data) < 0x40 or data[:16] not in (b'C64 CARTRIDGE   ', b'C128 CARTRIDGE  '):
        raise ValueError('not a .crt file (no "C64 CARTRIDGE" or "C128 CARTRIDGE" signature)')
    c128 = data[:4] == b'C128'
    hlen = int.from_bytes(data[0x10:0x14], 'big')
    hw = int.from_bytes(data[0x16:0x18], 'big')
    name = data[0x20:0x40].split(b'\0')[0].decode('latin-1').strip()
    chips, pos = [], max(hlen, 0x40)
    while pos + 16 <= len(data):
        if data[pos:pos + 4] != b'CHIP':
            raise ValueError(f'bad CHIP packet at offset {pos:#x}')
        plen = int.from_bytes(data[pos + 4:pos + 8], 'big')
        chips.append({'type': int.from_bytes(data[pos + 8:pos + 10], 'big'),
                      'bank': int.from_bytes(data[pos + 10:pos + 12], 'big'),
                      'load': int.from_bytes(data[pos + 12:pos + 14], 'big'),
                      'size': int.from_bytes(data[pos + 14:pos + 16], 'big')})
        if plen < 16:
            raise ValueError(f'bad CHIP packet length at offset {pos:#x}')
        pos += plen
    if not chips:
        raise ValueError('the .crt file has no CHIP packets')
    if hlen != 0x40:
        raise ValueError(f'header length {hlen:#x}; the core expects 0x40')
    hw_name = C128_CRT_TYPES.get(hw) if c128 else CRT_TYPES.get(hw)
    return {'name': name or '(no name)', 'hw': hw, 'hw_name': hw_name, 'c128': c128,
            'exrom': data[0x18], 'game': data[0x19], 'chips': chips,
            'rom': sum(c['size'] for c in chips)}


def download_present(ch):
    return ch.read_mem(DOWNLOAD + 0x0E, 2)[0] == 0x44


def download_state(ch):
    d = ch.read_mem(DOWNLOAD, 16)
    st = {'open': bool(d[0] & 1), 'cart': bool(d[0] & 2), 'index': d[1],
          'count': d[4] | d[5] << 8 | d[6] << 16, 'version': d[15]}
    if d[15] >= 2:
        st['roml'] = (d[8] | d[9] << 8) << 13       # SDRAM address of the live ROML / ROMH bank
        st['romh'] = (d[10] | d[11] << 8) << 13
    return st


def send_file(ch, index, data, progress=None):
    """Stream a file into the core's loader. The C64 is held in reset while a CRT
    is open and starts the cartridge when it is closed."""
    ch.write_mem(DOWNLOAD, bytes([index]))
    try:
        for i in range(0, len(data), 0x1000):
            ch.write_mem(DOWNLOAD_DATA, data[i:i + 0x1000])
            if progress:
                progress(min(i + 0x1000, len(data)))
    finally:
        ch.write_mem(DOWNLOAD + 1, b'\0')
    return download_state(ch)


def detach_cartridge(ch):
    ch.write_mem(DOWNLOAD + 2, b'\0')


# ================================================================= USB disk ===
def type_text(ch, text, c128=False, timeout=5.0):
    """Type any length of text: 10 characters at a time, each part after the
    KERNAL has taken the previous one from the keyboard buffer."""
    count = 0x00D0 if c128 else 0x00C6
    for i in range(0, len(text), 10):
        end = time.time() + timeout
        while ch.read_mem(count, 1)[0]:
            if time.time() > end:
                raise TimeoutError('the C64 is not reading the keyboard buffer')
            time.sleep(0.05)
        type_keys(ch, text[i:i + 10], c128)


def wait_load(ch, c128=False, timeout=300.0, poll=None):
    """After LOAD was typed: wait until BASIC is back at READY (the CPU first leaves the
    key loop while the drive works). Returns the seconds taken, or None on timeout."""
    ready = c128_at_ready if c128 else at_ready
    t0 = time.time()
    left = False
    while time.time() - t0 < timeout:
        r = ready(ch)
        if not r:
            left = True
        elif left or time.time() - t0 > 3:
            return time.time() - t0
        if poll:
            poll(time.time() - t0)
        time.sleep(0.5)
    return None
