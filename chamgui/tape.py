"""Tape images: .t64 containers and .tap recordings in the standard KERNAL format.

Both classes offer the same small interface as c64.DiskImage, so the C64 tab's
directory window can list them: kind, data, disk_name(), directory() and
read_file(entry) (which returns a PRG: load address first).

A .tap file is a recording of the tape signal (pulse lengths). Only the
KERNAL's own format is decoded. Most commercial tapes load a short KERNAL file
that then reads the rest with its own turbo format; such a tape is refused with
TurboTape instead of guessing.
"""
import struct

from .c64 import petscii_to_text

T64_SIGS = (b'C64 tape image file', b'C64S tape image file', b'C64S tape file')
TAP_SIG = b'C64-TAPE-RAW'


class TurboTape(ValueError):
    """The .tap holds data in a format other than the KERNAL's (a turbo loader)."""


def is_tape(name):
    return name.lower().endswith(('.t64', '.tap'))


def open_tape(data, name=''):
    if name.lower().endswith('.tap') or data[:12] == TAP_SIG:
        return TapImage(data, name)
    return T64Image(data, name)


# ======================================================================== .t64 ===
class T64Image:
    kind = 't64'
    mountable = False

    def __init__(self, data, name=''):
        self.data, self.name = data, name
        if len(data) < 64 or not any(data.startswith(s) for s in T64_SIGS) and b'tape' not in data[:32].lower():
            raise ValueError(f'{name or "file"}: not a .t64 tape image (no "C64 tape image file" signature)')
        self.max_entries = struct.unpack_from('<H', data, 0x22)[0]
        self.tape_name = petscii_to_text(data[0x28:0x40].rstrip(b'\x00 \xa0'))
        self._entries = self._read_entries()

    def _read_entries(self):
        d, n = self.data, len(self.data)
        slots = max(self.max_entries, 1)
        raw = []
        for i in range(min(slots, (n - 0x40) // 32, 1000)):
            e = d[0x40 + i * 32:0x60 + i * 32]
            if e[0] == 0:
                continue                    # free entry
            start, end = struct.unpack_from('<HH', e, 2)
            off = struct.unpack_from('<I', e, 8)[0]
            if off >= n:
                continue
            raw.append((off, start, end, e))
        offsets = sorted({r[0] for r in raw})
        out = []
        for off, start, end, e in raw:
            nxt = next((o for o in offsets if o > off), n)
            avail = nxt - off
            size = end - start
            if size <= 0 or size > avail:
                size = avail                # common tool bug: end address wrong (often $C3C6)
            name = e[16:32].rstrip(b'\x20\xa0\x00')
            ctype = e[1] & 7
            out.append({'name': petscii_to_text(name), 'raw': name,
                        'type': 'PRG' if ctype in (0, 1, 2) or e[0] == 1 else 'SEQ',
                        'closed': True, 'locked': False, 'blocks': (size + 253) // 254,
                        'load': start, 'offset': off, 'size': size})
        return out

    def disk_name(self):
        return self.tape_name, 'T64'

    def summary(self):
        return f'T64, {len(self._entries)} file' + ('' if len(self._entries) == 1 else 's')

    def directory(self):
        return list(self._entries)

    def read_file(self, entry):
        body = self.data[entry['offset']:entry['offset'] + entry['size']]
        return struct.pack('<H', entry['load']) + body


# ======================================================================== .tap ===
# Standard KERNAL pulse lengths are about 0x30, 0x42 and 0x56 (units of 8 cycles);
# they are classified relative to the short pulses of the nearest leader, since
# tapes run at slightly different speeds.
NOMINAL_SHORT = 0x30 * 8
S, M, L, X = 0, 1, 2, 3


def tap_pulses(data):
    """Pulse lengths in cycles. A long pause is one entry above 0x100*8."""
    if data[:12] != TAP_SIG:
        raise ValueError('not a .tap file (no C64-TAPE-RAW signature)')
    ver = data[12]
    size = struct.unpack_from('<I', data, 16)[0]
    body = data[20:20 + size] if size else data[20:]
    out, i, n = [], 0, len(body)
    while i < n:
        b = body[i]
        i += 1
        if b:
            out.append(b * 8)
        elif ver >= 1:
            out.append(body[i] | body[i + 1] << 8 | body[i + 2] << 16 if i + 2 < n else 0x10000)
            i += 3
        else:
            out.append(0x10000)
    return out


def _classify(pulses):
    """S/M/L/X per pulse, using the length of the most recent leader as the base."""
    base = NOMINAL_SHORT
    cls = bytearray(len(pulses))
    run_start, run_sum = 0, 0
    for i, p in enumerate(pulses):
        # track runs of near-equal short pulses (leaders) to adapt the base
        near = i == run_start or abs(p - run_sum / (i - run_start)) < 0.12 * p
        if 0.7 * NOMINAL_SHORT < p < 1.3 * NOMINAL_SHORT and near:
            run_sum += p
            if i - run_start + 1 >= 64:
                base = run_sum / (i - run_start + 1)
        else:
            run_start, run_sum = i + 1, 0
        if p < 0.6 * base or p > 2.3 * base:
            cls[i] = X
        elif p < 1.19 * base:
            cls[i] = S
        elif p < 1.58 * base:
            cls[i] = M
        else:
            cls[i] = L
    return cls


def _bits(cls, i):
    """Read one KERNAL byte (8 data bits + check bit) starting after its L M marker."""
    v, par = 0, 1
    for b in range(9):
        a, c = cls[i + 2 * b], cls[i + 2 * b + 1]
        if (a, c) == (S, M):
            bit = 0
        elif (a, c) == (M, S):
            bit = 1
        else:
            return None
        if b < 8:
            v |= bit << b
            par ^= bit
        elif bit != par:
            return None
    return v


def _blocks(cls):
    """Runs of KERNAL bytes: list of (first pulse, end pulse, bytes)."""
    out, i, n = [], 0, len(cls) - 20
    while i < n:
        if cls[i] == L and cls[i + 1] == M:
            start, buf, j = i, bytearray(), i
            while j < len(cls) - 20 and cls[j] == L and cls[j + 1] == M:
                v = _bits(cls, j + 2)
                if v is None:
                    break
                buf.append(v)
                j += 20
            if len(buf) >= 10:
                if j + 1 < len(cls) and cls[j] == L and cls[j + 1] == S:
                    j += 2                  # end-of-data marker
                out.append((start, j, bytes(buf)))
                i = j
                continue
        i += 1
    return out


class TapImage:
    kind = 'tap'
    mountable = False

    def __init__(self, data, name=''):
        self.data, self.name = data, name
        pulses = tap_pulses(data)
        cls = _classify(pulses)
        used = bytearray(len(pulses))
        records = []
        for start, end, buf in _blocks(cls):
            for k in range(start, end):
                used[k] = 1
            first = buf[0] & 0x7F
            if not (0x01 <= first <= 0x09) or buf[:9] != bytes(range(buf[0], buf[0] - 9, -1)):
                continue
            payload, chk = buf[9:-1], buf[-1]
            x = 0
            for b in payload:
                x ^= b
            records.append({'copy': 1 if buf[0] & 0x80 else 2, 'data': payload, 'ok': x == chk, 'pos': start})
        # leaders, gaps and trailers: runs of short pulses, and pauses
        k, n = 0, len(cls)
        while k < n:
            if cls[k] == S:
                j = k
                while j < n and cls[j] == S:
                    j += 1
                if j - k >= 16:
                    for q in range(k, j):
                        used[q] = 1
                k = j
            else:
                if pulses[k] > 0x100 * 8:
                    used[k] = 1
                k += 1
        self.pulses = len(pulses)
        self.files = self._files(records)
        for f in self.files:
            f['format'] = 'KERNAL'
        tt = turbotape_files(pulses, used)
        if tt:
            self.files = sorted(self.files + tt, key=lambda f: f['pos'])
        self.foreign = len(used) - sum(used)
        if self.foreign > 2000:
            found = ', '.join(f'"{f["name"]}"' for f in self.files) or 'none'
            raise TurboTape(
                f'{name or "This tape"}: {self.foreign} of {self.pulses} pulses are not in the standard KERNAL '
                f'tape format or Turbo Tape 250, so the tape uses another turbo loader '
                f'(standard files found: {found}). '
                'It cannot be converted to PRG files.')
        if not self.files:
            raise TurboTape(f'{name or "This tape"}: no files in the KERNAL tape format or Turbo Tape 250 were found '
                            '(a turbo tape, or a damaged recording). It cannot be converted to PRG files.')

    @staticmethod
    def _files(records):
        """Pair each header with its data block; use the copy with a good checksum."""
        files, k = [], 0
        while k < len(records):
            r = records[k]
            hdr = r['data']
            if len(hdr) == 192 and hdr[0] in (1, 3, 4, 5):
                # both copies of the header come first, then both copies of the data
                hdrs = [r]
                k += 1
                while k < len(records) and records[k]['data'][:21] == hdr[:21] and len(records[k]['data']) == 192:
                    hdrs.append(records[k])
                    k += 1
                good_hdr = next((h for h in hdrs if h['ok']), hdrs[0])['data']
                typ = good_hdr[0]
                start, end = struct.unpack_from('<HH', good_hdr, 1)
                raw = good_hdr[5:21].rstrip(b'\x20\xa0')
                entry = {'name': petscii_to_text(raw), 'raw': raw, 'closed': True, 'locked': False,
                         'load': start, 'htype': typ, 'pos': r['pos']}
                if typ == 5:
                    continue                # end-of-tape marker (loaders also put one mid-tape)
                if typ in (1, 3):
                    copies = []
                    while k < len(records) and len(records[k]['data']) != 192:
                        copies.append(records[k])
                        k += 1
                    size = (end - start) & 0xFFFF
                    good = next((c for c in copies if c['ok'] and len(c['data']) == size), None)
                    if good is None:
                        good = next((c for c in copies if len(c['data']) == size), None)
                    entry.update(type='PRG', body=good['data'] if good else b'', ok=bool(good and good['ok']),
                                 blocks=(size + 253) // 254)
                    if not good:
                        entry['type'], entry['error'] = 'PRG?', 'data block missing'
                    elif not entry['ok']:
                        entry['error'] = 'checksum error in both copies'
                else:
                    # sequential file: data comes in 192-byte blocks of type 2
                    body = bytearray()
                    while k < len(records) and len(records[k]['data']) == 192 and records[k]['data'][0] == 2:
                        if records[k]['copy'] == 1 or not body:
                            body += records[k]['data'][1:]
                        k += 1
                    entry.update(type='SEQ', body=bytes(body), ok=True, blocks=(len(body) + 253) // 254)
                files.append(entry)
            else:
                k += 1
        return files

    def disk_name(self):
        return (self.name.rsplit('.', 1)[0] if self.name else 'TAPE'), 'TAP'

    def summary(self):
        fmts = ' + '.join(sorted({f['format'] for f in self.files}))
        return f'TAP, {len(self.files)} file' + ('' if len(self.files) == 1 else 's') + f' ({fmts})'

    def directory(self):
        return list(self.files)

    def read_file(self, entry):
        if entry.get('error') and not entry.get('body'):
            raise ValueError(entry['error'])
        if entry['type'] == 'SEQ':
            return entry['body']
        if entry.get('error'):
            raise ValueError(entry['error'])
        return struct.pack('<H', entry['load']) + entry['body']


# ================================================================ Turbo Tape ===
# Turbo Tape 250 (and Turbo Tape 64 Fast with shorter pulses), as TAPClean / Final
# TAP decode it: bits MSb first, a pulse below the threshold is 0; pilot bytes $02,
# sync $09..$01, then an ID byte. Header (ID 1 = BASIC, 2 = binary): start and end
# address, one byte, 16-byte name, padded with $20, no checksum. Data (ID 0): the
# bytes from start to end and an XOR check byte. A file is only accepted when its
# check byte matches.
TT_FORMATS = (('Turbo Tape 250', 0x20, 0x10, 0x34), ('Turbo Tape 64 Fast', 0x0E, 0x07, 0x18))
TT_SYNC = ''.join(f'{v:08b}' for v in range(9, 0, -1))


def _tt_blocks(pulses, thr, lo, hi):
    import re
    bits = ''.join('0' if lo * 8 <= p < thr * 8 else '1' if thr * 8 <= p < hi * 8 else 'x' for p in pulses)
    out = []
    for m in re.finditer('(?:00000010){50,}' + TT_SYNC, bits):
        i = m.end()
        buf = bytearray()
        while i + 8 <= len(bits):
            chunk = bits[i:i + 8]
            if 'x' in chunk:
                break
            buf.append(int(chunk, 2))
            i += 8
        end = bits.find('x', i)
        out.append((m.start(), end if end >= 0 else len(bits), bytes(buf)))
    return out


def turbotape_files(pulses, used):
    """Turbo Tape files: list of directory entries; marks the pulses they use."""
    files = []
    for fmt, thr, lo, hi in TT_FORMATS:
        blocks = _tt_blocks(pulses, thr, lo, hi)
        k = 0
        while k < len(blocks):
            pos, end, buf = blocks[k]
            if len(buf) >= 22 and buf[0] in (1, 2) and k + 1 < len(blocks) and blocks[k + 1][2][:1] == b'\x00':
                start, stop = struct.unpack_from('<HH', buf, 1)
                data = blocks[k + 1][2]
                body = None
                for size in ((stop - start) & 0xFFFF, (stop - start + 1) & 0xFFFF):
                    if size and len(data) >= size + 2:
                        x = 0
                        for b in data[1:1 + size]:
                            x ^= b
                        if x == data[1 + size]:
                            body = data[1:1 + size]
                            break
                if body is not None:
                    raw = buf[6:22].rstrip(b'\x20\xa0')
                    files.append({'name': petscii_to_text(raw), 'raw': raw, 'closed': True, 'locked': False,
                                  'load': start, 'type': 'PRG', 'body': bytes(body), 'ok': True,
                                  'blocks': (len(body) + 253) // 254, 'pos': pos, 'format': fmt})
                    for a, b in ((pos, end), (blocks[k + 1][0], blocks[k + 1][1])):
                        for q in range(a, b):
                            used[q] = 1
                    k += 2
                    continue
            k += 1
    return files


# ================================================================ tap encoder ===
def kernal_tap(files):
    """Build a .tap in the KERNAL format from [(name, load, body)]; for tests."""
    out = bytearray()

    def pulse(c):
        out.append({S: 0x30, M: 0x42, L: 0x56}[c])

    def byte(v):
        pulse(L)
        pulse(M)
        par = 1
        for b in range(8):
            bit = v >> b & 1
            par ^= bit
            (pulse(M), pulse(S)) if bit else (pulse(S), pulse(M))
        (pulse(M), pulse(S)) if par else (pulse(S), pulse(M))

    def block(payload, leader):
        for _ in range(leader):
            pulse(S)
        for copy in (0x80, 0x00):
            for c in range(9, 0, -1):
                byte(c | copy)
            x = 0
            for b in payload:
                byte(b)
                x ^= b
            byte(x)
            pulse(L)
            pulse(S)
            for _ in range(60 if copy else 300):
                pulse(S)
    for name, load, body in files:
        hdr = bytearray(b'\x20' * 192)
        hdr[0] = 1 if load == 0x0801 else 3
        struct.pack_into('<HH', hdr, 1, load, (load + len(body)) & 0xFFFF)
        hdr[5:5 + len(name[:16])] = name[:16]
        block(bytes(hdr), 0x6A00 // 4)
        out.extend(b'\x00' + (200000).to_bytes(3, 'little'))
        block(body, 0x1500 // 4)
        out.extend(b'\x00' + (200000).to_bytes(3, 'little'))
    return TAP_SIG + bytes([1, 0, 0, 0]) + struct.pack('<I', len(out)) + bytes(out)
