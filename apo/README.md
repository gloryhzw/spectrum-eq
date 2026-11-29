# afx_apo.dll - the EQ engine

A minimal Windows **APO** (Audio Processing Object): a user-mode COM DLL that the Windows audio engine
(`audiodg.exe`) loads and calls every ~10 ms with the mixed float audio of one playback endpoint.

## Files

| File | |
|---|---|
| `afx_apo.cpp` | the APO: COM object + class factory, filter design, real-time processing, config watcher |
| `apo_defs.h` | the APO interfaces / structs (from the Windows SDK's `audioenginebaseapo.h` / `audiomediatype.h`, which mingw doesn't ship). Vtable order matters |
| `build.cmd` | builds `afx_apo.dll` + `test_host.exe` with `python -m ziglang c++` (`debug` / `quiet` = log level) |
| `test_host.cpp` | loads the DLL in-process like audiodg does (aggregation, format negotiation, LockForProcess, APOProcess) and measures it |
| `test_apo.py` | runs the host: response vs scipy, bypass, CPU benchmark, live config switching, COM checks |
| `install.ps1` | registers + attaches the DLL to an endpoint (self-elevates; records originals in `state.json`) |
| `uninstall.ps1` | restores exactly what `install.ps1` recorded |
| `try_apo.ps1` | install → check the device still opens a stream → automatic uninstall if not (one UAC prompt) |
| `verify_live.py` | plays a quiet 60 Hz + 1 kHz tone and checks via loopback that a 300 Hz high-pass really applies (audible) |

## Processing

- Input = output buffer (`APO_FLAG_INPLACE`), float32, any channel count up to 8, any sample rate.
- Chain: up to 64 biquads (transposed direct form II, double precision state) + output gain.
  HP / LP = Butterworth of order slope/6 as cascaded 2nd-order sections; peaks / shelves = RBJ cookbook.
  0 dB peaks / shelves are skipped.
- Real-time rules: `APOProcess` never allocates, locks, logs or does I/O. FTZ/DAZ is set while processing
  (denormals), non-finite filter state is reset.
- Config: a watcher thread (started in `LockForProcess`) polls `C:\ProgramData\AudioFilterEQ\eq.txt` every
  50 ms, builds a new chain for the current sample rate and publishes it with `InterlockedExchangePointer`.
  The audio thread picks it up, copies matching filter state over and crossfades old → new over one buffer;
  the retired chain is freed by the watcher thread.
- Silence (`BUFFER_SILENT`) is processed as real zeros so filter tails decay.

## Registration (what install.ps1 does)

```
HKLM\SOFTWARE\Classes\CLSID\{CCA7328E-7061-402F-8638-ED43D90CA155}\InprocServer32   = ...\afx_apo.dll, ThreadingModel=Both
HKLM\SOFTWARE\Classes\AudioEngine\AudioProcessingObjects\{CLSID}                    FriendlyName, Flags=15, Min/Max connections, APOInterface0
HKLM\SOFTWARE\Microsoft\Windows\CurrentVersion\MMDevices\Audio\Render\{endpoint}\FxProperties
    {d04e05a6-594b-4fb6-a80d-01af5eed7d1d},6 = {CLSID}        (PKEY_FX_ModeEffectClsid, "MFX"; -Slot picks 2/5/6/7)
    {1da5d803-d492-4edd-8c23-e0c0ffee7f0e},5 = 0              (enhancements enabled)
HKLM\SOFTWARE\Microsoft\Windows\CurrentVersion\Audio  DisableProtectedAudioDG = 1
```

Which device: without `-Endpoint`, `install.ps1` uses the device it is already installed on (an update),
otherwise the **current default playback device** (Core Audio `GetDefaultAudioEndpoint`). Installing onto a
different device while installed is refused - uninstall first. To pick one explicitly (render device GUID):

```powershell
Get-ChildItem 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\MMDevices\Audio\Render' | ForEach-Object {
  $p = Get-ItemProperty "$($_.PSPath)\Properties" -EA 0
  '{0}  state={1}  {2}' -f $_.PSChildName, (Get-ItemProperty $_.PSPath).DeviceState, $p.'{b3f8fa53-0004-438e-9003-51a46e139bfc},6' }
# state=1 = active
.\install.ps1 -Endpoint '{your-endpoint-guid}'
```

## Lessons learned (each one cost a broken audio device during development)

1. **audiodg creates APOs with COM aggregation** (`CreateInstance(outer, IID_IUnknown)`). A factory that
   returns `CLASS_E_NOAGGREGATION` makes the endpoint unusable: it shows up with an empty name and 0
   channels, no error is logged anywhere. The object needs a separate non-delegating `IUnknown`.
2. **Administrators may only *set values* on `FxProperties`** (no create-subkey right). PowerShell's
   `New-ItemProperty` asks for more and fails with "Requested registry access is not allowed"; open the key
   with exactly `SetValue | QueryValues` via .NET instead.
3. Windows asks for many optional interfaces (`IAudioSystemEffects3`, notification / logging interfaces...).
   Answering `E_NOINTERFACE` is fine.
4. Restarting the audio service kills every WASAPI loopback stream silently; clients have to reconnect
   (and PortAudio must be fully terminated to see the new device list).

## Logging

`C:\ProgramData\AudioFilterEQ\apo.log` (capped at 512 KB). The level is chosen at compile time
(`AFX_LOG_LEVEL`, set by `build.cmd`): 0 errors, 1 + lock/unlock/config loads/DLL load (default; the app's
`· live` indicator reads the config-loaded line), 2 + every COM call, interface query, format check.
Nothing is ever logged on the audio thread.

## Clip statistics (`stats.txt`)

While the EQ is active the audio thread counts samples over full scale before and after the EQ (one
read-only pass each, ~0.5 µs per 10 ms buffer). The watcher thread writes them next to `eq.txt` at each
stream start and then at most once a second, only when they change (atomic replace):

```
lock 1795932095716     # unix ms of the stream start (counts restart with each stream)
oversout 840           # samples > 0 dBFS after the EQ
oversin 0              # samples already > 0 dBFS before it
peakout 0.00           # highest level after the EQ, dBFS
rate 48000
channels 2
```

The EQ config is read in `LockForProcess`, so the first buffer of every stream (e.g. play after pause)
is already filtered; the watcher only picks up later changes.
