# ChamGUI

A Tkinter window for managing a Turbo Chameleon 64 over USB. It uses
[`chaco/chaco.py`](../chaco/chaco.py) for all USB work, so the GUI and the
command line share one tested USB layer.

```text
python -m pip install hidapi
python -m chamgui                  (run from the repository folder)
```

Optional: `python -m pip install tkinterdnd2` turns on dropping an `.rbf`
file onto a slot. Without it, use the buttons.

Close ChaCo, `chacocmd`, ChamModem and other USB tools first: only one
program can use the Chameleon's USB connection at a time.

## What it does

**Slots**
- Reads the 16 slot names, core sizes and ROM data sizes.
- Starts a core (double-click), starts the menu (slot 0), stops the core.
- Flashes an `.rbf` into a slot under the name you give, then verifies it
  byte for byte and optionally starts it.
- Erases a slot (with verify).
- Before any write the slot is backed up automatically (setting, on by
  default).
- Slot 0 (the menu core) needs `SLOT0` typed before it is written.
- Writing is refused while an SD card is detected.

- Shows what each slot holds: which library revision or backup it matches,
  when ChamGUI last flashed it, and whether it changed since the last scan
  (for example after flashing with another tool).
- "Full check" reads a whole core (about 30 seconds) to confirm the match,
  and offers to add an unknown core to the library.

**Library** (build library and revisions)
- Every core flashed from ChamGUI is kept, with its SHA256, the date, where it
  came from and a note. ROM data stored in the slot is kept with it.
- Revisions are grouped by core ("C128", "Kawari", "cpm"...). The group is
  guessed from the name and can be edited.
- Flash any revision back into any slot.
- Fill it from a backup ("Add cores to library" on the Backups tab), from a
  slot (Full check), or from `.rbf` files.

**Backups**
- Backs up one slot (about 1 minute) or the whole 16 MB flash (about 17
  minutes). Each backup records its time, SHA256, the core names inside it and
  a note.
- Imports existing 16 MB or 1 MB images, for example made with
  `chaco.py readimage`.
- Restores any slot from a slot backup or from one slot of a full backup,
  into the same or another slot. The whole 1 MB is written, so the slot's
  configuration block comes back too. The target slot is backed up first.
- Deleting a backup moves its file to `backups/deleted`.

**Device**
- Firmware version, SD card, the `23h` state byte (core running or not), the
  raw status bytes, and the flash ID on request.
- The status line at the top refreshes every 3 seconds without disturbing the
  running core.

**History**
- Every start, flash, erase, backup, restore and import, with time, result
  and details.

## Reading flash stops the core

The Chameleon's USB chip can only read flash with the FPGA held in reset, so
reading the slot list or making a backup stops the running core. When this
program started that core, it starts it again afterwards (setting "Restart the
running core after reading flash"). When it did not, it asks first.

## How slots are identified

Reading a whole core from flash takes about 30 seconds, so the slot list uses a
fingerprint instead: the core length plus four 256-byte samples (start, one
third, two thirds, end), about a quarter of a second per slot. Different builds
of a core differ throughout the file, so a matching fingerprint is a reliable
hint (shown as ≈); Full check compares the whole core (shown as ✓).

## Files

Everything is kept in `~/ChamFiles/chamgui` (set `CHAMGUI_HOME` to use
another folder):

| Path | Content |
| --- | --- |
| `backups/*.bin` | slot (1 MB) and full-flash (16 MB) images |
| `backups/index.json` | one entry per backup: time, kind, slot, SHA256, core names, note |
| `library/*.rbf`, `*.rom` | library revisions, named by hash |
| `library/index.json` | one entry per revision: core, menu name, SHA256, fingerprint, date, source, note |
| `slot_state.json` | what each slot held when last seen, and when ChamGUI flashed it |
| `history.jsonl` | one line per action |
| `settings.json` | the two check boxes |

## Code

| File | Content |
| --- | --- |
| `device.py` | background worker thread that owns the USB connection and runs one job at a time; flash helpers |
| `store.py` | backups, index, history and settings |
| `library.py` | build library, fingerprints, slot state |
| `app.py` | the window |

## Tested

On a Chameleon V1 with USB firmware 10h, Windows 10, Python 3.10: slot list,
start, slot backup, automatic backup followed by flash and verify of a 1 MB
slot (about 3 minutes), import of a full backup, device status; filling the
library from a full backup (16 cores), identifying all 16 slots, full check of
a slot, flashing a revision from the library.

## Planned

1. C64 cores: run a PRG (also picked from `.d64`, `.d71` and `.d81` images),
   memory viewer and editor, screen viewer, 6502 disassembler.
2. Kawari panel, CPU profiler, console window using `chaco.py listen`.
3. Breakpoints and a remote monitor over the `9Eh` channel.
4. CRT images: needs a small USB load entry point in each core (C64 port,
   C128), because the core has to be told the cartridge type and bank layout.
