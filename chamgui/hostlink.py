"""USB start hand-off between ChamGUI and the core0 menu core.

With the USB cable in, a core the menu starts by itself only gives a black screen, while
the same slot started over USB works. So ChamGUI tells the menu it is there, and the menu
asks ChamGUI to start the slot instead of starting it.

Mailbox bytes (in the core0 mailbox, USB address 0x00000000; see firmware/usbfs.h):
  070  u8  host heartbeat: ChamGUI adds 1 about every 0.5 s while it is connected
  071  u8  host flags: bit 0 = the host starts slots on request (ChamGUI writes 1, or 0
           when the option is off)
  072  u8  request sequence: the menu adds 1 to ask for a start (write 073 first)
  073  u8  requested slot (1-15)
  074  u8  answer sequence: ChamGUI sets it to the request sequence when it has handled it
  075  u8  answer: 0 = starting the slot now, 1 = refused (slot 0 or out of range),
           2 = the option is off in ChamGUI
The menu treats the host as present while 070 has changed in the last 3 s and 071 bit 0
is set; otherwise it starts cores itself as before. After a request it shows
"Starting slot N over USB" and waits: on answer 0 the FPGA is reconfigured by the host;
any other answer, or none within 3 s, is shown as an error, and the menu withdraws the
request (it sets 074 = 072 itself). ChamGUI only writes these bytes while the mailbox
starts with the "CORE0" signature, so other cores' RAM is never touched.

A request found on the first tick of a USB connection was made while ChamGUI was not
listening; the menu has given up on it, so it is answered as refused and not started.
"""

SIG = b'CORE0'
LINK = 0x70
ANS_START, ANS_REFUSED, ANS_OFF = 0, 1, 2


def tick(ch, beat, enabled, fresh=False):
    """One heartbeat. Returns None when the core0 menu is not running, else a dict with
    'slot' set when the menu asked for a slot that should now be started. fresh = first
    tick on this USB connection: a request already waiting is stale and is not started."""
    if ch.read_mem(0, len(SIG)) != SIG:
        return None
    req_seq, slot, ans_seq = ch.read_mem(LINK + 2, 3)
    ch.write_mem(LINK, bytes([beat & 0xFF, 1 if enabled else 0]))
    if req_seq == ans_seq:
        return {'slot': None}
    if fresh:
        ans = ANS_REFUSED
    elif not enabled:
        ans = ANS_OFF
    elif not 1 <= slot <= 15:
        ans = ANS_REFUSED
    else:
        ans = ANS_START
    ch.write_mem(LINK + 5, bytes([ans]))
    ch.write_mem(LINK + 4, bytes([req_seq]))     # answer sequence last
    return {'slot': slot if ans == ANS_START else None, 'asked': slot, 'answer': ans, 'stale': fresh}
