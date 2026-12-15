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

**Ready-made programs** are on the [releases page](https://github.com/omnicron-c64/open-source-chameleon-tools/releases):
`ChamGUI.exe` (Windows, one file) or `ChamGUI-<version>-setup.exe` (Windows installer), `ChamGUI-macos-x86_64.zip` / `ChamGUI-macos-arm64.zip`
(Intel / Apple Silicon Macs; unsigned, so the first time right-click the app
and choose Open) and `ChamGUI-source.zip` (for Linux: unzip it and run
`sh chamgui/build_linux.sh`). To build them yourself:

```text
powershell -ExecutionPolicy Bypass -File chamgui\build_windows.ps1   -> dist\ChamGUI.exe
sh chamgui/build_linux.sh                                            -> dist/chamgui
sh chamgui/build_linux.sh --run     start ChamGUI from source (no build)
sh chamgui/build_linux.sh --udev    let ChamGUI use the Chameleon without root
```

The macOS apps come from `.github/workflows/chamgui_macos.yml` (run by hand
on GitHub). All three use `chamgui/chamgui.spec` (PyInstaller); the scripts
keep PyInstaller and hidapi in a private `.venv-chamgui`. `run_chamgui.py
--selftest` checks a build without opening a window.

**Windows installer.** When [Inno Setup 6](https://jrsoftware.org/isinfo.php)
is installed (`winget install JRSoftware.InnoSetup`), `build_windows.ps1` also
builds `dist\ChamGUI-<version>-setup.exe` from `chamgui\installer\ChamGUI.iss`,
with the version from `chamgui/__init__.py` (set `CHAMGUI_VERSION` to override
it; by hand: `ISCC.exe /DAppVersion=1.2 chamgui\installer\ChamGUI.iss` after the
exe is built). The setup installs for the current user without administrator rights
(into `%LOCALAPPDATA%\Programs\ChamGUI`; its first page also offers an install
for all users), adds a Start menu entry, an optional desktop icon and an
uninstaller (Settings > Apps, or the Start menu entry's Uninstall). The
unticked option *Open with ChamGUI for C64 files* adds a right-click
**Open with ChamGUI** entry and an "Open with" choice for `.prg`, `.d64`,
`.d71`, `.d81`, `.t64`, `.tap`, `.crt` and `.sid` files; it never changes what a file opens
with on double-click (`.crt` is also the Windows certificate type, so the
entry shows on certificates too). Uninstalling removes the program, the
shortcuts and those entries, and keeps the data folder (`ChamFiles\chamgui`).
The installer and the exe are not code-signed, so Windows SmartScreen warns
the first time: choose *More info*, then *Run anyway*.

ChamGUI also takes a file on the command line, `ChamGUI.exe game.prg` (or
`python -m chamgui game.prg`): `.prg`, `.d64`, `.d71`, `.d81`, `.g64`, `.t64`,
`.tap` and `.crt` files open in the C64 tab as with *Run PRG, disk or tape
image...*, and a
`.sid` file is loaded and played in the SID player. Each file starts its own
ChamGUI window, and only one window can use the USB connection, so close the
running one first.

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
- Starting cores from the core0 menu with the USB cable in: a core the menu
  starts by itself then only gives a black screen, while the same slot started
  over USB works. While the core0 menu runs, ChamGUI writes a heartbeat into
  its mailbox; a menu that supports it then asks ChamGUI for the slot you pick,
  and ChamGUI starts it ("Start the slots the core0 menu asks for", on by
  default; slot 0 is refused). The mailbox bytes are described in `hostlink.py`.
  ChamGUI only writes them while the mailbox carries the `CORE0` signature.
  To find out whether core0 runs it reads the start of C64 RAM once after each
  connection and core start, and not again until the next one if another core
  runs: on the Kawari core a USB read of C64 RAM shows as tearing in a running
  program.

**SD card** (for the core0 menu core, v0.3 or later)
- Browses the SD card through the running core0 menu: folders, sizes, dates.
- Uploads files or whole folders (buttons, or drop them from the desktop),
  downloads files or folders, creates folders, renames or moves, deletes
  (folders with everything in them, after a confirmation), shows free space.
- New files get the PC's date and time. About 13 KB/s each way (32-byte USB
  packets). Writing flash still needs the card out.
- Copy of the card on the PC: at 13 KB/s a whole card cannot be copied over
  USB, so copy it with a card reader into a PC folder, choose that folder and
  press "This folder is a copy of the card". ChamGUI keeps a manifest of the
  folder (`sd_mirror.json` in the data folder, not in the copy): each file's
  name, size and date, and the size and date it had when it was last known to
  be on the card. "Card folder" says where on the card the folder's root is
  (`/` for a whole card).
- Optionally saves Assembly64 downloads, and programs and tunes you open or
  drop on the C64 and SID player tabs (not each tune of a playlist), into that
  folder; a file already inside the folder is left where it is. Sorted into
  `<category>/<type>/` folders (`Games/D64/...`, `Music/HVSC/...`,
  `Music/SID/...`, `Programs/PRG/...` for files from the PC) or into
  `ChamGUI/`. A file with the same name and other content gets ` (2)` added;
  the same content is not saved twice. Names are made safe for FAT and the
  core (code page 437).
- Sync to SD (core0 menu core running) first shows the plan: new and changed
  files with their size and the time it will take. It uploads only those,
  creating folders as needed. A new file already on the card with the same
  size is not sent again. Files gone from the folder are deleted on the card
  only when the box for it is ticked and the question after it is answered
  yes. Stop sync stops after the file being sent. The card's dates cannot be
  used to see what changed (the core writes the PC's time at the start of a
  transfer), so the manifest is what counts.

**Library** (build library and revisions)
- Every core flashed from ChamGUI is kept, with its SHA256, the date, where it
  came from and a note. ROM data stored in the slot is kept with it.
- Revisions are grouped by core ("C128", "Kawari", "cpm"...). The group is
  guessed from the name and can be edited.
- Flash any revision back into any slot.
- Fill it from a backup ("Add cores to library" on the Backups tab), from a
  slot (Full check), or from `.rbf` files.

**C64** (for C64 cores that show C64 RAM over USB: the C64 port, the Kawari
cart core and the OEM core)
- Runs a `.prg`, or a PRG picked from the directory of a `.d64`, `.d71` or
  `.d81` image (open the file, or drop it on the tab). The program is written
  into RAM at its load address, the BASIC pointers are set as `LOAD` would set
  them, and `RUN` (BASIC at `$0801`) or `SYS <address>` is typed into the
  keyboard buffer. By default the core is restarted first and ChamGUI waits
  for the READY prompt. Run copies one PRG only, so a program that loads more
  files from the disk (a loader, a multi-part game) needs the image mounted:
  use Mount + LOAD.
- Tapes: a `.t64` lists the files it holds; a `.tap` (a recording of the tape
  signal) is decoded into its files when they are in the KERNAL's own tape
  format or in Turbo Tape 250 / Turbo Tape 64 Fast (as TAPClean decodes them:
  pilot `$02`, sync `$09`-`$01`, MSb first, an XOR check byte per file). Pick a
  PRG to Run it or save it as a `.prg`, as with a disk image. A file is only
  offered when its checksum matches (the KERNAL keeps two copies of each block;
  the good one is used). Most commercial tapes load a short KERNAL file that
  reads the rest with its own turbo loader: when more than a little of a `.tap`
  is in no known format, ChamGUI says the tape uses a turbo loader and cannot
  be converted, and lists the standard files it did find, rather than guess.
  The cores have no tape drive over USB, so a program that loads more files
  from the tape will not find them.
- USB disk (cores built with the USB disk: the C64 port from v0.4.0, the Kawari
  cart core from v0.35 and the C128 cart core from v0.8): Mount image puts a `.d64`, `.g64` or (C128 core)
  `.d71` on drive 8 in place of the OSD image, Eject takes it out, Save image
  writes the image back to a file with everything the drive wrote to it, and
  `LOAD"$"` lists its directory. Read-only mounts refuse writes. While the C64 tab is in
  front it reads the drive state every 3 s (and the screen or CPU view when
  their auto refresh is ticked); switch to another tab while a fast loader or a
  copy-protected game loads, since USB reads can upset its timing. The disk
  directory window has Mount + LOAD (mount, type `LOAD"NAME",8,1`, wait for
  READY, then `RUN` a BASIC program; restarts the core first when "Reset the
  C64 before running" is ticked) and Mount only. Before an image changed by
  the drive is replaced, ejected or lost to a restart, ChamGUI asks whether to
  save it. A `.d81` cannot be mounted (the cores have no 1581). Mounting from
  the OSD takes the drive back.
- Cartridges (cores built with the USB download port, see below: the C64
  port, the Kawari cart core and the C128 cart core): Insert cartridge sends a
  `.crt` file (or drop it on the tab) and the machine restarts with it; Remove
  cartridge detaches it, as the OSD item does. ChamGUI checks the file first
  and shows its name, hardware type and size. The Memory, Disassembly and
  Monitor views show the cartridge ROM where it is mapped in, from the banks
  the cartridge has selected right now.
- C128 cart core: a C64 `.crt` restarts the C128 in C64 mode (the C128 KERNAL
  sees the cartridge lines at reset, as on a real C128); a C128 `.crt`
  ("C128 CARTRIDGE", an external function ROM: type 0, or type 4 Magic Desk
  128 with up to 64 16K banks selected at `$DE00`; ChamGUI numbers its chips
  in file order, as VICE reads them) and an internal function ROM
  (`.bin`, Insert cartridge) are found by the C128 KERNAL in C128 mode. Run
  PRG works in both modes: in C64 mode as on the other cores, in C128 mode
  through the core's own PRG loader (which sets the BASIC 7 pointers) with
  `RUN` or `SYS` typed into the C128 keyboard buffer (`$034A`). After a reset
  the C128 first tries to boot from disk, so ChamGUI waits until the screen
  editor is waiting for a key before it types. The memory
  views show C128 RAM bank 0; bank 1 is at `0x010000`, and the ROM overlay
  is C64-only.
- Screen: the 40x25 text screen from RAM (screen page from `$0288`, or any
  address), upper or lower case, reverse characters; no colours (colour RAM
  is I/O). Optional refresh every second. On the C128 core in C128 mode
  "auto" follows the C128 KERNAL: the 40-column screen from `$0A2C`, or, when
  the 80-column screen is the active one (`$D7` bit 7), 80x25 from the VDC RAM
  copy the core keeps at `0x610000` (start from `$0A2E`). That copy gets the
  characters the CPU writes but not the VDC's block fills, so areas cleared
  since the start can still show old characters.
- Mode switching on the C128 core: Run of a C64 BASIC program (`$0801`) in C128
  mode first types `GO64` and answers `Y`; a C128 BASIC program (`$1C01`) in C64
  mode restarts the core, which comes up in C128 mode (ChamGUI waits while it
  looks for a boot disk). The SID player switches to C64 mode the same way.
- Memory: hex view with paging, write bytes, save a range as `.prg` or raw,
  load a file at an address. "ROMs as the CPU sees them" shows BASIC and
  KERNAL ROM where `$01` maps them in, using the ROM copy these cores keep at
  `0x0F0000`.
- Disassembly: 6502 including the common undocumented opcodes; "Where is the
  CPU?" disassembles around the sampled CPU addresses and marks them.
- CPU: the 12 address-bus samples from the debug window at `0x40000000`, the
  value of `$01`, and the most frequent addresses.
- Profiler: reads the CPU samples as fast as USB allows (about 500 reads, 6000
  samples per second) for a few seconds and lists the busiest addresses and
  256-byte pages; double-click an address to disassemble it.
- Monitor (needs a core built with the USB monitor, see below): Break, Step,
  Step over (runs a JSR's subroutine) and Run; four breakpoints, each an exec
  breakpoint or a read, write or access watch; why the CPU stopped (for a
  watch: which instruction read or wrote what); registers and flags, `$01`,
  the top of the stack and a disassembly from the PC. On the C128 core it
  follows the 8502, shows the MMU configuration, and in C128 mode reads the
  code as the MMU maps it. While
  breakpoints are armed ChamGUI checks about once a second and shows when one
  was hit.
- Quick reads wait in a queue; only long jobs (flash, backups) refuse to start
  while something else runs.

The OEM Chameleon core (slot 0, "chameleon beta9r") works too, with two
differences:
- Its C64 RAM is visible over USB only after its menu is left: exit the menu
  to the READY prompt on the C64 first. While the menu runs, USB addresses
  `0x000000-0x0FFFFF` return placeholder bytes (with `chacocmd` as well).
- Restarting it brings the menu back, so ChamGUI does not restart it before
  running a program; it checks for READY instead. It has no CPU samples and no
  ROM copy, so Memory and Disassembly show RAM only.

**SID player** (C64 port, Kawari cart core, C128 cart core: switched to C64 mode with GO64 if needed)
- Plays `.sid` tunes (PSID and RSID) on the C64: open a file, drop one on the
  tab, or pick from a playlist folder (its `.sid` files, with subfolders).
  Shows title, author, released, format and load range; a song selector
  (starts at the tune's start song); Play, Stop, Previous and Next tune.
- PSID: the tune goes into RAM at its load address with a small player stub
  (about 160 bytes). The stub silences the SID (and a second or third SID the
  header names), sets up a raster interrupt or the CIA 1 timer at 60 Hz as
  the song's speed bit says, calls init with the song number and then play
  once per interrupt, with `$01` set as the PSID rules ask when init or play
  sit under BASIC or KERNAL ROM or I/O. A raster tune made for the other video
  standard (a PAL tune on an NTSC C64 or the other way round) is played from
  the CIA timer at its own frame rate, as SIDPlay64 does. A tune with play
  address 0 installs its own interrupt. The stub goes into the free memory
  the header names, else `$C000`, else the first free page from `$0800`; it is
  started by typing `SYS` at READY, and it shows the tune on the C64 screen.
  The stub also points the RAM vectors at `$FFFE`/`$FFFA` at itself, so tunes
  that bank out the KERNAL keep playing, and only starts its interrupt once
  init has returned. Stop asks the stub to silence the SID and reset the C64
  through the KERNAL (a tune may use zero page and `$0200`-`$03FF`, which a
  BASIC warm start would trip over); RAM from `$0400` is kept.
- RSID (and a PSID with play address 0): the stub calls init in the plain C64
  the tune expects (`$01=$37`, interrupts on, as `SYS` would) and then only
  idles in RAM, leaving `$01` alone: such inits often bank out the ROMs and
  play from their own vector at `$FFFE`, so they must not return into BASIC.
  A tune with the C64 BASIC flag is loaded as a BASIC program, its song number
  goes into `$030C` and `RUN` is typed. Stop works the same way; tunes whose
  init never returns, and BASIC tunes, are stopped by restarting the core.
- With the HVSC song-length database (`Songlengths.md5`, Song lengths...) the
  length of each song is shown, and "When a song ends" can go on to the next
  song or the next tune of the playlist; without a known length it uses the
  number of seconds you give.
- By default the core is restarted before each tune (as on the C64 tab),
  because tunes use zero page and other memory freely.

**Assembly64** (searches the Assembly64 database at hackerswithstyle.se,
like the "Assembly 64" search of the Ultimate)
- The same search form as the Ultimate: name, group, handle and event, plus
  the filter lists the server supplies (category, subcategory, repository such
  as CSDb, Gamebase64, HVSC or OneLoad64, file type, rating, year, latest
  additions, sort by and order), plus any further AQL, in pages of 100
  results with group, year, rating, category and date updated. Select a result
  to list its files.
- Double-click a file (Run on the C64): a `.prg` runs as with the C64 tab's
  Run, a disk image or tape (`.t64`, `.tap`) opens its directory to pick a PRG, a `.crt` goes in over
  the USB download port, a `.sid` plays in the SID player. Save to PC, or Save
  to SD card (into a folder you name, with the core0 menu core running).
- Sources: the Source list picks the search service, and Sources... edits the
  list (name, base URL and client id; Add, Update, Remove, Test, Default).
  This follows the `assembly64` list in the Ultimate Community Edition's
  `config/server.json`, and Import UCE server.json... adds its entries (host
  and port become the base URL; an entry whose paths are not laid out like
  Assembly64's is skipped). Every source is spoken to with the same paths
  below its base (`/search/aql/...`, `/search/aql/presets`,
  `/search/entries/...`, `/search/bin/...`). The default source is Assembly64
  (`https://hackerswithstyle.se/leet`) with the client id UCE uses, "Spiffy";
  a client id from an older ChamGUI becomes the default source's. The
  service only answers client ids it knows. ChamGUI sends its own
  User-Agent, never the Ultimate firmware's, and refuses the client id
  "Ultimate". Changing the source clears the filter lists and results (they
  are the source's own) and reads the new source's filters.
- Downloads are kept in memory while ChamGUI runs (the last 40).

**Kawari** (the Kawari cart core, with the Chameleon in a real C64)
- Status: the decoded debug window (CPU samples, `$01`, cartridge lines,
  turbo, real-bus flags and counters, dot-clock PLL, Kawari lock and relocks,
  Kawari register read/write counters and the last register write, NTSC).
- Pause and resume the C64 CPU; read the real keyboard matrix and joysticks.
- Bus: the real-bus trace ring with an address filter, and single reads or
  writes on the real C64 bus.
- Video RAM: hex view of Kawari's 64 KB VRAM, save to file.
- Validation bench: reads and decodes the Kawari 1.20 bench result buffer
  (`$C000-$C7FF`); with the bench's `manifest.json` it shows case names.

**Console**
- Shows (as text or hex) and optionally saves the bytes a core sends to the PC
  on its own through the USB chip's undocumented command `9Eh`. Needs a core
  built with [`hdl/chameleon_usb-tx.patch`](../hdl/chameleon_usb-tx.patch);
  see [docs/USB-MICROCONTROLLER.md](../docs/USB-MICROCONTROLLER.md).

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

**About**
- ChamGUI, chaco (a short SHA256 of `chaco.py`), Python, Tk and hidapi
  versions, and the operating system.
- The Chameleon: USB firmware, SD card in or out, the running slot and core
  (when ChamGUI started it; "core0 menu" when the core0 check found it) and
  the status bytes.
- Whether Assembly64 answers, with the response time, the server and the
  client id; an update check against the ChamGUI releases on GitHub
  (`chamgui-v*` tags); the data folder and its size.
- Copy diagnostics puts all of it on the clipboard as text, for a bug report.
- The Chameleon is read once when the tab is opened and on Refresh (no C64
  RAM read); the network checks and the folder size run in a thread.

## Reading flash stops the core

The Chameleon's USB chip can only read flash with the FPGA held in reset, so
reading the slot list or making a backup stops the running core. When this
program started that core, it starts it again afterwards (setting "Restart the
running core after reading flash"). When it did not, it asks first.

## USB monitor in the core

The monitor is a small addition to the C64 port core (branch `monitor` of
[c64-chameleon64](https://github.com/omnicron-c64/c64-chameleon64)) and to the
Kawari cart core (branch `monitor` of
[kawari-chameleon64](https://github.com/omnicron-c64/kawari-chameleon64)), and the
C128 cart core has it for its 8502 (not the Z80; branch `usb-download` of the
C128 core's tree). The T65
CPU's opcode-fetch signal and registers are compared with up to four
breakpoint addresses. On a hit (or a break request, or the end of a single
step) that opcode fetch still runs, so the previous instruction's results are
in the registers, and then the CPU's clock enable is held low. The instruction
at the break address has not executed; VIC-II, SID, CIAs and the drive keep
running, so a stop is not invisible to timing-sensitive code. Steps can land in
the IRQ handler when an interrupt is pending, as on a real 6510.

A breakpoint can instead watch data accesses (monitor version 2): read, write
or either. The access is recorded (address, data, read or write, and the PC of
the instruction that made it) and the CPU stops at the end of that
instruction, as VICE does. On the Kawari core a stopped CPU also stops driving
the real C64 bus, so a stop does not keep re-reading the real CIAs (a CIA
interrupt register read clears its flags). The C128 core does the same, and
in C128 mode ChamGUI reads the code through the MMU configuration (`$FF00`,
exported at `$8AD`): system ROMs, function ROMs, RAM bank 0 or 1. To make room,
the C128 core with the monitor leaves out its Z80 I/O debug log.

Registers cannot be changed: T65 has no way to load them from outside.

Registers in the USB debug window (`0x40000000 +`). The C128 core has them at
`$880-$89F` (its `$80-$FF` held the Z80 I/O log); the C64 port and Kawari
decode only the low byte, so ChamGUI uses `$880` for all three:

| Offset | Write | Read |
| --- | --- | --- |
| `$80` | 1 break at the next instruction, 2 run, 3 step | bit 0: stopped |
| `$81` | breakpoint enable mask (bit n = breakpoint n) | mask |
| `$82` | | break counter (8 bits, counts every stop) |
| `$83` | modes, 2 bits per breakpoint: 0 exec, 1 read, 2 write, 3 either (v2) | modes |
| `$8C` | | why it stopped: 1 breakpoint, 2 break, 3 step, 4 watch (v2) |
| `$84-$8B` | breakpoints 0-3, low byte first | breakpoints |
| `$8E/$8F` | | `$4D` ('M'), monitor version (2) |
| `$90/$91` | | PC of the last stop |
| `$92-$96` | | A, X, Y, S, P (live; valid while stopped) |
| `$97` | | CPU port `$01` |
| `$98/$99` | | live T65 PC |
| `$9A/$9B` | | watch: address of the access (v2) |
| `$9C` | | watch: data read or written |
| `$9D` | | watch: bit 0 = write |
| `$9E/$9F` | | watch: PC of the instruction that made the access |

## USB file download in the core

The C64 port and Kawari cart core (branch `monitor`) and the C128 cart core
(branch `usb-download` of the C128 core's tree) let USB feed a file to the
core's own file loader, the one the OSD uses, so a `.crt` is parsed and
banked exactly as when it is loaded from the SD card. While a download is open
it replaces the OSD loader's signals; a CRT download holds the machine in
reset, and closing it attaches the cartridge and restarts it.

The registers are at `$8A0` in the USB debug window. The C64 port and Kawari
decode only the low byte, so they also answer at `$A0`; the C128 core needs the
`$8A0` address.

| Offset | Write | Read |
| --- | --- | --- |
| `$8A0` | open a download with this file index (2 = CRT, 6 = C128 internal function ROM, `$42` = PRG, `$C2` = REU) | bit 0 open, bit 1 cartridge attached |
| `$8A1` | close the download | file index |
| `$8A2` | detach the cartridge | |
| `$8A4-$8A6` | | bytes received |
| `$8A8/$8A9` | | live ROML 8K block: SDRAM address >> 13 (version 2) |
| `$8AA/$8AB` | | live ROMH 8K block |
| `$8AC` | | C128 core: bit 7 = C128 core, bit 6 = C64 mode, bit 0 = the cartridge is a C128 cartridge |
| `$8AD` | | C128 core: MMU configuration register (`$FF00`) |
| `$8AE/$8AF` | | `$44` ('D'), version (2) |
| `$1000-$1FFF` | the file's bytes, in order (address ignored) | |

C64 RAM reads over USB wait while a download is open. A 16 KB cartridge takes
about a second. ChamGUI uses the CRT index, the function ROM index and, in
C128 mode, the PRG index.

On the Chameleon V1 (EP3C25), with the monitor (version 2) and download port
version 2, the C64 port uses 23,872 of 24,624 logic elements, the Kawari cart
core 24,343, and the C128 cart core 23,335 (without its Z80 I/O log; the
download port alone, with the log, took 24,145, and the monitor added to that
did not route).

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
| `slot_list.json` | the last slot list, shown at start-up with the time it was read or changed |
| `history.jsonl` | one line per action |
| `settings.json` | check boxes, folders and the Assembly64 sources (`a64_sources`, `a64_source`) |
| `sd_mirror.json` | the copy of the SD card on the PC: folder, card folder, and per file its size, date and what is on the card |

## Code

| File | Content |
| --- | --- |
| `device.py` | background worker thread that owns the USB connection and runs one job at a time; flash helpers |
| `store.py` | backups, index, history and settings |
| `library.py` | build library, fingerprints, slot state |
| `c64.py` | disk images, PRG loading and start, ROM view, CPU samples, 6502 disassembler |
| `c64tab.py` | the C64 tab (with the profiler and the USB disk), and the disk and tape directory window |
| `tape.py` | `.t64` containers, and `.tap` decoding (KERNAL format, Turbo Tape 250, turbo loader detection) |
| `kawaritab.py` | the Kawari tab |
| `consoletab.py` | the Console tab |
| `sdtab.py` | the SD card tab (core0 menu core), with the PC copy panel and the Sync to SD window |
| `mirror.py` | the copy of the SD card on the PC: manifest, sorted saving, what to sync |
| `hostlink.py` | heartbeat and slot-start requests between ChamGUI and the core0 menu |
| `sid.py` | `.sid` files, the PSID player stub (a tiny 6502 assembler), loading and stopping tunes, HVSC song lengths |
| `sidtab.py` | the SID player tab |
| `assembly64.py` | client for the Assembly64 API (search, presets, an item's files, download); sources and UCE `server.json` import |
| `a64tab.py` | the Assembly64 tab and the sources window |
| `abouttab.py` | the About tab (versions, device, Assembly64 and update checks, diagnostics) |
| `app.py` | the window |

## Tested

On a Chameleon V1 with USB firmware 10h, Windows 10, Python 3.10: slot list,
start, slot backup, automatic backup followed by flash and verify of a 1 MB
slot (about 3 minutes), import of a full backup, device status; filling the
library from a full backup (16 cores), identifying all 16 slots, full check of
a slot, flashing a revision from the library; on the C64 port core a BASIC
program (RUN), machine code (SYS without reset) and a PRG picked from a `.d81`,
screen, memory with ROMs, disassembly and CPU samples; on the Kawari core and
the OEM core (Beta 9r, after leaving its menu) a BASIC program; on the Kawari
core the status, pause/resume, keyboard, bus trace and read, VRAM, bench
result check, and the profiler; the console on the `9Eh` test core (3986 bytes
in 2 seconds, no gaps); the monitor on the C64 port core with the monitor
(break at READY, single steps including into the IRQ handler, a breakpoint hit
three times in a loop with the expected registers, step over a JSR); on the
same core, cartridges over USB: an 8 KB cartridge and a two-bank Magic Desk
cartridge (bank switching seen by the cartridge's own code), each sent,
checked and running, then removed back to READY, and a break inside the
cartridge with its code disassembled; monitor version 2 on both the C64 port
and the Kawari cart core (on a real C64): write, read and access watches on a
test loop with the right instruction, data and stop address, a write watch on
an address that is only read not stopping, an exec breakpoint, a read watch
on CIA 1's `$DC0D` stopping in the KERNAL IRQ handler, and a write watch set
from the Monitor tab; download port version 2 on the C64 port and the Kawari
cart core: the Magic Desk cartridge stopped by a breakpoint while bank 1 was
selected, with the live ROML bank and the memory view showing bank 1, then
bank 0 again when running; on the C128 cart core: a BASIC 7 program loaded
with the core's PRG loader and RUN typed in C128 mode, a C64 cartridge
starting in C64 mode (live banks shown) and its removal back to C128 mode,
a C128 cartridge (`C128 CARTRIDGE` header) and an internal function ROM
each started by the KERNAL's function ROM scan, and a four-bank Magic Desk
128 cartridge reading a marker from each of its banks; the monitor on the
C128 cart core: in C128 mode break at READY (the code read through the MMU
matching the KERNAL ROM), steps into the IRQ entry, an exec breakpoint, read
and write watches on a test loop (a write watch on an address that is only read
not stopping), a read watch on `$DC0D` stopping in the C128 KERNAL IRQ handler,
and a write watch set from the Monitor tab; in C64 mode (a C64 cartridge) an
exec breakpoint in the cartridge and a step.

The SID player on the Kawari cart core (PAL C64), each tune started from
READY and stopped back to READY: PSID raster tunes at 50 Hz (Commando, Ghouls
'n' Ghosts song 5, Bodyslam under the KERNAL, Ark Pandora with init under
BASIC ROM, Licence to Kill filling `$C000-$CFFF` so the stub went to `$0800`),
CIA-timed songs at 60 Hz (Lazy Jones songs 2-7, Split Personalities loading
at `$07FC`), an NTSC raster tune (Sky Shark) played from the CIA timer at
59.9 Hz, RSID tunes running their own interrupt with the ROMs banked out
(Better Late Than Never, Antics Chip War) and through the KERNAL (Great Giana
Sisters song 3); from the tab: restart, play, song change, auto-advance to the
next song, play-call counter and Stop. The Assembly64 tab against the live
service: filters, search with name, group, type, repository and year, an
item's files, downloads (a 256 KB `.crt`, `.sid` files) and Play SID handing a
tune to the SID player. On the C128 cart core (slot 15, with the download
port and monitor): Screen "auto" in C128 mode (40 columns from `$0400`, then 80
columns from the VDC RAM copy after ESC X), a C64 BASIC program run from C128
mode (GO64), a C128 BASIC program run from C64 mode (restart into C128 mode),
and the SID player started in C128 mode (GO64, then Commando at 50 Hz and Stop
back to READY). On the C64 port core (slot 7, with the monitor): 11
PSID tunes (Commando, Lazy Jones, Sky Shark, Bodyslam, Ark Pandora, Licence to
Kill, Split Personalities, Ghouls 'n' Ghosts, Gazza 2, Enduro Racer, Lazer-Force)
played back to back, each at its rate and stopped to READY; the RSIDs Better
Late Than Never, Antics Chip War and Great Giana Sisters; the BASIC RSID
Telengard; and the SID tab (restart, songs, auto-advance, Stop).

Assembly64 Run on the hardware (search, pick the file, Run): the C64 PRG
1nvader and the cartridge Shelter, as Magic Desk and as EasyFlash, start on
the C64 port core (slot 7) and the Kawari cart core (slot 13); on Kawari the
Magic Desk Shelter stops at its title screen (a bitmap, waiting for SPACE or
fire). On the C128 cart core (slot 15): the C128 PRG LogiTrumps VS Joy runs in
C128 mode, 1nvader runs after GO64, and the Magic Desk Shelter starts in C64
mode. The only C128 cartridge on Assembly64, C128 Device Manager 1.99 (a
1541 Ultimate II tool, hardware type 1 in its header), is sent and attached
but crashes the C128, also with the type set to 0. Disk images from Assembly64
on the C64 port core: the single-file game Memory 64 (Blazon) runs from its
`.d64`; Shelter's `.d64` LOADER starts and then waits for its STORY file from
the drive, as expected with no image mounted. USB disk on the Kawari cart core (slot 13): Mount +
LOAD after a restart loads and runs the 131-block Kawari Christmas film from its
`.d64`; a mounted image lists with `LOAD"$"`, a SAVE from BASIC marks it
modified, and Eject offers to save it first; the saved file holds the new file. Save to SD card from Assembly64 (core0 menu core
v0.3, slot 2): a `.crt`, a `.d64` and a `.sid` written into a new folder read
back identical.

Core0 menu hand-off, ChamGUI side (core0 v0.3 in slot 2, with the menu's
request bytes written by a test script, since the menu does not send them yet):
the heartbeat counts and the host flag is set; a request for slot 0 is
refused, one with the option off is answered "off", and one for slot 7 starts
the C64 port core, which comes up at READY. Not yet tested: the menu side.

Tapes: 1,992 `.t64` files from a GameBase collection (every tenth) all read,
with 1 to 11 files each. Of 136 `.tap` files from the same collection, 66 are
all KERNAL format and decode (with sequential files, end-of-tape markers in the
middle of a tape and files with no name), 3 decode as KERNAL loader plus Turbo
Tape 250 files with matching checksums, and the other 67 are refused as turbo
tapes. A KERNAL tape written by `tape.kernal_tap` reads back the same. On the
Kawari cart core (slot 13): a BASIC program from a two-file `.t64`, one from a
KERNAL `.tap` and one from a Turbo Tape 250 `.tap` (Risiko!) each read back
identical from C64 RAM and run.

About tab (from source, Kawari cart core running): all fields filled in, the
USB firmware (10h) and SD card read once on opening, the running core shown as
slot 13 with its name after ChamGUI started it, Assembly64 reachable in
about 0.9 s, the update check finding `chamgui-v1.1` on GitHub (and saying a
1.1 build is up to date and a 1.0 build out of date), and Copy diagnostics
filling the clipboard.

Assembly64 sources (with a fresh data folder holding only an old-style client
id, which became the default source's): Import UCE server.json with the UCE
source's own `config/server.json` added "Assembly64 (2)"
(`http://hackerswithstyle.se/leet`, port 80 as UCE has it); switching to it
read its filters, a search for "snake 64" with type `t64` found Snake 64 +,
and Run opened its `SNAKE64.T64` in the tape window and started it on the
Kawari cart core (slot 13), its title screen running. Both sources and the
choice were in `settings.json` afterwards. A client id "Ultimate" is
refused.

SD card copy on the PC (core0 menu core v0.3, slot 2, card folder
`/chamgui-mirror-test`, removed afterwards): a first sync of two new files
(read back identical); then an Assembly64 download saved by the auto-save
into `Games/CRT/`, a changed `.prg` and a deleted `.sid`, synced through the
Sync to SD window with deleting ticked (the question asked once): the new
file on the card, the changed one replaced and the deleted one gone; then,
with the manifest forgotten, a sync that found both files already on the card
with the same size and sent nothing.

## Planned

Nothing at the moment.
