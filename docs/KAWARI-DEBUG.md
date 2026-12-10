# Debugging on the Kawari cart core with chaco.py

The [Kawari cart core](https://github.com/omnicron-c64/kawari-chameleon64)
for the Turbo Chameleon 64 runs a C64 with the Kawari VIC-II inside the
cartridge, while the SID, CIAs, keyboard and joysticks of the real C64 stay in
use through the expansion port. Besides pwsoft's Chameleon USB bridge it has a
debug window that `chaco.py` can read and write while a program runs. This
page describes what it offers and how to use it.

Everything here applies to that core only. The flash commands work with any
core; the memory commands (`dumpmem`, `readmem`, `writemem`) need a core that
includes the Chameleon USB bridge.

## Connecting

- Plug the USB cable into the Chameleon cartridge's own USB port, not the C64.
  The cartridge stays in the C64's expansion port: this core needs a real C64.
- The Chameleon is a USB HID device (VID `18D8`, PID `201D`); no driver is
  needed. Close ChaCo or `chacocmd` first; only one program can hold it.
- While USB is connected, a core cannot be started from the Chameleon's slot 0
  menu. Either start it over USB with `chaco.py start <slot>`, or unplug the
  USB cable and restart the system, then pick the core from the menu.

## Address map

| Address | What |
| --- | --- |
| `0x000000-0x00FFFF` | C64 RAM |
| `0x0F0000` / `0x0F4000` | KERNAL+BASIC ROM image / 1541 ROM image |
| `0x600000 + vaddr` | Kawari 64 KB video RAM (`chaco.py vram <vaddr> <len>`) |
| `0x40000000 + offset` | Debug window, below |

Memory reads and writes use the SDRAM slot that the Chameleon's menu CPU
would use, so they never take cycles from the C64 CPU or the VIC. They are
still not free: see [Pitfalls](#pitfalls).

## Debug window: reading

`chaco.py debug` decodes the main fields:

```text
CPU samples              $E5D4 $E5CD $E5CD $E5CD $E5CD $E5D5 $E5D5 ...
CPU port $01             $37
```

| Offset | Meaning |
| --- | --- |
| `00/01`, `08-0F`, `12-1F`, `2A-2D` (pairs) | **Live CPU address samples.** Each even/odd pair is the 6510's address bus at the moment the even byte is read. Twelve samples show where a program is looping or hung, without stopping it. `$E5CD-$E5D5` is the KERNAL waiting for a key at the BASIC prompt. |
| `02` | CPU port `$01` |
| `03` | bit 7 cartridge attached, bit 6 EXROM, bit 5 GAME |
| `20` | Real-bus flags: b7 aligned, b6 run, b5 external bus, b4 IRQ line (1 = high), b3 NMI line, b2 CPU paused |
| `21` / `22-23` | Real-bus misalignment count / real-bus access count (little endian) |
| `24` | bit 0 dot-clock PLL locked |
| `25` | bit 7 Kawari phase locked, bits 6-0 relock count. A rising count means video timing trouble. |
| `26` / `27` | Kawari register read / write counters (8-bit, wrapping) |
| `28` / `29` | Last Kawari register write: bits 5-0 register `$D000+n`, bit 7 AEC, bit 6 BA / the value |
| `2F` | bit 0 NTSC measured from the real C64, bit 1 the OSD NTSC setting |
| `30-37` | Keyboard matrix rows 0-7, bit = column, active low (`chaco.py keys`) |
| `38` / `39` | Joystick port 1 / port 2, bits 0-4 up, down, left, right, fire, active low |
| `3A` | Bus trace write index |
| `3B` / `3C` | Real-bus access result / handshake |
| `3D` | VRAM SDRAM accesses that started off a slot boundary (should stay 0) |
| `400-7FF` | Bus trace ring, 256 entries of 4 bytes |

The register counters answer a common question: is the program still
programming the VIC? Read `debug` twice; if the write counter and last write
move, it is. Kawari reset defaults equal the KERNAL colours, so a blue screen
alone proves nothing.

Offsets `04-06` and `10` are a turbo frame counter, turbo status and a turbo
override inherited from the plain C64 port. The Kawari core keeps its CPU in
lockstep with the real C64, so they do not change its speed.

## Real C64 bus: trace and access

The core sees every access its CPU, its REU and its own helpers make to the
real C64 (SID, CIAs, I/O areas). It keeps the last 256 in a ring buffer:

```text
python chaco/chaco.py trace 16             last 16 entries
python chaco/chaco.py trace 32 --filter 0  record all addresses from now on
python chaco/chaco.py trace --filter 0xDC  only CIA 1
```

Each entry shows who made the access (`cpu`, `dma` for the REU, `usb`,
`scan` for the keyboard scanner), read or write, the address and the data.
Reads are stored with the value that came back from the real chip. The filter
is an address high byte (`0` = everything) and starts at `$D4`, the SID.

You can also make an access yourself:

```text
python chaco/chaco.py busread 0xDC01
python chaco/chaco.py buswrite 0xD418 0x0F
```

These use bus cycles the CPU is not using, so they never delay it. Reading a
CIA register still has the chip's normal side effects (for example, reading
`$DC0D` clears pending interrupts).

## Pausing the CPU

```text
python chaco/chaco.py pause
python chaco/chaco.py resume
```

Writing 1 to `0x40000011` turns on the core's keyboard scanner (the one the
OSD menu uses), which pauses the C64 CPU. Video keeps
running and the Kawari keeps showing its current frame; music stops, and
timers in the real CIAs keep counting. `debug` then shows all twelve CPU
samples at the same address and `cpu_pause 1`; the IRQ line usually goes low
because a CIA timer interrupt is waiting. `resume` writes 0: the CPU continues
and the core writes back the program's last `$DC00` value, which the scanner
changed. Raster interrupts that fell due during the pause are lost, so timing-
critical code may glitch once.

