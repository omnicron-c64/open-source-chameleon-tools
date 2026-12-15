# Open-source Chameleon tools

Small, dependency-light Python tools for working with the
[Turbo Chameleon 64](http://wiki.icomp.de/wiki/Chameleon) cartridge and the
C64 code that runs on it. Each tool is a single script that runs on Windows,
Linux and macOS with Python 3.8 or later.

| Tool | What it does |
| --- | --- |
| [`chaco/chaco.py`](chaco/chaco.py) | USB tool for the Chameleon: a Python replacement for `chacocmd`. Read and write the running core's memory, list, read, back up and flash core slots, start cores, plus debug commands for the Kawari cart core. |
| [`chamgui`](chamgui/README.md) | Tkinter window for the Chameleon: slot list, start cores, flash `.rbf` files with an automatic backup and verify, a build library with revisions per core, identifies what each slot holds, runs PRGs (also from `.d64`/`.d71`/`.d81` disks and `.t64`/`.tap` tapes) on C64 cores with screen, memory, disassembly, CPU and profiler views, a USB disk, a SID player, Assembly64 search, an SD card tab with a PC copy of the card, an About tab, a Kawari debug tab, a console for the `9Eh` channel, slot and full-flash backups and restore, device status, history. `python -m chamgui` |
| [`chaco/probe_usbchip.py`](chaco/probe_usbchip.py) | Sends every undocumented command byte to the Chameleon's USB chip and checks after each one that nothing changed. Found commands `23h` and `9Eh`. |
| [`chaco/usb_tx_test.py`](chaco/usb_tx_test.py) | Measures the `9Eh` core-to-PC channel against a test core. |
| [`chaco/kwt_decode.py`](chaco/kwt_decode.py) | Decodes the Kawari 1.20 validation bench result buffer (`$C000-$C7FF`) into a pass/fail list. `chaco.py kwt` uses it; it also works on saved dumps. |
| [`byteboozer/byteboozer.py`](byteboozer/byteboozer.py) | Python port of the ByteBoozer cruncher by HCL / Booze Design. Packs PRGs in the original format, optionally as a self-extracting PRG. |
| [`byteboozer/check_byteboozer.py`](byteboozer/check_byteboozer.py) | Runs the original 6502 decruncher in an emulator and checks that every packed file unpacks byte for byte. |

```text
python -m pip install -r requirements.txt
```

`hidapi` is needed only by `chaco.py` and ChamGUI; `py65` only by `check_byteboozer.py`.
ChamGUI also uses Tkinter, which comes with Python on Windows and macOS
(on Linux: `python3-tk`).

## chaco.py

The Chameleon's microcontroller is a plain USB HID device (VID `18D8`, PID
`201D`), so no driver is needed. `chaco.py` speaks the 34-byte packet
protocol from the *Chameleon USB Developer Guide* and follows the command
sequences of the official `chacocmd` (timeouts, flash erase/write order, the
`FF`-run skipping and the slot layout written by `--flashrbf`). It drains
stale replies when it opens the device, which avoids the late-reply problem
of the 2021 Windows `chacocmd` build (all slots shown empty, reads shifted by
32 bytes).

Only one program can hold the device: close ChaCo or `chacocmd` first.

**While USB is connected, a core will not start from the Chameleon's slot 0
menu.** Start it over USB with `chaco.py start <slot>`, or unplug the USB
cable and restart the system, then select the core in the menu.

```text
python chaco/chaco.py version                     firmware and SD card state
python chaco/chaco.py info                        list the 16 flash slots
python chaco/chaco.py start 13                    start the core in slot 13
python chaco/chaco.py dumpmem 0x0800 0x100        hex dump of C64 RAM
python chaco/chaco.py writemem 0x0801 game.bin    write a file into C64 RAM
python chaco/chaco.py readslot 13 backup.bin      back up a slot
python chaco/chaco.py flashrbf 13 core.rbf --yes  flash a core
```

