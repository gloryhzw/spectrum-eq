# Install AudioFilter EQ (afx_apo.dll) as a system effect on one playback device.
# Self-elevates (UAC prompt). Everything it changes is recorded in state.json for uninstall.ps1.
#   install.ps1 [-Endpoint {render-endpoint-guid}] [-Slot MFX|EFX|SFX|GFX]
# Without -Endpoint: the device it is already installed on (update), else the current default playback device.
param(
    [string]$Endpoint = '',
    [ValidateSet('MFX', 'EFX', 'SFX', 'GFX')][string]$Slot = 'MFX'
)
$ErrorActionPreference = 'Stop'
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$logFile = Join-Path $here 'install.log'
$stateFile = Join-Path $here 'state.json'

function Get-DefaultRenderEndpoint {
    # Core Audio: IMMDeviceEnumerator.GetDefaultAudioEndpoint(eRender, eConsole).GetId()
    # -> "{0.0.0.00000000}.{endpoint-guid}"; the registry key under MMDevices\Audio\Render is the last part.
    Add-Type -TypeDefinition @"
using System; using System.Runtime.InteropServices;
[Guid("D666063F-1587-4E43-81F1-B948E807363F"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
public interface IMMDeviceX { int Activate(ref Guid i, int c, IntPtr p, [MarshalAs(UnmanagedType.IUnknown)] out object o);
  int OpenPropertyStore(int a, out IntPtr ps); int GetId([MarshalAs(UnmanagedType.LPWStr)] out string id); int GetState(out int s); }
[Guid("A95664D2-9614-4F35-A746-DE8DB63617E6"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
public interface IMMDeviceEnumeratorX { int EnumAudioEndpoints(int f, int m, out IntPtr d); int GetDefaultAudioEndpoint(int flow, int role, out IMMDeviceX d); }
[ComImport, Guid("BCDE0395-E52F-467C-8E3D-C4579291692E")] public class MMDeviceEnumeratorX {}
public static class DefaultRender { public static string Id() {
  var e = (IMMDeviceEnumeratorX)new MMDeviceEnumeratorX(); IMMDeviceX d;
  int hr = e.GetDefaultAudioEndpoint(0, 0, out d); if (hr != 0) throw new Exception("no default playback device (0x" + hr.ToString("X8") + ")");
  string id; d.GetId(out id); return id; } }
"@
    $id = [DefaultRender]::Id()
    return $id.Substring($id.LastIndexOf('.') + 1)
}

# The device it was installed on can disappear: Windows makes a NEW endpoint when the DAC is plugged into another
# USB port / hub (a new endpoint GUID). Its registry key is then gone; the old record is
# kept as state.json.gone_<time> and this run installs fresh on the default device (originals read from there).
$renderKey = 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\MMDevices\Audio\Render'
if (Test-Path $stateFile) {
    $old = Get-Content $stateFile -Raw | ConvertFrom-Json
    if (-not (Test-Path "$renderKey\$($old.endpoint)")) {
        $gone = "$stateFile.gone_" + (Get-Date -Format 'yyyyMMdd_HHmmss')
        Move-Item $stateFile $gone
        "device $($old.endpoint) no longer exists (plugged into another port?) - old record kept as $(Split-Path -Leaf $gone)"
    }
}

if (-not $Endpoint) {
    if (Test-Path $stateFile) { $Endpoint = (Get-Content $stateFile -Raw | ConvertFrom-Json).endpoint }   # update in place
    else { $Endpoint = Get-DefaultRenderEndpoint }
} elseif (Test-Path $stateFile) {
    $installed = (Get-Content $stateFile -Raw | ConvertFrom-Json).endpoint
    if ($installed -ne $Endpoint) { "ERROR: already installed on $installed - run uninstall.ps1 first"; exit 1 }
}

$admin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $admin) {
    Remove-Item $logFile -ErrorAction SilentlyContinue      # never report an older run's result
    try {
        $p = Start-Process powershell -Verb RunAs -Wait -PassThru -WindowStyle Hidden -ArgumentList @(
            '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', "`"$($MyInvocation.MyCommand.Path)`"", '-Endpoint', $Endpoint, '-Slot', $Slot)
    } catch { 'CANCELLED (UAC prompt declined)'; exit 2 }
    if (Test-Path $logFile) { Get-Content $logFile } else { 'FAILED (no log written)' }
    exit $p.ExitCode
}

Start-Transcript -Path $logFile -Force | Out-Null
try {
    $clsid = '{CCA7328E-7061-402F-8638-ED43D90CA155}'
    $fxGuid = '{d04e05a6-594b-4fb6-a80d-01af5eed7d1d}'
    $slotPid = @{ GFX = 2; SFX = 5; MFX = 6; EFX = 7 }[$Slot]
    $slotName = "$fxGuid,$slotPid"
    $sysFxName = '{1da5d803-d492-4edd-8c23-e0c0ffee7f0e},5'     # "Disable all enhancements"
    $devKey = "HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\MMDevices\Audio\Render\$Endpoint"
    $fxKey = "$devKey\FxProperties"
    $audioKey = 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Audio'
    $dir = 'C:\Program Files\AudioFilterEQ'
    $data = 'C:\ProgramData\AudioFilterEQ'

    if (-not (Test-Path $fxKey)) { throw "endpoint $Endpoint has no FxProperties key" }
    $devName = (Get-ItemProperty "$devKey\Properties" -ErrorAction SilentlyContinue).'{b3f8fa53-0004-438e-9003-51a46e139bfc},6'
    "device: $devName  $Endpoint"
    $fx = Get-Item $fxKey

    # 1. remember what we change (keep the first install's originals across re-installs)
    if (Test-Path $stateFile) { $state = Get-Content $stateFile -Raw | ConvertFrom-Json }
    else {
        $orig = @{}
        foreach ($n in @($slotName, $sysFxName)) { $orig[$n] = $fx.GetValue($n, $null) }
        $origProt = (Get-ItemProperty $audioKey -ErrorAction SilentlyContinue).DisableProtectedAudioDG
        # a device that vanished while installed left the global switch set by us: its true original is in that record
        $prev = Get-ChildItem "$stateFile.gone_*" -ErrorAction SilentlyContinue | Sort-Object LastWriteTime | Select-Object -Last 1
        if ($prev) { $origProt = (Get-Content $prev.FullName -Raw | ConvertFrom-Json).origProtected }
        $state = [pscustomobject]@{
            endpoint = $Endpoint; slot = $Slot; slotName = $slotName
            origSlot = $orig[$slotName]; origSysFx = $orig[$sysFxName]
            origProtected = $origProt
            installed = (Get-Date).ToString('s')
        }
        $state | ConvertTo-Json | Set-Content $stateFile -Encoding utf8
        $bk = Join-Path $here ("backup_fx_{0}.reg" -f (Get-Date -Format 'yyyyMMdd_HHmmss'))
        & reg.exe export ($fxKey -replace '^HKLM:', 'HKLM') $bk /y | Out-Null
        "backup: $bk"
    }
    if ($state.origSlot -and $state.origSlot -ne $clsid) { throw "slot $Slot already holds $($state.origSlot) - pick another -Slot" }

    # 2. stop audio, copy the DLL
    "stopping audio service"
    Stop-Service Audiosrv -Force
    New-Item -ItemType Directory -Force $dir | Out-Null
    Copy-Item (Join-Path $here 'afx_apo.dll') "$dir\afx_apo.dll" -Force
    "copied DLL to $dir"

    # 3. config folder: the control app (you) and audiodg (LOCAL SERVICE) may write
    New-Item -ItemType Directory -Force $data | Out-Null
    & icacls.exe $data /grant '*S-1-5-32-545:(OI)(CI)M' '*S-1-5-19:(OI)(CI)M' | Out-Null
    if (-not (Test-Path "$data\eq.txt")) { "# AudioFilter EQ`r`npreamp 0`r`n" | Set-Content "$data\eq.txt" -Encoding ascii }

    # 4. COM + APO registration
    $c = "HKLM:\SOFTWARE\Classes\CLSID\$clsid"
    New-Item -Force $c | Out-Null; Set-ItemProperty $c '(default)' 'AudioFilter EQ'
    New-Item -Force "$c\InprocServer32" | Out-Null
    Set-ItemProperty "$c\InprocServer32" '(default)' "$dir\afx_apo.dll"
    Set-ItemProperty "$c\InprocServer32" 'ThreadingModel' 'Both'
    $a = "HKLM:\SOFTWARE\Classes\AudioEngine\AudioProcessingObjects\$clsid"
    New-Item -Force $a | Out-Null
    $vals = [ordered]@{ FriendlyName = 'AudioFilter EQ'; Copyright = 'local build' }
    foreach ($k in $vals.Keys) { Set-ItemProperty $a $k $vals[$k] }
    $dw = [ordered]@{ MajorVersion = 1; MinorVersion = 0; Flags = 15; MinInputConnections = 1; MaxInputConnections = 1
        MinOutputConnections = 1; MaxOutputConnections = 1; MaxInstances = [int]-1; NumAPOInterfaces = 1 }
    foreach ($k in $dw.Keys) { New-ItemProperty $a $k -Value $dw[$k] -PropertyType DWord -Force | Out-Null }
    Set-ItemProperty $a 'APOInterface0' '{FD7F2B29-24D0-4b5c-B177-592C39F9CA10}'
    "registered $clsid"

    # 5. attach to the device, turn enhancements on, allow non-Microsoft-signed APOs
    # Administrators may only *set values* on FxProperties, so open it with exactly that right.
    $rk = [Microsoft.Win32.Registry]::LocalMachine.OpenSubKey(($fxKey -replace '^HKLM:\\', ''),
        [Microsoft.Win32.RegistryKeyPermissionCheck]::ReadWriteSubTree,
        [Security.AccessControl.RegistryRights]'SetValue, QueryValues')
    $rk.SetValue($slotName, $clsid, [Microsoft.Win32.RegistryValueKind]::String)
    $rk.SetValue($sysFxName, 0, [Microsoft.Win32.RegistryValueKind]::DWord)
    $rk.Close()
    New-ItemProperty $audioKey 'DisableProtectedAudioDG' -Value 1 -PropertyType DWord -Force | Out-Null
    "attached as $Slot ($slotName) on $Endpoint, enhancements enabled"

    # 6. start audio again
    Start-Service Audiosrv
    "audio service: " + (Get-Service Audiosrv).Status
    "OK"
} catch {
    "ERROR: $_"
    try { Start-Service Audiosrv -ErrorAction SilentlyContinue } catch {}
    Stop-Transcript | Out-Null
    exit 1
}
Stop-Transcript | Out-Null
