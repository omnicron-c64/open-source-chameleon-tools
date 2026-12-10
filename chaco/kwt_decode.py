#!/usr/bin/env python3
"""Decode the Kawari 1.20 validation bench result buffer ($C000-$C7FF, 2048 bytes).

Usage:
  python kwt_decode.py results.bin [--manifest manifest.json] [--all | --no-skips] [--json]

The buffer layout and decode logic follow the Kawari validation bench's own
VICE decoder and its "Native result format" notes. Without a manifest the decoder
still works but shows case IDs only (no names, no feature gate) and decodes
the number of records given by header byte 15.
"""
import argparse
import json
import sys
from pathlib import Path

STATUS = {0: 'NOT RUN', 1: 'PASS', 2: 'FAIL', 3: 'SKIP', 4: 'TIMEOUT'}
STATE = {0: 'running/never finished', 1: 'complete', 2: 'Kawari not detected (unsupported)', 3: 'timeout'}
# 0-based CAP bits from hdl/common.vh (REGISTERS.md numbers them from 1)
CAP_LO = {0x80: 'hires', 0x08: 'config RGB', 0x10: 'config luma/phase/amp'}
CAP_HI = {0x01: 'coproc'}


def decode(raw, manifest=None):
    if len(raw) != 2048:
        raise ValueError(f'expected 2048 bytes, got {len(raw)}')
    if raw[:4] != b'KWT\x01':
        raise ValueError(f'bad signature {raw[:4].hex(" ")} (want 4b 57 54 01): '
                         'wrong address, buffer cleared by reset, or bench never started')
    cases_meta = manifest['cases'] if manifest else None
    count = len(cases_meta) if cases_meta else raw[15]
    cases = []
    for i in range(count):
        r = raw[32 + 8 * i:40 + 8 * i]
        meta = dict(cases_meta[i]) if cases_meta else {'id': r[0], 'name': '', 'feature': '', 'gate': None}
        cases.append(dict(meta, status=STATUS.get(r[1], f'INVALID({r[1]})'), record_id=r[0],
                          expected=r[2], actual=r[3],
                          address=int.from_bytes(r[4:6], 'little'),
                          index=int.from_bytes(r[6:8], 'little')))
    complete = (raw[4] == 1 and raw[15] == len(cases) and
                all(c['record_id'] == c['id'] and c['status'] in ('PASS', 'FAIL', 'SKIP') for c in cases))
    return {'state': raw[4], 'complete': complete, 'passed': raw[5], 'failed': raw[6],
            'skipped': raw[7], 'completed_cases': raw[15], 'current_case': raw[14],
            'firmware': f'{raw[8]}.{raw[9]}', 'capabilities': [raw[10], raw[11]],
            'chip_model': raw[12], 'lock_status': raw[13], 'cases': cases,
            'manifest': bool(manifest)}


def caps(lo, hi):
    names = [n for b, n in CAP_LO.items() if lo & b] + [n for b, n in CAP_HI.items() if hi & b]
    return ', '.join(names) or 'none of hires/RGB/luma/coproc'


def report(res, show_all=False, hide_skips=False):
    out = []
    out.append(f"State {res['state']:02X} = {STATE.get(res['state'], '?')}; "
               f"complete={'yes' if res['complete'] else 'NO'}")
    out.append(f"Pass {res['passed']} (${res['passed']:02X})  Fail {res['failed']} (${res['failed']:02X})  "
               f"Skip {res['skipped']} (${res['skipped']:02X})  records {res['completed_cases']}"
               f"{'' if res['complete'] else '  last case $%02X' % res['current_case']}")
    lo, hi = res['capabilities']
    out.append(f"Firmware {res['firmware']}  CAP_LO ${lo:02X} CAP_HI ${hi:02X} ({caps(lo, hi)})  "
               f"chip model ${res['chip_model']:02X}  initial $D034 ${res['lock_status']:02X}")
    if not res['manifest']:
        out.append('(no manifest: IDs only; pass --manifest build/manifest.json for names)')
    hide = set() if show_all else {'PASS'} | ({'SKIP'} if hide_skips else set())
    rows = [c for c in res['cases'] if c['status'] not in hide]
    if not rows:
        out.append('No records to list (failures/timeouts/not-run: none).')
    for c in rows:
        mism = '' if c['record_id'] == c['id'] else f"  [record ID ${c['record_id']:02X} != manifest]"
        detail = ''
        if c['status'] == 'FAIL':
            detail = (f"  exp ${c['expected']:02X} got ${c['actual']:02X}  "
                      f"addr ${c['address']:04X} idx ${c['index']:04X}")
        elif c['status'] == 'TIMEOUT':
            detail = f"  addr ${c['address']:04X} idx ${c['index']:04X}"
        gate = f" gate={c['gate']}" if c.get('gate') else ''
        out.append(f"${c['id']:02X} {c['status']:<8}{detail}{mism}  {c['name']}{gate}".rstrip())
    return '\n'.join(out)


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument('dump', help='2048-byte dump of $C000-$C7FF')
    p.add_argument('--manifest', help='build/manifest.json of the same bench build')
    p.add_argument('--all', action='store_true', help='list passes too')
    p.add_argument('--no-skips', action='store_true', help='hide SKIP records (boards without hires skip 68)')
    p.add_argument('--json', action='store_true', help='print the decoded result as JSON')
    a = p.parse_args()
    manifest = json.loads(Path(a.manifest).read_text()) if a.manifest else None
    try:
        res = decode(Path(a.dump).read_bytes(), manifest)
    except ValueError as e:
        print(f'error: {e}', file=sys.stderr)
        return 2
    print(json.dumps(res, indent=2) if a.json else report(res, a.all, a.no_skips))
    return 0 if res['complete'] and res['failed'] == 0 else 1


if __name__ == '__main__':
    sys.exit(main())
