"""Check the Python ByteBoozer against the original 6502 decruncher.

Each case is crunched with a self-extractor attached, then the original stub
runs in py65 from SYS 2061 until it jumps to the start address. Writes to
$D000-$DFFF go to I/O while $01 maps it in, as on a C64, so the stub's border
flashing cannot corrupt packed data stored under I/O. The unpacked memory must
equal the input byte for byte. The raw .bb stream is also checked with the
Python reference decruncher.

Usage: python check_byteboozer.py [extra.prg ...]
Extra PRGs are crunched with start address $0810 (only the unpack is run).
"""
from pathlib import Path
import random
import sys
import time

from py65.devices.mpu6502 import MPU

sys.path.insert(0, str(Path(__file__).resolve().parent))
from byteboozer import crunch, decrunch  # noqa: E402

START = 0x0810


class C64Memory:
    def __init__(self):
        self.ram = bytearray(0x10000)
        self.ram[1] = 0x37

    def _io(self, a):
        return 0xD000 <= a <= 0xDFFF and (self.ram[1] & 3) != 0 and (self.ram[1] & 4)

    def __getitem__(self, a):
        if isinstance(a, slice):
            return [self[i] for i in range(*a.indices(0x10000))]
        return 0 if self._io(a) else self.ram[a]

    def __setitem__(self, a, v):
        if isinstance(a, slice):
            for i, x in zip(range(*a.indices(0x10000)), v):
                self[i] = x
            return
        if not self._io(a):
            self.ram[a] = v & 0xFF

    def __len__(self):
        return 0x10000


def run_stub(prg, limit=400_000_000):
    mem = C64Memory()
    mem.ram[0x0801:0x0801 + len(prg) - 2] = prg[2:]
    cpu = MPU(memory=mem)
    cpu.pc = 0x080D           # SYS 2061
    cpu.sp = 0xF6
    prev = cpu.pc
    # Stop at the stub's final JMP to START (its own code also passes $0810).
    while not (cpu.pc == START and mem.ram[prev] == 0x4C and prev >= 0x0334):
        prev = cpu.pc
        cpu.step()
        if cpu.processorCycles > limit:
            raise RuntimeError('stub did not finish')
    return mem, cpu


def check(name, prg):
    packed = crunch(prg, START)
    load, data = decrunch(crunch(prg)[2:])
    assert load == prg[0] | prg[1] << 8 and data == prg[2:], name + ': reference'
    mem, cpu = run_stub(packed)
    base = prg[0] | prg[1] << 8
    got = bytes(mem.ram[base:base + len(prg) - 2])
    assert got == prg[2:], name + ': 6502 unpack differs at $%04x' % (
        base + next(i for i, (a, b) in enumerate(zip(got, prg[2:])) if a != b))
    assert mem.ram[1] == 0x37 and not cpu.p & 4, name + ': exit state'
    return len(prg), len(packed), cpu.processorCycles


def main():
    rnd = random.Random(1)
    text = b'TURBO CHAMELEON 64 BYTEBOOZER ' * 200
    cases = [
        ('one byte', b'\x00\x10' + b'\x41'),
        ('two bytes', b'\x00\x10' + b'\x41\x42'),
        ('three equal', b'\x00\x10' + b'\x55' * 3),
        ('zeros 40k', b'\x00\x10' + bytes(40000)),
        ('random 3k', b'\x00\x10' + bytes(rnd.randrange(256) for _ in range(3000))),
        ('random 255', b'\x00\x10' + bytes(rnd.randrange(256) for _ in range(255))),
        ('random 510', b'\x00\x10' + bytes(rnd.randrange(256) for _ in range(510))),
        ('text', b'\x00\x10' + text),
        ('mixed', b'\x00\x10' + text[:999] + bytes(rnd.randrange(256) for _ in range(765))
         + bytes(300) + text[:500]),
    ]
    for a in sys.argv[1:]:
        cases.append((Path(a).name, Path(a).read_bytes()))
    for name, prg in cases:
        t = time.time()
        size, packed, cycles = check(name, prg)
        print('%-20s %6d -> %6d bytes (%5.1f%%), unpack %.2f s at 1 MHz, pack %.1f s'
              % (name, size, packed, 100 * packed / size, cycles / 985248, time.time() - t))
    print('all ByteBoozer checks passed')


if __name__ == '__main__':
    main()
