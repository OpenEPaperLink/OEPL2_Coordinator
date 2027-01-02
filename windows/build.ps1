# SPDX-License-Identifier: AGPL-3.0-or-later
# Builds the Windows installer: windows\dist\OEPL2-Coordinator-Setup-<version>.exe (unsigned).
#
#   pwsh windows\build.ps1            (on Windows, with Python 3.14 as `python` or in $env:PYTHON, and Inno Setup 6)
#
# What goes in (windows\build\, then the installer):
#   python\    the official embeddable Python (python.org), with the coordinator's packages in Lib\site-packages
#   app\       the coordinator (coordinator\, third_party\, the license files)
#   oepl2-service.exe + .xml   WinSW (MIT), which runs it as a Windows service
# The downloads are pinned by their SHA-256. CI (.github/workflows/windows.yml) runs this on every push.
param([string]$Version = "")
$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"  # (Invoke-WebRequest is slow with its progress bar)

$PyVersion = "3.14.11"
$PySha256 = "52b9775fe08eb7344068fb2ea161482cd78fdccbbe921603271cd60aaaec5964"
$WinSWVersion = "2.15.0"
$WinSWSha256 = "224bc2a25e9a7897cd465fa77e1e042d8fe317e48ab45c6f8ae1f15452f8f99a"

$Here = $PSScriptRoot
$Root = Split-Path $Here
if (-not $Version) {
    $Version = (Select-String -Path "$Root\coordinator\version.py" -Pattern '^VERSION = "([^"]+)"').Matches[0].Groups[1].Value
}
$Build = "$Here\build"
$Cache = "$Here\cache"
Write-Host "OEPL2 Coordinator $Version, Python $PyVersion, WinSW $WinSWVersion"
if (Test-Path $Build) { Remove-Item -Recurse -Force $Build }
New-Item -ItemType Directory -Force -Path "$Build\python", "$Build\app", $Cache | Out-Null

function Get-Pinned($Url, $Sha256, $File) {
    $path = "$Cache\$File"
    if (-not (Test-Path $path) -or (Get-FileHash $path -Algorithm SHA256).Hash -ne $Sha256.ToUpper()) {
        Write-Host "download $Url"
        Invoke-WebRequest -Uri $Url -OutFile $path
    }
    $got = (Get-FileHash $path -Algorithm SHA256).Hash
    if ($got -ne $Sha256.ToUpper()) { throw "$File`: SHA-256 $got, expected $Sha256" }
    return $path
}

# 1. Python, embeddable. Its ._pth file decides sys.path (PYTHONPATH is ignored): the standard library, the
#    packages, the coordinator, and `import site`.
$zip = Get-Pinned "https://www.python.org/ftp/python/$PyVersion/python-$PyVersion-embed-amd64.zip" $PySha256 "python-$PyVersion-embed-amd64.zip"
Expand-Archive -Path $zip -DestinationPath "$Build\python"
$pth = Get-ChildItem "$Build\python\python3*._pth" | Select-Object -First 1
$zipName = (Get-ChildItem "$Build\python\python3*.zip" | Select-Object -First 1).Name
Set-Content -Path $pth.FullName -Encoding ascii -Value @($zipName, ".", "Lib\site-packages", "..\app\coordinator", "import site")

# 2. The packages, installed by a full Python of the same version into the embeddable one's site-packages
$pyMinor = ($PyVersion -split "\.")[0..1] -join "."
$fullPy = if ($env:PYTHON) { $env:PYTHON } else { "python" }
$got = & $fullPy -c "import sys; print('%d.%d' % sys.version_info[:2])"
if ($got -ne $pyMinor) { throw "$fullPy is Python $got; the packages must be installed by Python $pyMinor (set PYTHON)" }
& $fullPy -m pip install --disable-pip-version-check --no-compile --target "$Build\python\Lib\site-packages" -r "$Root\requirements.txt"
if ($LASTEXITCODE) { throw "pip install failed" }

# 3. The coordinator
Copy-Item -Recurse "$Root\coordinator" "$Build\app\coordinator"
Remove-Item -Recurse -Force "$Build\app\coordinator\tests" -ErrorAction SilentlyContinue
Copy-Item -Recurse "$Root\third_party" "$Build\app\third_party"
Get-ChildItem -Recurse -Directory -Filter "__pycache__" "$Build\app" | Remove-Item -Recurse -Force
Copy-Item "$Root\LICENSE", "$Root\AUTHORS.md", "$Root\README.md", "$Root\CHANGELOG.md" "$Build\app\"

# 4. Compile to .pyc with the embeddable Python itself (a faster first start; checks that it can import things)
& "$Build\python\python.exe" -m compileall -q "$Build\app\coordinator" "$Build\python\Lib\site-packages" | Out-Null
& "$Build\python\python.exe" -c "import aiohttp, cryptography, PIL, serial, esptool, version; print('imports ok, coordinator', version.VERSION)"
if ($LASTEXITCODE) { throw "the embeddable Python can't import the coordinator's packages" }

# 5. WinSW: the service wrapper, renamed so the service's files sit together (oepl2-service.exe + .xml)
$winsw = Get-Pinned "https://github.com/winsw/winsw/releases/download/v$WinSWVersion/WinSW-x64.exe" $WinSWSha256 "WinSW-x64-$WinSWVersion.exe"
Copy-Item $winsw "$Build\oepl2-service.exe"
Copy-Item "$Here\oepl2-service.xml" "$Build\oepl2-service.xml"
Copy-Item "$Here\WinSW-LICENSE.txt" "$Build\WinSW-LICENSE.txt"

# 6. The installer
$iscc = (Get-Command ISCC.exe -ErrorAction SilentlyContinue).Source
if (-not $iscc) { $iscc = "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe" }
if (-not (Test-Path $iscc)) { throw "Inno Setup 6 (ISCC.exe) not found" }
& $iscc "/DAppVersion=$Version" "$Here\installer.iss"
if ($LASTEXITCODE) { throw "ISCC failed" }
Get-ChildItem "$Here\dist\*.exe" | ForEach-Object { "{0}  {1:N0} bytes  SHA-256 {2}" -f $_.Name, $_.Length, (Get-FileHash $_ -Algorithm SHA256).Hash }