| Command | What |
| --- | --- |
| `version`, `status`, `flashid` | Firmware and SD state; raw status bytes; flash ID |
| `start <slot>`, `reset`, `jtagslot <slot>`, `bootloader` | Core control (`bootloader` does nothing on early firmware) |
| `listen`, `ident` | Undocumented commands: collect bytes a core sends on its own (`9Eh`), FPGA state byte (`23h`). See below. |
| `dumpmem`, `readmem`, `writemem` | Memory of the running core, 32 bytes per USB packet (about 15 KB/s) |
| `info`, `dumpflash`, `readslot`, `readimage` | Flash reads |
| `eraseslot`, `flashslot`, `flashrbf`, `flashimage` | Flash writes (see below) |
| `disk mount FILE [--ro] [--verify] [--discard]`, `disk eject`, `disk save FILE`, `disk status` | Cores built with the USB disk (C64 port, Kawari cart, C128 cart): put a `.d64`, `.g64` or (C128) `.d71` on drive 8 in place of the OSD image, take it out, write the image (with the drive's writes) back to a file. Mount and eject refuse while the drive has unsaved writes unless `--discard` is given. |
| `debug`, `trace`, `busread`, `buswrite`, `pause`, `resume`, `keys`, `vram`, `kwt` | Kawari cart core only: live CPU samples and core health, real C64 bus trace and access, CPU pause, the real keyboard and joysticks, video RAM, bench results. See [docs/KAWARI-DEBUG.md](docs/KAWARI-DEBUG.md). |

Addresses and lengths accept `0x` hex. `--noprogress` and `--debug` (print
every USB packet) go before the command. Run `chaco.py <command> -h` for
details.

Memory commands work while a core runs only if the core includes the
Chameleon USB bridge (`chameleon_usb.vhd`). Anything that touches flash,
including `info` and `readslot`, resets the FPGA and stops the running core;
start it again with `start <slot>`.

### Flash safety

- Every flash write needs `--yes`. Slot 0 (the menu core) and `flashimage`
  also need `--allow-slot0`.
- Flash writes are refused while an SD card is detected, as `chacocmd` does.
  Put the card back before starting a core that needs it.
- Before writing, the tool starts the menu core and then resets the FPGA
  (`--no-menu-first` skips this). Flashing while a USB-bridge core was running
  once timed out mid-write and hung USB until a power cycle.
- Writes erase the covered 64 KB sectors, program 32-byte blocks and then read
  everything back and compare (`--no-verify` skips the check).
- Back up first: `readslot <slot> backup.bin`; restore with
  `flashslot <slot> backup.bin --yes`.

### The USB chip: undocumented commands and the core-to-PC channel

[docs/USB-MICROCONTROLLER.md](docs/USB-MICROCONTROLLER.md) collects what we
found out about the Chameleon's USB microcontroller: its USB descriptors, the
documented commands, the two undocumented ones found by probing (`23h` and
`9Eh`), how a core can send data to the PC without being asked (with a small
patch to `chameleon_usb.vhd` in [hdl/](hdl/chameleon_usb-tx.patch)),
measurements (32-byte buffer, about 10 KB/s without loss), ideas for using
it, known problems and workarounds, and what is and is not possible with the
chip's own firmware.

```text
python chaco/chaco.py listen                 print what the running core sends
python chaco/chaco.py listen --hex --out log.bin --seconds 10
```

Tested on a Chameleon V1 with firmware 10 on Windows 10. Flash writes were
verified on hardware by rewriting a full slot from a backup.

## ByteBoozer

```text
python byteboozer/byteboozer.py file.prg                    -> file.prg.bb (raw packed file)
python byteboozer/byteboozer.py -d 0810 file.prg out.prg    -> self-extracting out.prg
python byteboozer/check_byteboozer.py [more.prg ...]        round-trip checks
```

The options match the original PC tool. Without `-d` the output is the raw
`.bb` format for use with the ByteBoozer decruncher in your own code: a load
address followed by the packed stream. With `-d <hex address>` the original
self-extracting decruncher is attached: the result loads at `$0801`, runs with
`RUN` (`SYS 2061`), moves the packed data to the top of memory, unpacks it to
its original load address with the border flashing, then sets `$01` to `$37`,
enables interrupts and jumps to the given address.

From Python:

```python
from byteboozer import crunch, decrunch
packed = crunch(open('file.prg', 'rb').read(), start=0x0810)
```

The check script packs a set of edge cases (1 to 3 byte files, long zero
runs, text, random data) and any PRGs you pass, runs the original
self-extractor in the [py65](https://github.com/mnaberez/py65) 6502 emulator
until it jumps to the program, and requires the unpacked memory to match.
It maps `$D000-$DFFF` to I/O when `$01` selects it, as a real C64 does, so the
stub's border writes cannot hide a corruption. It also checks that unpacking
in place never overwrites packed data that has not been read yet.

Example: a 50,497-byte demo PRG packed to 23,261 bytes (46%) and unpacked in
about 6 seconds at 1 MHz.

### Differences from the original

- The original C code hangs on a run of 255 or more bytes with no match
  (`len = plainLen % 255` stays 0 in `flush()`). The port writes such runs as
  255-byte chunks, which is what the decruncher expects. Only near-random
  data triggers this.
- The match search uses an index instead of a linear scan, so it is fast in
  Python, but it picks the same match as the original: the longest (up to 255
  bytes) and, among equal lengths, the nearest.
- The self-extracting stub is the original 282-byte code, byte for byte.

### Credits

ByteBoozer was written by HCL of Booze Design. The PC cruncher was released
in 2006 as [CSDb release 33093](https://csdb.dk/release/?id=33093) and the
decruncher dates from 2003. The original source carries no licence
statement; all credit for the format and the 6502 code belongs to HCL.

## Licence

GPL-3.0, see [LICENSE](LICENSE). This covers the new Python code. The
ByteBoozer format and the embedded 6502 decruncher remain the work of their
author (see Credits).
