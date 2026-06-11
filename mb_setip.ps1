# mb_setip.ps1 — re-point mb_lan.exe at a server IP with NO Python on the client.
#
# The UberNet base URL is a hardcoded string literal in the exe, baked at build time as a
# FIXED-WIDTH 32-byte NUL-padded slot (see wdbg/patch_url_permanent.py §Patch 1). Because
# the slot is fixed-width, the URL bytes and the 4-byte length immediate live at CONSTANT
# file offsets, so a different LAN server can be selected by overwriting just those bytes —
# byte-for-byte identical to a full re-bake (validated on the build host). mb_lan.bat calls
# this with the IP the user types.
#
# This is a REFERENCE copy; build_lan_client.sh regenerates it into the game dir with the
# offsets below substituted from patch_url_permanent.py (URLSLOT_FILEOFF / URLSIZE_FILEOFF /
# URL_CAP), so it always matches the exe it ships with. If you edit the cave layout in the
# patcher, rebuild with build_lan_client.sh rather than hand-editing these constants.
param([Parameter(Mandatory=$true)][string]$Ip)
$ErrorActionPreference = 'Stop'
$dir  = Split-Path -Parent $MyInvocation.MyCommand.Path
$exe  = Join-Path $dir 'mb_lan.exe'

# --- binary offsets (file, decimal) — keep in sync with patch_url_permanent.py ----
$SLOT    = 5184459      # 0x4f1bcb  URLSLOT_FILEOFF  : start of the 32-byte URL slot
$SIZEOFF = 5184434      # 0x4f1bb2  URLSIZE_FILEOFF  : the 4-byte LE length immediate
$CAP     = 32           # URL_CAP   : fixed slot width (= the heap buffer's 32-byte alloc)

$url = "http://${Ip}:8080/"
$ub  = [System.Text.Encoding]::ASCII.GetBytes($url)
if ($ub.Length -gt ($CAP - 1)) {
    throw "server URL too long ($($ub.Length) > $($CAP-1)): $url"
}
$slot = New-Object byte[] $CAP                       # zero-filled = NUL padding
[Array]::Copy($ub, $slot, $ub.Length)

if (-not (Test-Path $exe)) { throw "mb_lan.exe not found next to this script ($exe)" }
$fs = [System.IO.File]::Open($exe, 'Open', 'ReadWrite')
try {
    $fs.Seek($SLOT,    'Begin') | Out-Null; $fs.Write($slot, 0, $CAP)
    $fs.Seek($SIZEOFF, 'Begin') | Out-Null; $fs.Write([BitConverter]::GetBytes([uint32]$ub.Length), 0, 4)
} finally {
    $fs.Close()
}

# Remember the IP so mb_lan.bat offers it as the default next time.
Set-Content -Path (Join-Path $dir 'mb_server_ip.txt') -Value $Ip -NoNewline
Write-Host "mb_lan.exe now points at $url"
