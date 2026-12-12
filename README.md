# AudioFilter EQ

A system-wide equalizer for Windows, built from scratch: a small **audio plug-in (APO) that runs inside the
Windows audio engine**, and a **live spectrum analyzer** you edit the EQ on with the mouse.

Everything you hear through the selected output device - games, browser, music players - passes through it.
Changes are heard at once, the plug-in costs ~0.1-0.2 % of one CPU core, and bypass costs nothing.

- **EQ engine** (`apo/`): C++ DLL loaded by `audiodg.exe`. High-pass / low-pass (Butterworth, 12-48 dB/oct),
  up to 24 parametric bands (peak, low shelf, high shelf) or a 3/5/10/15/31-band graphic layout, preamp,
  bypass; bands for one speaker only (L / R); **FIR convolution** per speaker (room-correction filters from WAV
  files, up to 32768 taps, partitioned FFT convolution with [PFFFT](https://github.com/marton78/pffft)).
  Click-free changes (crossfade), never allocates or blocks on the audio thread, wakes only when `eq.txt`
  changes (file-change notification, no polling), reports its real delay to Windows (FIR presets).
- **foobar2000 component** (`foobar/`): the same engine inside foobar2000 for WASAPI exclusive / ASIO
  output, which bypasses Windows effects - see [foobar/README.md](foobar/README.md).
- **Spectrum + EQ app** (`spectrum.py`): WASAPI loopback spectrum (what Windows actually plays, *after* the
  EQ) with the EQ curve on top. Drag bands, presets, A/B bypass, install/uninstall the engine from the menu.
  CPU or GPU (OpenGL) renderer.
- **HP filter player** (`hp_player.py`): stand-alone file player with a live, optionally signal-dependent
  high-pass filter (the original experiment this grew from).

> Windows only. The engine is unsigned and registers itself as a system effect (admin rights, UAC prompt).
> Read [Safety](#safety--uninstall) first.

![Spectrum with a parametric EQ: high-pass, low shelf, two cuts, high shelf](docs/screenshots/main.png)

| 31-band graphic EQ | Line view, band-count picker | Menu |
|---|---|---|
| ![31-band](docs/screenshots/graphic31.png) | ![line view](docs/screenshots/line.png) | ![menu](docs/screenshots/menu.png) |

<sub>Screenshots are generated headlessly from synthetic audio: `python tests\make_screenshots.py`.</sub>

---

## Contents

- [Quick start](#quick-start)
- [Using the app](#using-the-app)
- [Room calibration guide](#room-calibration-guide)
- [The EQ file](#the-eq-file)
- [How it works](#how-it-works)
- [Building the engine](#building-the-engine)
- [Tests](#tests)
- [Performance](#performance)
- [Safety / uninstall](#safety--uninstall)
- [Project layout](#project-layout)
- [Known limitations](#known-limitations)

---

## Quick start

Requirements: Windows 10/11 x64, Python 3.11+, an output device that uses the normal Windows audio path
(shared mode).

```bat
pip install -r requirements.txt
python spectrum.py
```

The spectrum works right away. The EQ needs its engine:

1. In the app click **Install EQ engine** (or Menu > EQ > Install). Approve the UAC prompt.
   Windows audio restarts for ~2 s. If the output device fails to come back, the install
   **rolls itself back automatically**.
2. Drag the EQ, pick a preset (keys **1-9**), press **B** to compare with / without.

The engine attaches to your **current default playback device** (updates stay on the device it was
installed on). To use another device, set it as the Windows default before installing, or see
[apo/README.md](apo/README.md).

## Using the app

Everything is in the **Menu** (button bottom-left, right-click on empty space, or **F10**). Every menu item
shows its shortcut.

| Mouse | |
|---|---|
| Drag a dot | band frequency + gain (Shift = fine). Fixed layouts: gain only |
| Drag HP / LP square | high-pass / low-pass cutoff (turns it on) |
| Wheel on a dot / square | Q of a band / slope of HP-LP (12, 24, 36, 48 dB/oct) |
| Double-click empty space | new band (parametric mode) |
| Double-click a dot | peak / low shelf / high shelf (fixed layouts: back to 0 dB) |
| Right-click a dot / square | delete band / HP-LP off (fixed layouts: 0 dB) |
| Right-click empty space | context menu |

| Key | | Key | |
|---|---|---|---|
| **B** | bypass the EQ (instant A/B) | **Space** | freeze the display |
| **0** | reset to flat (again within 6 s = undo) | **C** | channel: mix / left / right |
| **N** | number of bands: parametric, 3, 5, 10, 15, 31 | **R** | resolution 1/3, 1/6, 1/12 octave |
| **1-9** | load preset (**Ctrl+1-9** save, **F2** rename) | **M** | bars / line |
| **A** | auto preamp (never clips) | **P** | peak hold |
| **[ ]** | manual preamp -/+ 0.5 dB | **V** | frame rate 60 / 30 / 15 fps |
| **E** | show / hide the EQ curve (keeps working) | **G** | renderer GPU / CPU |
| **Tab, arrows, , .** | select / nudge freq, gain, Q | **F** | full screen (borderless) |
| **T, Del** | band type / delete | **H, F1** | help |
| **L** | selected band: both speakers / L only / R only | | |

- **Band layouts.** *Parametric*: place up to 24 bands anywhere. *3 / 5 / 10 / 15 / 31 bands*: fixed
  standard frequencies (bass-mid-treble, 2, 1, 2/3, 1/3 octave), drag up/down only. Switching layout fits
  the new bands to your current curve (within 0.25 dB at every band centre) - nothing you hear jumps.
- **Per-speaker bands** (parametric only): select a band and press **L** to make it L-only, R-only or
  back to both (also Menu > *Selected band: speaker*). Normally every band is for both speakers; a
  preset with L/R bands shows two curves (L blue, R red) and `L/R split` in the status line. One preamp
  covers both speakers (auto preamp uses the higher curve).
- **Presets**: 1 Flat, 2 HP 45 Hz, 3 Bass +, 4 Vocal, 5 Night; your own in `eq_presets.json`.
- **Status line** shows the preset in use (`preset 6 Speakers …`, `(edited)` once you change it; found by
  comparing the EQ with every slot, so it is right after a restart too), the EQ, the preamp and `· live`
  once the engine has loaded the change. Menu > Load preset ticks the same preset.
- **Minimise** sends the window to the system tray (no taskbar button): click the tray icon to bring it
  back. Right-click it for your presets (the one in use is ticked), *Bypass EQ*, Show and Quit; its
  tooltip shows the preset in use. Menu > Display > *Minimise to system tray* turns that off.
- **Clip meter**: the engine counts samples that go over 0 dBFS after the EQ (and those already over in
  the source). If any did in the last minute the status line turns red: `CLIPPING 840x in 1 min, peak
  < 0.01 dB over` - lower the preamp by that much, or use auto preamp (A). Counting runs only while the
  EQ is doing something; flat / bypass stay at zero cost.
  While minimised nothing is analysed or drawn; the EQ keeps working.
- Settings, window size / position, renderer and frame rate are remembered (`spectrum_state.json`).

## Room calibration guide

Your room changes the sound more than anything else in the chain: below ~300 Hz, reflections and room modes
make peaks of +10 dB and dips of -20 dB at the seat. A measurement shows where they are; the EQ fixes the
peaks. You need a measurement microphone with a calibration file (e.g. miniDSP UMIK-1 / UMIK-2) and
[REW](https://www.roomeqwizard.com/) (free).

**1. Measure without the EQ**
- Press **B** in Spectrum (bypass) - REW plays through the same device, so the EQ would be in the measurement.
- Mic at ear height where your head is, pointing at the ceiling; load the mic's **90°** calibration file in REW.
- In REW: Preferences > Soundcard = your DAC (shared mode) and the mic; check the level (aim for ~75 dB SPL
  at the seat), then **Measure** a sweep for each speaker (REW's output channel L, then R).
- Better: measure 3-7 positions about 15-30 cm apart around your head and average them (REW: All SPL >
  Average). Peaks that show up everywhere are the room; what moves between positions is not worth EQ.

**2. Make the EQ in REW** (EQ window, per speaker)
- Equaliser: **Generic**; target: a gentle house curve (flat from ~300 Hz up, a few dB more bass below);
  match range ~20-300 Hz (above it, the response changes with every head movement).
- Let it **cut only** (REW: limit boost to 0 dB). Dips are cancellations - boosting them burns amplifier
  power and does nothing at the seat; peaks are what you hear as boom.
- **Save filter settings to file** - one file per speaker.

**3. Load it**
```bat
python tools\import_rew.py left.txt --ch L right.txt --ch R --apply
```
This replaces the bands in `eq.txt` (preamp / HP / LP / FIR lines are kept, backup `eq.txt.bak`); Spectrum and
the engine pick it up at once and auto preamp keeps it from clipping. Without `--apply` it only prints the
lines. Save it as a preset in Spectrum (Menu > EQ > *Save EQ as preset*) so you can compare.

**4. Check and compare**
- Press **B** to hear before / after, and measure again with the EQ on - the peaks should be gone, the
  response a few dB smoother. Small changes heard over a few days beat big ones heard in a minute.

**Optional: FIR room correction (level + timing).** REW can also export its EQ as an impulse response
(File > Export > *filters impulse response as WAV*, one per speaker, 44.1 and 48 kHz). Point `fir` lines at
them (see [The EQ file](#the-eq-file)); tools such as DRC or rePhase can additionally correct the bass timing
(mixed phase). FIR presets add ~5-20 ms of delay - fine for music, maybe not for games. For hi-res playback in
foobar2000 (exclusive mode), make 88.2-192 kHz copies with `python tools\fir_hires.py <folder>`.

## The EQ file

The app and the engine talk through one text file, `C:\ProgramData\AudioFilterEQ\eq.txt`. The engine
re-reads it as soon as it changes, so you can also edit it by hand (the app picks hand edits up too):

```
bypass 0
autopreamp 1          # app only: preamp follows the curve so boosts never clip
layout 0              # app only: 0 = parametric, else 3/5/10/15/31
preamp -4.00          # dB
hp 45.0 24            # high-pass: Hz, slope dB/oct (12/24/36/48); "hpoff ..." = off, kept for later
lpoff 16000.0 24      # low-pass off
peak 1000.0 3.00 1.414        # Hz, gain dB, Q
lowshelf 100.0 4.00 0.707
highshelf 8000.0 -2.00 0.707
peak 62.0 -6.00 9.800 L        # optional L / R at the end: that speaker only
fir L C:\filters\room_L_{fs}.wav  # FIR per speaker (L / R / all); {fs} = the stream's sample rate
fir R C:\filters\room_R_{fs}.wav
```

FIR files: mono WAV (float32 or 16/24/32-bit PCM) made for the stream's rate - a file for another rate is
refused (logged), so keep one per rate and let `{fs}` pick it. They run after the biquads and preamp, add a
256-sample block delay (5.3 ms at 48 kHz) plus the filter's own lead (its main peak), and the engine reports
that total to Windows (`GetLatency`) so players that use it keep lip-sync. Make the filters with your
room-measurement tool of choice (REW, DRC, …); the status line shows `FIR room + bass timing · +17 ms delay`.

Lines the engine doesn't know (`autopreamp`, `layout`, `hpoff`, `lpoff`, comments) are ignored by it.
0 dB bands are skipped and cost nothing.

## How it works

```
 any app ──► Windows audio engine (audiodg.exe) ──► [ afx_apo.dll : EQ ] ──► DAC
                                   ▲                         │
                    eq.txt ────────┘ (watcher thread,        └─► WASAPI loopback ──► spectrum.py
                       ▲                  change notification)
                       ▲                                                          (bars = sound after EQ)
                       └──────────── spectrum.py writes it when you edit
```

- **Engine**: an APO (Audio Processing Object) COM DLL registered as the endpoint's *mode effect* (MFX).
  A watcher thread sleeps on a file-change notification for the config folder, parses `eq.txt`, designs the biquads (RBJ cookbook, Butterworth sections for HP/LP) and
  hands a new filter chain to the audio thread with an atomic pointer swap; the audio thread crossfades old →
  new over one buffer. Details, gotchas and registry layout: [apo/README.md](apo/README.md).
- **App**: `eq_core.py` (EQ model, same maths as the DLL, file format, layout fitting, presets),
  `eq_ui.py` (EQ editing layer), `menu_ui.py` (menus), `gpu_render.py` (OpenGL renderer), `spectrum.py`
  (capture, analysis, window, both renderers).
- **Analysis**: 8192-point Hann FFT, bands anchored at 1 kHz (1/3, 1/6, 1/12 octave), each band shows its
  strongest bin so a tone reads its true dBFS level; instant rise, 40 dB/s fall, 0.8 s peak hold.
- **Renderers**: *CPU* draws everything with pygame every frame. *GPU* (moderngl, OpenGL 3.3) draws the
  bars / line / peaks on the GPU; the text and UI are drawn by pygame into a layer that is only re-uploaded
  when it changes (live numbers: a small strip, at most 10×/s). If the GPU path fails it falls back to CPU
  and remembers that.
- **Resilience**: the loopback capture reconnects by itself after an engine install or a Windows audio
  restart (PortAudio must be fully terminated to re-enumerate devices); at rest (silent, nothing changing)
  no frames are drawn at all, and none while minimised or on another virtual desktop.

**Icon / shortcut**: `python tools\make_shortcut.py` writes `spectrum.ico` (same picture as the tray
icon, `tools/make_icon.py`) and points the desktop shortcut *Spectrum* at it with the app's taskbar id
(`AudioFilterEQ.Spectrum`), so the window gets its own taskbar button instead of grouping under Python.

## Building the engine

No Visual Studio needed - the build uses the `ziglang` pip package (clang + mingw headers). PFFFT is a git
submodule:

```bat
git submodule update --init
pip install ziglang
apo\build.cmd            :: normal build  (log level 1: errors, lock/unlock, config loads)
apo\build.cmd debug      :: + every COM call, format check and interface query in the log
apo\build.cmd quiet      :: errors only
```

Log lines above the chosen level are removed at compile time. The prebuilt `afx_apo.dll` is not in the
repository; build it, then install from the app (**Update engine to vX.Y** appears whenever the built DLL
differs from the installed one). The engine button shows the installed version (`Engine v1.5`, read from
the `AFX_VERSION=` marker in the DLL file; bump `AFX_VERSION` in `afx_apo.cpp` with every behaviour change).

## Tests

```bat
run_tests.cmd
```

~60 tests, ~110 s, **headless**: no window appears (SDL dummy driver; the GPU renderer draws into an
off-screen OpenGL buffer), the real EQ file and settings are never touched (temporary copies), the engine
state is faked (no UAC, no audio restart). Screenshots go to `%TEMP%\afx_ui_shots`.
The few real-window tests (minimise / restore, tray) park the window off-screen as a tool window (no
taskbar button, not in Alt+Tab, tray icon added hidden) and check that it never takes the focus, so
they can run while you use the PC.

| File | What |
|---|---|
| `tests/test_eq_core.py` | EQ maths vs scipy, file round-trip, layout fitting accuracy, auto preamp |
| `apo/test_fir.py` | FIR: impulse responses vs numpy (5000 / 300 taps, L-only, all), after HP + band + preamp, 16/24-bit WAVs, wrong-rate refusal, bypass, reported latency (`GetLatency`), click-free switching between FIR setups, CPU |
| `tests/test_apo_offline.py` | the DLL loaded in `apo/test_host.exe`: accuracy (0.000 dB vs scipy), bypass, CPU cost, click-free live changes, COM aggregation |
| `tests/test_ui.py` | editing, reset/undo, presets, hand-edited file reload, locked without engine, engine button states, band picker, menus, 3 window sizes |
| `tests/test_gpu.py` | GPU picture == CPU picture (pixel compare), switching, fallback on failure, real (hidden) OpenGL window resize / re-create, real window minimise / restore via the tray icon or the taskbar (`tests/minimize_check.py`) |
| `tests/test_phase1.py` | optimisations don't change results: band levels vs the original loop, ring buffer order, no needless uploads |

Tools: `tests/perf.py` (CPU table per renderer × frame rate, real hidden window), `tests/profile_frame.py`
(cProfile of the running app), `tests/floor.py` (cost of an empty pygame loop + capture),
`tests/make_screenshots.py` (the README pictures),
`apo/verify_live.py` (plays a quiet test tone and checks the engine through loopback - audible).

Not covered automatically: the real install with UAC, the reconnect after an actual audio-service restart,
and listening.

## Performance

Spectrum window, % of **one** CPU core (Ryzen 9 7950X3D, RTX 5090, 1407×840, music playing),
`python tests\perf.py`:

| Renderer | 60 fps | 30 fps (default) | 15 fps | at rest (silent) |
|---|---|---|---|---|
| GPU (default) | 4.9 % | 3.1 % | 1.8-2.7 % | 0.3-1 % |
| CPU | 26-28 % | 13-15 % | 7 % | 0.3-1.3 % |

Engine (`afx_apo.dll`, per 10 ms stereo buffer at 48 kHz): bypass / flat 0.02 µs (0.0003 % of a core),
one band 2 µs, HP48 + LP48 + 10 bands 40 µs (0.4 %).

## Safety / uninstall

- The engine changes, for one playback endpoint: its `FxProperties` (mode-effect slot + "enhancements on"),
  a COM registration, `HKLM\...\Audio\DisableProtectedAudioDG = 1` (lets audiodg load an unsigned APO, as
  Equalizer APO does) and files in `C:\Program Files\AudioFilterEQ` / `C:\ProgramData\AudioFilterEQ`.
  The original values are recorded in `apo/state.json` and a `.reg` backup before anything is changed.
- **Uninstall**: Menu > EQ > Uninstall, or run `apo\uninstall.ps1` (works even if the app won't start).
  It restores the recorded values exactly.
- Installs from the app use `apo\try_apo.ps1`: install → check the device can still open a stream →
  automatic uninstall if not.
- Exclusive-mode / ASIO playback bypasses all Windows effects, including this one - for foobar2000 use the
  component in `foobar/`, which runs the same engine and config inside the player.

## Project layout

```
spectrum.py        app: capture, analysis, window, CPU + GPU rendering, menus, settings
eq_core.py         EQ model, filter maths (same as the DLL), eq.txt format, layouts, presets
eq_ui.py           EQ editing layer (curve, handles, buttons, engine install/uninstall)
menu_ui.py         dropdown / context menus with submenus
gpu_render.py      OpenGL renderer (moderngl)
tray.py            system-tray icon (plain ctypes): minimise to tray, Show / Quit menu
hp_player.py       stand-alone file player with a live high-pass filter
apo/               the engine: C++ source, build, install / uninstall / trial scripts, offline test host
foobar/            foo_spectrum_eq: the engine as a foobar2000 DSP (exclusive / ASIO output)
third_party/pffft  FFT library (git submodule, BSD-like licence)
tests/             pytest suite + perf / profiling tools
tools/             import_rew.py (REW / Equalizer APO filters -> eq.txt), fir_hires.py, icon / shortcut
run_tests.cmd      runs everything
```

## Known limitations

- One output device at a time (the default playback device at install time, or `-Endpoint`).
- Per-speaker bands and FIR are for the first two channels (L / R); multichannel layouts get the shared bands.
- No measurement / filter design in the app: FIR filters come from your own room-measurement tool.
- The system engine runs at the Windows mix rate (one rate for all apps); the foobar2000 component runs at
  each track's rate and needs FIR files for those rates.
- Unsigned DLL: needs `DisableProtectedAudioDG`, like other third-party APOs that aren't driver-signed.
- Developed and measured on one machine (Windows 11 build 26300, a USB DAC using the inbox USB Audio 2.0
  driver). Devices whose drivers already have their own effects in the MFX slot are refused by the
  installer rather than chained; `-Slot` can pick another slot.

## License

[MIT](LICENSE). Third-party: [PFFFT](https://github.com/marton78/pffft) (BSD-like, submodule); the foobar2000
component builds against the foobar2000 SDK (© Peter Pawlowski, its own licence, not included).
