"""ByteBoozer 1.x cruncher in Python.

A port of HCL / Booze Design's ByteBoozer PC cruncher (CSDb release 33093,
cruncher.c 2006) producing the same stream format, so it is unpacked by the
original 6502 decruncher (decruncher.src, May 2003) and by the original
self-extracting stub attached with `-d`.

Differences from the C source, none of which change the stream format:
- A literal run whose length is a non-zero multiple of 255 hung the C version
  (`len = plainLen % 255` stays 0). Such chunks are emitted as 255 bytes,
  which is what the decruncher expects (a 255-byte literal is followed by a
  flag bit, see the "extra copy-bit" in flush()).
- The match search uses a position index instead of a linear scan. It returns
  the same match as the C scan: the longest (max 255), and among equal
  lengths the nearest offset.

Usage:
    python tools/byteboozer.py in.prg                 -> in.prg.bb (raw stream)
    python tools/byteboozer.py -d 0810 in.prg out.prg -> self-extracting PRG
"""
from bisect import bisect_left
import sys

MAX_OFFS = 0x129F         # 12-bit offset limit
MAX_OFFS_SHORT = 0x054F   # 10-bit offset limit (length-2 matches)
OFFS_TAB = (5, 2, 2, 3)
OFFS_TAB_SHORT = (4, 2, 2, 2)
MEM_SIZE = 0x10000

# Original self-extracting stub, loaded at $0801 ("SYS2061"). Bytes $1E/$1F
# (pack start), $23/$24 (transfer start) and $DC/$DD (jump address) are
# patched per file. It moves the packed data to the top of memory, decrunches
# with $01=$34 to the original load address, then sets $01=$37, CLI, JMP.
DECR = bytes.fromhex(
    '0B0800009E3230363100000078A9348501A23BBD1F089506CA10F84C08000000'
    'A0FFB900009900FF88D0F7B10B910EC60FC60CA50CC908B0E7B95B08993403C8'
    'D0F7A002B1069903008810F818A903650685069002E6074C340320B80308A901'
    '20B803900620B8032A10F528B0188502A000B1069104C8C402D0F7A20220DD03'
    'C8F0D738B0D76900F04C8502C903A900850885092A20B8032A20B8032AAABCEC'
    '0320B8032608260988D0F68ACA2903F008E608D0E9E609D0E538A504E5088508'
    'A505E5098509B1089104C8C402D0F7A20020DD033084A9378501584C00000603'
    'D020489848A000B106E606D002E607382A8503A905E6018D20D08C20D0C60168'
    'A868601898750495049002F605CACA10F2600402020205020203')
assert len(DECR) == 0x11A, hex(len(DECR))


class _Bits:
    """Output buffer filled downwards from the top, as in cruncher.c."""

    def __init__(self):
        self.obuf = bytearray(MEM_SIZE)
        self.put = MEM_SIZE - 1
        self.cur = 0
        self.cnt = 8

    def _room(self, n):
        if self.put < n:
            raise ValueError('ByteBoozer: packed file too large')

    def out(self, b):
        self.cur = (self.cur >> 1) | ((b & 1) << 7)
        self.cnt -= 1
        if self.cnt == 0:
            self._room(1)
            self.obuf[self.put] = self.cur
            self.put -= 1
            self.cnt = 8
            self.cur = 0

    def out_len(self, b):
        if b < 0x80:
            self.out(0)
        while b > 1:
            self.out(b & 1)
            self.out(1)
            b >>= 1


def _crunch_stream(src):
    """Crunch `src` (no load address). Returns (first_byte, packed bytes)."""
    n = len(src)
    rev = bytes(reversed(src))         # rev[n-1-i] == src[i]
    bits = _Bits()
    # Pair index: key (src[p], src[p-1]) -> ascending positions p >= 1.
    index = {}
    for p in range(1, n):
        index.setdefault((src[p] << 8) | src[p - 1], []).append(p)

    def common(a, b, limit):
        """Length of the common prefix of rev[a:] and rev[b:], up to limit."""
        k = 0
        while k < limit:
            s = min(16, limit - k)
            if rev[a + k:a + k + s] == rev[b + k:b + k + s]:
                k += s
                continue
            while rev[a + k] == rev[b + k]:
                k += 1
            return k
        return k

    def scan(get):
        if get < 2:
            return None
        cands = index.get((src[get] << 8) | src[get - 1])
        if not cands:
            return None
        lo_scn = max(1, get - MAX_OFFS)
        i = bisect_left(cands, get) - 1      # largest candidate < get
        best_len = best_off = 0
        while i >= 0:
            scn = cands[i]
            if scn < lo_scn or scn + 1 <= best_len:
                break
            i -= 1
            # Comparisons run for len = 2 .. min(254, scn): ibuf[scn-len]
            # against ibuf[get-len].
            limit = min(254, scn) - 1
            if best_len >= 2:
                k = best_len
                if k > min(254, scn) or src[scn - k] != src[get - k]:
                    continue
            ln = 2 + common(n - 1 - scn + 2, n - 1 - get + 2, limit)
            if ln > best_len:
                best_len, best_off = ln, get - scn
                if best_len == 255:
                    break
        if best_len > 2 or (best_len == 2 and best_off <= MAX_OFFS_SHORT):
            return best_len, best_off
        return None

    state = {'copy_flag': 1, 'plain': 0}

    def out_copy_flag():
        if state['copy_flag']:
            bits.out(1)
            state['copy_flag'] = 0

    def flush(get):
        plain = state['plain']
        if plain == 0:
            out_copy_flag()
            return
        if plain % 255 == 0:
            out_copy_flag()
        while plain > 0:
            ln = plain % 255 or 255
            bits._room(ln)
            for i in range(ln):
                bits.obuf[bits.put - i] = src[get + plain - i]
            plain -= ln
            bits.put -= ln
            bits.out_len(ln)
            bits.out(0)
        state['plain'] = 0

    def copy(ln, off):
        state['copy_flag'] = 1
        tab = OFFS_TAB_SHORT if ln == 2 else OFFS_TAB
        i = 0
        while i < 4:
            for _ in range(tab[i]):
                bits.out(off & 1)
                off >>= 1
            if off == 0:
                break
            off -= 1
            i += 1
        bits.out(i & 1)
        bits.out((i >> 1) & 1)
        bits.out_len(ln - 1)

    bits.out_len(0xFF)          # end of file
    get = n - 1
    while get >= 0:
        m = scan(get)
        if m:
            flush(get)
            copy(*m)
            get -= m[0]
        else:
            state['plain'] += 1
            get -= 1
    flush(get)
    first = bits.cur | (1 << (bits.cnt - 1))
    return first, bytes(bits.obuf[bits.put + 1:])


