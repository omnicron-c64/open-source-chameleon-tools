# The Chameleon's USB microcontroller

Notes from probing the USB chip of a Turbo Chameleon 64 **V1 with firmware
10h**, December 2026. Everything here was measured on that one cartridge;
other firmware versions may differ. Nothing in it comes from Individual
Computers beyond the public *Chameleon USB Developer Guide* (Beta 9h draft)
and the core-developer manual.

Contents:

1. [The chip and how it shows up on USB](#1-the-chip-and-how-it-shows-up-on-usb)
2. [Packet protocol and documented commands](#2-packet-protocol-and-documented-commands)
3. [What the official tools use](#3-what-the-official-tools-use)
4. [Undocumented commands: how they were found](#4-undocumented-commands-how-they-were-found)
5. [Command 23h](#5-command-23h)
6. [Command 9Eh: data from the FPGA](#6-command-9eh-data-from-the-fpga)
7. [Sending from a core: the FPGA side](#7-sending-from-a-core-the-fpga-side)
8. [Measurements](#8-measurements)
9. [What the channel is good for](#9-what-the-channel-is-good-for)
10. [Known problems and workarounds](#10-known-problems-and-workarounds)
11. [The firmware itself: reading, updating, replacing](#11-the-firmware-itself-reading-updating-replacing)
12. [Reproducing the tests](#12-reproducing-the-tests)

## 1. The chip and how it shows up on USB

The USB connector is driven by an Atmel AT90USB162. It talks to the PC, starts
cores from the flash, flashes new cores, and passes memory requests from the
PC to the running core over a synchronous serial link.

On USB it is a plain HID device, so no driver is needed:

| Item | Value |
| --- | --- |
| VID / PID | `18D8` (Individual Computers) / `201D` (Chameleon) |
| Strings | manufacturer `iComp.de`, product `Chameleon`, serial `64` |
| Device release | `0x1000` (matches firmware version 10h) |
| Interface | one HID interface, usage page `FFFF` (vendor), usage 1 |

The HID report descriptor (86 bytes) declares:

- an input report of 1 + 33 bytes,
- an output report of 1 + 33 bytes,
- a feature report of 1 + 3 bytes.

Every packet is therefore 34 bytes. The feature report is declared but not
implemented: `GET_FEATURE` fails for every report ID.

## 2. Packet protocol and documented commands

A packet is `command, control, 32 data bytes`. Replies are also 34 bytes. Most
replies start with the command byte they answer (an echo), which is useful
when probing.

The developer guide documents these 17 commands (summarised):

| Cmd | Name | Notes |
| --- | --- | --- |
| `00` | status | data: SPI register, FPGA status, "bricked" status |
| `01` | read flash | 32 bytes at the read pointer |
| `02` | **write flash** | 32 bytes at the write pointer |
| `03` | **erase sector** | 64 KB sector given in data[0] |
| `04` | pointer reset | read and write pointer to 0, no reply |
| `06` | start FPGA | control = slot; reply: core size (3 bytes, MSB first) |
| `07` | reset FPGA | stops the core and frees the SPI bus |
| `08` | set JTAG slot | slot number a JTAG-loaded core will see |
| `13` | flash ID | manufacturer, device |
| `90` | read core memory | data: 32-bit address, little-endian |
| `92` | start core memory write | data: 32-bit address |
| `93` | core memory write data | control = byte count, data = bytes |
| `9F` | stop core memory write | |
| `B0` | set read pointer | 32-bit address |
| `B1` | set write pointer | 32-bit address |
| `F0` | version | data: SD card state (0 = card present), firmware version |
| `F1` | start bootloader | **broken on early firmware**, see section 11 |

Flash commands only work while the FPGA does not hold the SPI bus; reset the
FPGA (`07`) first. Memory commands only work while a core with the USB bridge
(`chameleon_usb.vhd`) is running.

Observed reply formats:

- Memory read (`90`): `80 20` followed by 32 bytes. `80` marks data from the
  FPGA, `20` is the byte count.
- Status (`00`) on this cartridge: SPI register `00`, FPGA status `B1`,
  bricked `00`. The rest is zero.
- Version (`F0`): `F0 00 01 10`: echo, control, SD state, version.

## 3. What the official tools use

The Linux build of `chacocmd` (in the Beta 9r package) still has its function
names. It has exactly one function per documented command (`cmd_get_status`,
`cmd_flash_read`, `cmd_sector_erase`, ... `cmd_start_bootloader`). The command
byte each function sends was read from its machine code, and they are the 17
documented commands and nothing else. The ChaCo GUI uses the same library.

So the official tools use no hidden commands.

## 4. Undocumented commands: how they were found

Every other command byte (239 of 256) was sent once, with control 0 and all
data bytes 0. Before starting:

- the whole 16 MB flash was saved to the PC (`chaco.py readimage`, about 17
  minutes over USB) and checked by decoding all 16 slot directories,
- the documented commands were skipped, including write (`02`) and erase
  (`03`).

After every command the script checked that the firmware version, the flash
ID and the first 32 bytes of every slot were unchanged, and would have
stopped at the first difference. The script is
[`chaco/probe_usbchip.py`](../chaco/probe_usbchip.py).

Result: nothing changed. 237 command bytes get no reply at all. Two answer:
`23h` and `9Eh`.

What a backup cannot protect against: an unknown command that changes the
chip's own settings (its EEPROM). Nothing pointed to that happening.

## 5. Command 23h

Reply: `23, <control byte echoed>, <state>, 0...`.

| Situation | state |
| --- | --- |
| FPGA held in reset (`07`) | `02` |
| a core running | `FF` |

The control byte is echoed whatever it is (tested 00, 01, 02, 80, FF). The
state byte looks like the chip's view of the FPGA. It is harmless and of little
use so far. `chaco.py ident` sends it.

## 6. Command 9Eh: data from the FPGA

Reply: `80, count, data...` (up to 32 bytes), the same format as a memory read.

It returns bytes **the FPGA sent that no reply used**, and reading them empties
the buffer: a second `9E` straight away returns count 0.

How this was found: after a 32-byte memory read, `9E` returns one byte, and that
byte is the 33rd byte in memory. Checked at three addresses. The reason is in
`chameleon_usb.vhd`: when the PC asks for N bytes, it sends N + 1, because its
length counter counts down to zero inclusive. The chip forwards the 32 bytes it
asked for and keeps the extra one.

With the FPGA in reset, `9E` returns count 0 and the old buffer contents.

So the chip keeps whatever the FPGA sends between requests, and the PC can
collect it. A core can therefore **send data to the PC without being asked**,
and the PC polls with `9E`. `chaco.py listen` does that:

```text
python chaco/chaco.py listen                  print what the core sends, as text
python chaco/chaco.py listen --hex --seconds 10 --out log.bin
```

## 7. Sending from a core: the FPGA side

Peter Wendrich's `chameleon_usb.vhd` (LGPL-3.0, from his fpga_examples)
handles the FPGA side of the link. Data bytes (bit 8 = 0) go to the chip only
as replies to memory reads. To send other bytes, add an input that is served
while the block is idle:
[`hdl/chameleon_usb-tx.patch`](../hdl/chameleon_usb-tx.patch).

```vhdl
-- new ports
tx_data  : in unsigned(7 downto 0) := (others => '0');
tx_valid : in std_logic := '0';
tx_ack   : out std_logic      -- one clock pulse when the byte has been taken

-- in STATE_IDLE, after the reconfig request:
elsif (send_empty = '1') and (tx_valid = '1') and (send_trigger = '0') then
    send_data <= "0" & tx_data;
    send_trigger <= '1';
    tx_ack <= '1';
```

The new ports have defaults, so existing top levels build unchanged. Bytes are
only sent while no PC request is in progress, so they never mix into a memory
read reply.

The test core used for the measurements is the CP/M core on branch
[`usb-9e-test`](https://github.com/omnicron-c64/cpm-chameleon64/tree/usb-9e-test)
of cpm-chameleon64 (a test build, not a release; see `docs/USB-9E-TEST.md`
there). It adds a counter generator in the top level. It sends an incrementing byte every `rate × 1024` clocks of the 100 MHz
clock, with `rate` written by the PC through a memory write to `0x7F000000`
(0 = off). The top level answers that address itself and passes every other
address to the core as before:

```vhdl
-- in the clk_100 process
if t9_ack = '1' then
    t9_valid <= '0';
    t9_cnt <= t9_cnt + 1;
end if;
if t9_rate = 0 then
    t9_div <= (others => '0');
    t9_valid <= '0';
elsif t9_div(17 downto 10) >= t9_rate then
    t9_div <= (others => '0');
    t9_valid <= '1';
else
    t9_div <= t9_div + 1;
end if;
```

## 8. Measurements

Chameleon V1, firmware 10h, Windows 10, Python with hidapi
([`chaco/usb_tx_test.py`](../chaco/usb_tx_test.py)):

| Core sends | PC received | Lost |
| --- | --- | --- |
| ~490 B/s | ~500 B/s | none (see duplicates below) |
| ~2,000 B/s | ~2,000 B/s | none |
| ~9,800 B/s | ~9,800 B/s | none |
| ~49,000 B/s | ~16,600 B/s | most |

- The chip buffers **32 bytes**. One `9E` returns at most 32.
- The PC managed 500 to 1,000 `9E` polls a second (HID, 1 ms frames), so the
  ceiling is about 16 KB/s.
- Bytes are lost if more than 32 pile up before the PC collects them. In the
  test where bytes were left to pile up for a second and the PC then sent a
  memory write before collecting, 33 bytes came back, all zeros. So another
  command in between seems to lose what was waiting.
- At the slowest rate the sequence check found about 11 breaks a second, with
  slightly more bytes received than sent: occasional duplicates. Not yet
  explained.
- Normal memory reads kept working during and after the tests.

## 9. What the channel is good for

It is not faster than reading a ring buffer with `90` (that also moves 32
bytes per request). What it adds is that **the core decides when to send**:

- **Debugger notifications**: the core stops the CPU at a breakpoint or
  watchpoint and sends "hit at $C0F3"; the PC then reads registers and memory
  with the normal commands. The base for a remote monitor.
- **Log output** from cores: boot messages, errors, which disk image failed.
- **Profiling**: CPU address samples at a fixed rate, for a "where does the
  time go" chart.
- **Watchdog**: a heartbeat; when it stops, the PC knows the core hung.
- **Requests to the PC**: "mount disk 2", "save this file", "what time is it",
  answered with a memory write.
- **Printer capture**: C64 device 4 or CP/M `LST:` output to a file on the PC.
- **MIDI out** to a PC synth (about 3 KB/s).
- **C64 keyboard and joysticks as PC input**.
- **Test results** pushed when a bench run finishes.
- **Core identification**: name, version and supported commands at start-up.

Not suitable: video, good-quality audio, or bulk transfers. Messages that
matter should carry a sequence number so a lost one can be noticed and asked
for again.

## 10. Known problems and workarounds

| Problem | Cause | Workaround |
| --- | --- | --- |
| `chacocmd --info` lists every slot as empty; `--readslot` data shifted by 32 bytes | the 2021 Windows `chacocmd` sometimes reads replies one packet late | `chaco.py` drops stale replies first |
| With USB connected, the slot 0 menu does not come up (red screen) and cores cannot be started from it | the chip keeps control while USB is connected; the flash, SD card and RTC share one SPI bus | `chaco.py start <slot>`, or unplug USB and restart |
| Flashing while a core with the USB bridge runs timed out mid-write, erased the slot and hung USB until a power cycle | the core and the flash write competing for the chip | `chaco.py` starts the menu core and resets the FPGA before writing |
| Flashing refused | the chip reports an SD card | take the card out; `chaco.py version` shows what the chip sees |
| `F1` (start bootloader) does nothing | broken on early firmware | none over USB; see below |

## 11. The firmware itself: reading, updating, replacing

- **Bootloader command:** the developer guide says `F1` is broken on firmware
  11h, the version shipped with the first Chameleons. On firmware 10h it
  does nothing either: tried with a core running, with the menu core running
  and with the SD card out. No new USB device appeared and the chip kept
  running.
- **Reading the firmware out:** the AT90USB162's factory DFU bootloader only
  allows reading after a chip erase, and a commercial product is likely to
  have its lock bits set against ISP reading as well. So in practice the
  firmware cannot be backed up.
- **Updates:** the Beta 9r update package (`flasher`, ChaCo, `chacocmd`) flashes
  cores and the menu only. It contains no firmware for the USB chip.
- **Replacing it:** possible in principle (LUFA supports the AT90USB162), but a
  replacement would have to do everything the original does: the PC protocol
  above, starting cores from flash, the serial link to the FPGA and the SPI bus
  hand-over. Without a way back to the original, this needs an ISP programmer
  and, ideally, a spare cartridge. Getting into the bootloader would need the
  chip's HWB pin held during reset, inside the cartridge.

A safer way to add features is in the FPGA: slot 0 is an ordinary core. The
chip can always flash and start slots, whatever slot 0 contains, so a broken
replacement menu can be fixed over USB.

The FPGA cannot load a core from its own RAM: reconfiguring wipes the FPGA,
and only the chip (from flash) or JTAG can load it. For fast development,
JTAG with a USB-Blaster loads a `.sof` in seconds without writing flash;
`chaco.py jtagslot` sets the slot number such a core sees.

## 12. Reproducing the tests

1. Back up the flash first:
   `python chaco/chaco.py readimage flash_backup.bin` (about 17 minutes).
2. Probe: `python chaco/probe_usbchip.py [first] [last] [log.jsonl]`. It skips
   the documented commands and stops at the first change.
3. The `9E` channel test needs a core with the patch from section 7 and the
   generator at `0x7F000000`: build the CP/M core from branch
   [`usb-9e-test`](https://github.com/omnicron-c64/cpm-chameleon64/tree/usb-9e-test)
   and flash it to a spare slot. Then run `python chaco/usb_tx_test.py`.
4. Restore a slot from the backup if needed:
   `python chaco/chaco.py flashimage ...` or cut the slot out of the image and
   use `flashslot <slot> slot.bin --yes`.