A pause is useful for a stable snapshot: pause, dump RAM, zero page and stack
or VRAM, then resume.

## Keyboard and joysticks

```text
python chaco/chaco.py keys --scan
matrix rows 0-7: FF FF FF FF FF FF FF EF  (active low)
keys:       SPACE
joystick 1: none
joystick 2: fire
```

The core reads the real C64's keyboard and joysticks through the CIA when the
scanner runs. A key counts once it is seen in two scan rounds in a row. Values
are only refreshed while the scanner runs (OSD menu open or CPU paused), so
`--scan` pauses the CPU for about 0.15 s, reads, then resumes. It also ends an
earlier `pause`. Without `--scan` you get the result of the last scan.

## Kawari video RAM

`vram` reads the Kawari's 64 KB of video RAM directly from SDRAM, with no CPU
involvement: bitmaps, fonts, palettes in VRAM, coprocessor code.

The Kawari's registers (`$D000-$D03F`, the overlay and palette registers) are
inside the FPGA and have no USB path; the bus trace only sees the real C64
bus. Reading them from the C64 has side effects anyway (collision registers
clear, the VRAM port auto-increments). To see their values, have the program
copy them to RAM and dump that, or stop it and PEEK them from BASIC.

## Kawari validation bench results

The Kawari 1.20 validation bench stores its results at `$C000-$C7FF` of C64
RAM. Load and run the bench with no USB activity, wait for its summary
screen, then:

```text
python chaco/chaco.py kwt --manifest manifest.json --out kwt-hw.bin
python chaco/kwt_decode.py kwt-hw.bin --manifest manifest.json
```

`manifest.json` comes from the same bench build and gives the case names.
The exit code is 0 only if the run completed with no failures.

Buffer layout: bytes 0-3 `4B 57 54 01`; 4 state (0 running, 1 complete, 2
Kawari not detected, 3 timeout); 5/6/7 pass/fail/skip counts; 8/9 firmware
major/minor; 10/11 capability bits low/high; 12 chip model; 13 initial
`$D034`; 14 current case; 15 completed records. From offset 32, 8 bytes per
case: ID, status (1 pass, 2 fail, 3 skip, 4 timeout, 0 not run), expected,
actual, address (little endian), sub-index (little endian). Only the first
mismatch per case is kept. Capability bits: low `$80` hires, `$08` RGB
palette, `$10` luma/phase/amplitude; high `$01` coprocessor. Boards without
hires skip the hires cases.

## Finding a hang

1. `chaco.py debug`. The CPU samples show where it loops. Check `$01`, the
   real-bus flags (aligned and run should be 1, IRQ/NMI lines), the dot-clock
   PLL and the Kawari lock; a rising relock count means video timing trouble.
2. `chaco.py dumpmem 0 0x200` for zero page and stack, then the code at the
   sampled addresses (`dumpmem 0x<pc> 0x40`), and disassemble it.
3. `chaco.py trace 32` for the last SID/CIA accesses. Read `debug` twice to
   see whether the program still writes to the VIC.

## Pitfalls

- **No USB polling during timing-sensitive runs.** USB memory access shares
  SDRAM time with the core; heavy polling during a test once corrupted its
  I/O and RAM reads. Read after the run, or pause first.
- Anything that touches flash, including `info` and `readslot`, resets the
  FPGA and stops the core. Start it again with `start <slot>`.
- The validation bench overwrites all of VRAM and uses the CIAs, sprites and
  vectors: reset before running other software. A VRAM dump after the bench
  shows test patterns.
- Counts and IDs on the bench summary screen are hex; BASIC PEEK listings are
  decimal.
- Tested with a PAL and an NTSC C64. Other machines may differ.
