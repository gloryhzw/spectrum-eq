# Remove AudioFilter EQ and restore the device exactly as install.ps1 found it (from state.json).
# Self-elevates. If sound is broken: right-click > Run with PowerShell, or run from any shell.
$ErrorActionPreference = 'Stop'
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$logFile = Join-Path $here 'uninstall.log'

$admin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $admin) {
    Remove-Item $logFile -ErrorAction SilentlyContinue      # never report an older run's result
    try {
        $p = Start-Process powershell -Verb RunAs -Wait -PassThru -WindowStyle Hidden -ArgumentList @(
            '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', "`"$($MyInvocation.MyCommand.Path)`"")
    } catch { 'CANCELLED (UAC prompt declined)'; exit 2 }
    if (Test-Path $logFile) { Get-Content $logFile } else { 'FAILED (no log written)' }
    exit $p.ExitCode
}

Start-Transcript -Path $logFile -Force | Out-Null
try {
    $clsid = '{CCA7328E-7061-402F-8638-ED43D90CA155}'
    $stateFile = Join-Path $here 'state.json'
    if (-not (Test-Path $stateFile)) { throw 'state.json not found - nothing recorded to restore' }
    $s = Get-Content $stateFile -Raw | ConvertFrom-Json
    $fxKey = "HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\MMDevices\Audio\Render\$($s.endpoint)\FxProperties"
    $sysFxName = '{1da5d803-d492-4edd-8c23-e0c0ffee7f0e},5'
    $audioKey = 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Audio'

    Stop-Service Audiosrv -Force
    # Administrators may only set/delete values on FxProperties: open it with exactly those rights.
    $rk = [Microsoft.Win32.Registry]::LocalMachine.OpenSubKey(($fxKey -replace '^HKLM:\\', ''),
        [Microsoft.Win32.RegistryKeyPermissionCheck]::ReadWriteSubTree,
        [Security.AccessControl.RegistryRights]'SetValue, QueryValues')
    if ($null -eq $rk) { "device $($s.endpoint) no longer exists (plugged into another port?) - nothing to restore there" }
    else {
        if ($null -eq $s.origSlot) { $rk.DeleteValue($s.slotName, $false) }
        else { $rk.SetValue($s.slotName, $s.origSlot, [Microsoft.Win32.RegistryValueKind]::String) }
        if ($null -eq $s.origSysFx) { $rk.DeleteValue($sysFxName, $false) }
        else { $rk.SetValue($sysFxName, [int]$s.origSysFx, [Microsoft.Win32.RegistryValueKind]::DWord) }
        $rk.Close()
    }
    if ($null -eq $s.origProtected) { Remove-ItemProperty $audioKey 'DisableProtectedAudioDG' -ErrorAction SilentlyContinue }
    else { New-ItemProperty $audioKey 'DisableProtectedAudioDG' -Value ([int]$s.origProtected) -PropertyType DWord -Force | Out-Null }
    Remove-Item -Recurse -Force "HKLM:\SOFTWARE\Classes\CLSID\$clsid" -ErrorAction SilentlyContinue
    Remove-Item -Recurse -Force "HKLM:\SOFTWARE\Classes\AudioEngine\AudioProcessingObjects\$clsid" -ErrorAction SilentlyContinue
    Start-Service Audiosrv
    Remove-Item -Recurse -Force 'C:\Program Files\AudioFilterEQ' -ErrorAction SilentlyContinue
    Remove-Item $stateFile
    "restored device $($s.endpoint); audio service: " + (Get-Service Audiosrv).Status
    "OK (config kept in C:\ProgramData\AudioFilterEQ)"
} catch {
    "ERROR: $_"
    try { Start-Service Audiosrv -ErrorAction SilentlyContinue } catch {}
    Stop-Transcript | Out-Null
    exit 1
}
Stop-Transcript | Out-Null
