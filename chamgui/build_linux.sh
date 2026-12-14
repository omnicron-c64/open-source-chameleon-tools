#!/bin/sh
# Build a single-file ChamGUI binary on Linux.
#
#   sh chamgui/build_linux.sh          install what is needed, then build dist/chamgui
#   sh chamgui/build_linux.sh --run    just install Python + tkinter + hidapi and start ChamGUI (no build)
#   sh chamgui/build_linux.sh --udev   install a udev rule so ChamGUI can use the Chameleon without root
#
# Works with apt (Debian, Ubuntu, Mint, Raspberry Pi OS), dnf (Fedora, RHEL,
# Rocky, Alma), pacman (Arch, Manjaro), zypper (openSUSE) and apk (Alpine).
# Packages are installed with sudo when they are missing; PyInstaller, hidapi
# and tkinterdnd2 go into a private virtual environment (.venv-chamgui) in the
# repository folder.
set -e
cd "$(dirname "$0")/.."

SUDO=""
[ "$(id -u)" -ne 0 ] && command -v sudo >/dev/null 2>&1 && SUDO="sudo"

RULE=/etc/udev/rules.d/70-chameleon.rules
if [ "$1" = "--udev" ]; then
    # The Chameleon is a USB HID device, VID 18d8 PID 201d. hidapi uses hidraw
    # or libusb depending on the build, so the rule covers both.
    printf '%s\n' \
        '# Turbo Chameleon 64 (USB HID): access for logged-in users' \
        'SUBSYSTEM=="hidraw", ATTRS{idVendor}=="18d8", ATTRS{idProduct}=="201d", MODE="0660", TAG+="uaccess"' \
        'SUBSYSTEM=="usb", ATTR{idVendor}=="18d8", ATTR{idProduct}=="201d", MODE="0660", TAG+="uaccess"' \
        | $SUDO tee "$RULE" >/dev/null
    $SUDO udevadm control --reload-rules && $SUDO udevadm trigger || true
    echo "Installed $RULE. Unplug and replug the Chameleon's USB cable."
    exit 0
fi

have_tk() { python3 -c 'import tkinter' >/dev/null 2>&1; }
have_venv() { python3 -c 'import venv, ensurepip' >/dev/null 2>&1; }

install_pkgs() {
    if command -v apt-get >/dev/null 2>&1; then
        $SUDO apt-get update
        $SUDO apt-get install -y python3 python3-tk python3-venv python3-pip binutils
    elif command -v dnf >/dev/null 2>&1; then
        $SUDO dnf install -y python3 python3-tkinter python3-pip binutils
    elif command -v pacman >/dev/null 2>&1; then
        $SUDO pacman -S --needed --noconfirm python tk python-pip binutils
    elif command -v zypper >/dev/null 2>&1; then
        $SUDO zypper install -y python3 python3-tk python3-pip binutils
    elif command -v apk >/dev/null 2>&1; then
        $SUDO apk add python3 py3-tkinter py3-pip binutils
    else
        echo "Unknown package manager: install Python 3, tkinter and venv yourself, then run this again."
        exit 1
    fi
}

if ! command -v python3 >/dev/null 2>&1 || ! have_tk || ! have_venv; then
    echo "Installing Python 3 / tkinter ..."
    install_pkgs
fi

[ -d .venv-chamgui ] || python3 -m venv .venv-chamgui
. .venv-chamgui/bin/activate
pip install --upgrade pip hidapi
pip install tkinterdnd2 || echo "tkinterdnd2 not available: no drag and drop"

if [ "$1" = "--run" ]; then
    exec python run_chamgui.py
fi

pip install pyinstaller
pyinstaller --clean --noconfirm chamgui/chamgui.spec
deactivate
./dist/chamgui --selftest
[ -f "$RULE" ] || echo "To use the Chameleon without root, run: sh chamgui/build_linux.sh --udev"
echo
echo "Built: $(pwd)/dist/chamgui"
