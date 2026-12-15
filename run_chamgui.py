"""Start ChamGUI. Entry point for the PyInstaller builds; `python -m chamgui` does the same.

`--selftest [file]` imports everything the window needs, writes a short report
(to the file, or to stdout) and exits without opening a window. The build
scripts use it to check a binary on machines without a display.
`run_chamgui.py FILE` opens a .prg/.d64/.d71/.d81/.g64/.crt in the C64 tab or
plays a .sid (used by the installer's "Open with ChamGUI").
"""
import os
import sys

if not getattr(sys, 'frozen', False):
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), 'chaco'))


def selftest(out):
    import platform
    import tkinter
    import hid
    import chaco
    import kwt_decode  # noqa: F401
    from chamgui import (a64tab, app, assembly64, c64, c64tab, consoletab, hostlink, kawaritab, library,  # noqa: F401
                         sdtab, sid, sidtab)
    try:
        import tkinterdnd2  # noqa: F401
        dnd = 'yes'
    except ImportError:
        dnd = 'no'
    lines = [
        'ChamGUI self-test: OK',
        f'python {platform.python_version()} {platform.machine()} {sys.platform}',
        f'tk {tkinter.TkVersion}, hid {getattr(hid, "__file__", "?")}',
        f'chaco VID/PID {chaco.VID:04X}:{chaco.PID:04X}, drag and drop: {dnd}',
    ]
    text = '\n'.join(lines) + '\n'
    if out:
        with open(out, 'w') as fh:
            fh.write(text)
    elif sys.stdout:
        sys.stdout.write(text)


if __name__ == '__main__':
    if len(sys.argv) > 1 and sys.argv[1] == '--selftest':
        selftest(sys.argv[2] if len(sys.argv) > 2 else None)
        sys.exit(0)
    from chamgui.app import main
    main()
