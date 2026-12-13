"""Measure the 9Eh core-to-PC channel of the Chameleon USB chip.

Needs a test core with the chameleon_usb tx patch (hdl/chameleon_usb-tx.patch)
and a counter generator: the core sends an incrementing byte every
rate*1024 clocks of 100 MHz while the byte written to 0x7F000000 is not 0.
See docs/USB-MICROCONTROLLER.md, sections 7 and 8.
"""
import sys, time
sys.path.insert(0, __import__("os").path.dirname(__import__("os").path.abspath(__file__)))
import chaco

ch = chaco.Chameleon()


def poll():
    ch._drain()
    ch.send(0x9E)
    r = bytes(ch.dev.read(64, 300))
    if len(r) < 34:
        return None
    return r[2:2 + r[1]] if r[0] == 0x80 else ('odd', r[:34].hex(' '))


def set_rate(r):
    ch.write_mem(0x7F000000, bytes([r]))
    return ch.read_mem(0x7F000000, 1)[0]


def check(seq):
    gaps = sum(1 for a, b in zip(seq, seq[1:]) if (a + 1) & 0xFF != b)
    return gaps


print('guest path ok? debug window:', ch.read_mem(0x40000000, 8).hex(' '))
print('rate readback (expect 0):', set_rate(0))
while poll():
    pass

# A: buffer depth - let bytes pile up without polling, then drain
print('rate readback (expect 200):', set_rate(200))      # ~488 bytes/s
time.sleep(1.0)
set_rate(0)
got, sizes = [], []
for _ in range(100):
    p = poll()
    if not p:
        break
    if isinstance(p, tuple):
        print('odd reply', p); break
    got += p; sizes.append(len(p))
print('A: after ~1 s (~490 bytes sent): %d bytes back in %d polls, sizes %s, gaps %d'
      % (len(got), len(sizes), sizes[:12], check(got)))
print('   first/last:', bytes(got[:8]).hex(' '), '...', bytes(got[-8:]).hex(' '))

# B: steady polling at several rates
for rate in (200, 50, 10, 2):
    while poll():
        pass
    set_rate(rate)
    got, n, t0 = [], 0, time.time()
    while time.time() - t0 < 3.0:
        p = poll(); n += 1
        if p and not isinstance(p, tuple):
            got += p
    set_rate(0)
    sent = 3.0 * 100e6 / (rate * 1024)
    print('B: rate %3d (~%6.0f B/s sent): %6.0f B/s received, %d polls (%.0f/s), gaps %d'
          % (rate, sent / 3.0, len(got) / 3.0, n, n / 3.0, check(got)))

set_rate(0)
print('after test, memory read still ok:', ch.read_mem(0x40000000, 8).hex(' '))
ch.close()
