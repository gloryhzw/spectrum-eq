# One-shot trial: install, test the device, collect the APO log, auto-uninstall if the device broke.
param([ValidateSet('MFX', 'EFX', 'SFX', 'GFX')][string]$Slot = 'MFX', [switch]$KeepOnFailure)
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$out = Join-Path $here 'try.log'
$admin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $admin) {
    Remove-Item $out -ErrorAction SilentlyContinue          # never report an older run's result
    try {
        $p = Start-Process powershell -Verb RunAs -Wait -PassThru -WindowStyle Hidden -ArgumentList @(
            '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', "`"$($MyInvocation.MyCommand.Path)`"", '-Slot', $Slot)
    } catch { 'RESULT: CANCELLED (UAC prompt declined)'; exit 2 }
    if (Test-Path $out) { Get-Content $out -Encoding utf8 } else { 'RESULT: FAILED (no log written)' }
    exit $p.ExitCode
}
$log = 'C:\ProgramData\AudioFilterEQ\apo.log'
$check = @'
import sys, numpy as np, pyaudiowpatch as pa
p = pa.PyAudio(); w = p.get_host_api_info_by_type(pa.paWASAPI)
d = p.get_device_info_by_index(w["defaultOutputDevice"])
print("device:", repr(d["name"]), d["maxOutputChannels"], "ch", d["defaultSampleRate"], "Hz")
if not d["maxOutputChannels"]: sys.exit(1)
s = p.open(format=pa.paFloat32, channels=2, rate=int(d["defaultSampleRate"]), output=True, output_device_index=d["index"])
s.write(np.zeros((4800, 2), np.float32).tobytes()); s.close(); print("stream: ok")
'@
$checkFile = Join-Path $env:TEMP 'afx_check.py'
Set-Content $checkFile $check -Encoding utf8
$res = @()
Remove-Item $log -ErrorAction SilentlyContinue
$res += "== install ($Slot)"
$res += & powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $here 'install.ps1') -Slot $Slot
Start-Sleep 3
$res += "== device check"
$res += & python $checkFile
$ok = $LASTEXITCODE -eq 0
$res += "== apo.log"
$res += if (Test-Path $log) { Get-Content $log } else { '(no log: the DLL was never loaded)' }
if (-not $ok -and -not $KeepOnFailure) {
    $res += "== device broken -> uninstall"
    $res += & powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $here 'uninstall.ps1')
    $res += & python $checkFile
}
$res += "RESULT: " + $(if ($ok) { 'WORKING' } else { 'FAILED (restored)' })
$res | Set-Content $out -Encoding utf8
exit $(if ($ok) { 0 } else { 1 })
