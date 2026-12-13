"""Probe the Chameleon USB microcontroller for undocumented commands.

One command byte at a time: send [op, 0, 32 x 00], wait briefly for a reply,
then check nothing changed (firmware version, flash ID, first 32 bytes of each
of the 16 flash slots). Stops at the first change or if the chip stops answering.

Skips the documented commands, including 02 (flash write) and 03 (sector erase).
Run only with a full flash backup made first (chaco.py readimage).
See docs/USB-MICROCONTROLLER.md for what this found on firmware 10h.

usage: python probe_usbchip.py [first_op] [last_op] [log file]
"""
import sys, time, json
sys.path.insert(0, __import__("os").path.dirname(__import__("os").path.abspath(__file__)))
import chaco

DOCUMENTED = {0x00, 0x01, 0x02, 0x03, 0x04, 0x06, 0x07, 0x08, 0x13,
              0x90, 0x92, 0x93, 0x9F, 0xB0, 0xB1, 0xF0, 0xF1}

first = int(sys.argv[1], 0) if len(sys.argv) > 1 else 0x00
last = int(sys.argv[2], 0) if len(sys.argv) > 2 else 0xFF
logname = sys.argv[3] if len(sys.argv) > 3 else 'probe_log.jsonl'


def snapshot(ch):
    fw, sd = ch.version()
    ch.fpga_reset(force=True)
    mfr, dev = ch.flash_id()
    heads = []
    for slot in range(16):
        ch.send(0xB0, 0, (slot << 20).to_bytes(4, 'little'))
        heads.append(ch.xfer(0x01, timeout_ms=500)[2:34].hex())
    return {'fw': fw, 'flash_id': [mfr, dev], 'slot_heads': heads}


def main():
    ch = chaco.Chameleon()
    base = snapshot(ch)
    print('baseline: fw %02x, flash id %02x %02x' % (base['fw'], *base['flash_id']))
    log = open(logname, 'a')
    log.write(json.dumps({'baseline': base, 'time': time.ctime()}) + '\n')
    for op in range(first, last + 1):
        if op in DOCUMENTED:
            continue
        ch._drain()
        ch.send(op, 0, b'')
        t0 = time.time()
        try:
            r = bytes(ch.dev.read(64, 300))
        except Exception as e:
            r = b''
        dt = time.time() - t0
        reply = r[:34].hex(' ') if r else None
        # anything else queued (multi-packet replies)?
        extra = []
        for _ in range(4):
            x = bytes(ch.dev.read(64, 100))
            if not x:
                break
            extra.append(x[:34].hex(' '))
        try:
            now = snapshot(ch)
            ok = (now == base)
        except Exception as e:
            now, ok = {'error': str(e)}, False
        rec = {'op': '%02x' % op, 'reply': reply, 'extra': extra, 'ms': round(dt * 1000), 'ok': ok}
        if not ok:
            rec['after'] = now
        log.write(json.dumps(rec) + '\n')
        log.flush()
        print('%02x  %s%s' % (op, reply if reply else '-- no reply --',
                              ('  +%d more' % len(extra)) if extra else ''))
        if not ok:
            print('STOP: state changed after %02x' % op)
            print(json.dumps(now, indent=1))
            return 1
    print('done, no state changes')
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except chaco.ChacoError as e:
        print('STOP: chip error:', e)
        sys.exit(2)