def crunch(prg, start=None):
    """Crunch a PRG (2-byte load address + data).

    start=None: raw .bb file, as `BB file`.
    start=addr: self-extracting PRG at $0801 jumping to addr, as `BB -d`.
    """
    first, packed = _crunch_stream(prg[2:])
    stream = bytes([first, prg[0], prg[1]]) + packed
    plen = len(packed)
    if start is None:
        pack_start = 0xFFFA - (plen + 3)
        return bytes([pack_start & 0xFF, pack_start >> 8]) + stream
    pack_start = 0xFFFD - plen
    trns_start = 0x081E + plen
    if pack_start < 0x0801 + len(DECR) + len(stream):
        raise ValueError('ByteBoozer: packed file too large to self-extract')
    d = bytearray(DECR)
    d[0x1E], d[0x1F] = pack_start & 0xFF, pack_start >> 8
    d[0x23], d[0x24] = trns_start & 0xFF, trns_start >> 8
    d[0xDC], d[0xDD] = start & 0xFF, start >> 8
    return b'\x01\x08' + bytes(d) + stream


def decrunch(stream):
    """Reference decruncher following decruncher.src, for tests.

    stream: the 3-byte header + packed data (a .bb file without its load
    address). Returns (load address, data). Also checks that unpacking in
    place below the stream, as the self-extractor does, never writes over
    input it has not read yet."""
    base = MEM_SIZE - len(stream) if len(stream) <= 0xF7FC else 0
    cur = stream[0]
    put = load = stream[1] | stream[2] << 8
    get = 3
    out = bytearray()

    def bit():
        nonlocal cur, get
        c = cur << 1
        if c & 0xFF:
            cur = c & 0xFF
            return c >> 8
        v = (stream[get] << 1) | 1
        get += 1
        cur = v & 0xFF
        return v >> 8

    def length():
        a = 1
        while bit():
            a = (a << 1) | bit()
            if a & 0x80:
                break
        return a

    def check():
        # Output end must stay below the next unread stream byte.
        if load + len(out) > base + get:
            raise ValueError('in-place unpack overwrites unread data')

    flag = bit()
    while True:
        a = length()
        if not flag:
            out += stream[get:get + a]
            get += a
            check()
            flag = bit() if a == 255 else 1
            continue
        a = (a + 1) & 0xFF
        if a == 0:
            break
        x = (4 if a >= 3 else 0) | bit() << 1
        x |= bit()
        cps = 0
        while True:
            for _ in range((4, 2, 2, 2, 5, 2, 2, 3)[x]):
                cps = (cps << 1) | bit()
            if x & 3 == 0:
                break
            x -= 1
            cps += 1
        src = len(out) - cps
        for i in range(a):
            out.append(out[src + i])
        check()
        flag = bit()
    return load, bytes(out)


def main(argv):
    if len(argv) == 2:
        src = open(argv[1], 'rb').read()
        open(argv[1] + '.bb', 'wb').write(crunch(src))
        print('ByteBoozer: "%s" -> "%s.bb"' % (argv[1], argv[1]))
        return 0
    if len(argv) in (4, 5) and argv[1] == '-d' and len(argv[2]) == 4:
        src = open(argv[3], 'rb').read()
        out = argv[4] if len(argv) == 5 else argv[3] + '.bb'
        open(out, 'wb').write(crunch(src, int(argv[2], 16)))
        print('ByteBoozer: "%s" -> "%s"' % (argv[3], out))
        return 0
    print('Usage: byteboozer.py [-d 0c00] <filename> [output]')
    return 1


if __name__ == '__main__':
    sys.exit(main(sys.argv))
