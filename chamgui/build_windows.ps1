# Build ChamGUI.exe on Windows (needs Python 3.8+ from python.org, with tcl/tk).
#   powershell -ExecutionPolicy Bypass -File chamgui\build_windows.ps1
# PyInstaller, hidapi and tkinterdnd2 go into a private virtual environment
# (.venv-chamgui in the repository folder). The result is dist\ChamGUI.exe.
$ErrorActionPreference = 'Stop'
Set-Location (Join-Path $PSScriptRoot '..')
function Invoke-Checked { & $args[0] $args[1..($args.Count - 1)]; if ($LASTEXITCODE) { throw "failed: $args" } }

if (-not (Test-Path .venv-chamgui)) { Invoke-Checked python -m venv .venv-chamgui }
$py = '.\.venv-chamgui\Scripts\python.exe'
Invoke-Checked $py -m pip install --upgrade pip pyinstaller hidapi
& $py -m pip install tkinterdnd2
if ($LASTEXITCODE) { Write-Host 'tkinterdnd2 not available: building without drag and drop' }
Invoke-Checked $py -m PyInstaller --clean --noconfirm chamgui\chamgui.spec

$report = Join-Path $env:TEMP 'chamgui-selftest.txt'
Remove-Item $report -ErrorAction SilentlyContinue
Start-Process -Wait .\dist\ChamGUI.exe -ArgumentList '--selftest', "`"$report`""
Get-Content $report
Write-Host "Built: $((Resolve-Path .\dist\ChamGUI.exe).Path)"

# Optional: the installer (dist\ChamGUI-<version>-setup.exe), when Inno Setup 6 is
# installed (winget install JRSoftware.InnoSetup, or https://jrsoftware.org/isinfo.php).
# The version comes from chamgui/__init__.py (set CHAMGUI_VERSION to override it).
$iscc = @((Get-Command ISCC.exe -ErrorAction SilentlyContinue).Source,
          "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe",
          "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe",
          "$env:ProgramFiles\Inno Setup 6\ISCC.exe") | Where-Object { $_ -and (Test-Path $_) } | Select-Object -First 1
if ($iscc) {
    $ver = if ($env:CHAMGUI_VERSION) { $env:CHAMGUI_VERSION } else {
        (Select-String -Path chamgui\__init__.py -Pattern "__version__ = '(.+)'").Matches[0].Groups[1].Value }
    Invoke-Checked $iscc /Q "/DAppVersion=$ver" chamgui\installer\ChamGUI.iss
    Write-Host "Installer: $((Resolve-Path .\dist\ChamGUI-$ver-setup.exe).Path)"
} else {
    Write-Host 'Inno Setup 6 not found: skipping the installer (dist\ChamGUI.exe is ready to use on its own).'
}
