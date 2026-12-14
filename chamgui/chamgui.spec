# PyInstaller spec for ChamGUI, used by build_windows.ps1, build_linux.sh and
# .github/workflows/chamgui_macos.yml.
#   Windows: dist/ChamGUI.exe     Linux: dist/chamgui     macOS: dist/ChamGUI.app
# CHAMGUI_TARGET_ARCH (macOS only): x86_64 or arm64.
import os
import sys

from PyInstaller.utils.hooks import collect_all

root = os.path.abspath(os.path.join(SPECPATH, '..'))  # noqa: F821 (set by PyInstaller)
datas, binaries, hidden = [], [], ['chaco', 'kwt_decode', 'hid']
try:
    import tkinterdnd2  # noqa: F401  optional: drag and drop of files
    d, b, h = collect_all('tkinterdnd2')
    datas += d
    binaries += b
    hidden += h
except ImportError:
    print('tkinterdnd2 is not installed: building without drag and drop')

a = Analysis([os.path.join(root, 'run_chamgui.py')],  # noqa: F821
             pathex=[root, os.path.join(root, 'chaco')],
             binaries=binaries, datas=datas, hiddenimports=hidden,
             excludes=['py65'])
pyz = PYZ(a.pure)  # noqa: F821

if sys.platform == 'darwin':
    exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name='ChamGUI',  # noqa: F821
              console=False, target_arch=os.environ.get('CHAMGUI_TARGET_ARCH') or None)
    coll = COLLECT(exe, a.binaries, a.datas, name='ChamGUI')  # noqa: F821
    app = BUNDLE(coll, name='ChamGUI.app',  # noqa: F821
                 bundle_identifier='io.github.omnicron-c64.chamgui')
else:
    exe = EXE(pyz, a.scripts, a.binaries, a.datas, [],  # noqa: F821
              name='ChamGUI' if sys.platform == 'win32' else 'chamgui',
              console=False, upx=False)
