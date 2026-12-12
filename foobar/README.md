# foo_spectrum_eq - the EQ engine inside foobar2000 (exclusive / ASIO)

WASAPI exclusive mode and ASIO send the player's audio straight to the DAC, so Windows audio effects -
including the system-wide engine in `apo/` - never see it. This foobar2000 DSP runs the **same engine**
(`../apo/afx_apo.cpp`, compiled with `AFX_ENGINE_ONLY`) on the **same config** (`C:\ProgramData\AudioFilterEQ\eq.txt`,
written by the Spectrum app): presets, biquads, preamp, per-speaker FIR. Changes apply as soon as the file
is saved (file-change notification, crossfaded).

- **Automatic**: processes only while foobar's output device name contains "exclusive", or the output is
  ASIO / kernel streaming. On a shared-mode device it passes audio through untouched - the system engine
  already applies there, so you never get the EQ twice.
- **Sample rate**: each track plays at its own rate in exclusive mode, so the FIR part needs a file per rate
  (`fir L room_L_{fs}.wav` picks it). `python tools\fir_hires.py [folder]` makes 88.2 / 96 / 176.4 / 192 kHz
  copies of 44.1 / 48 kHz filters (windowed-sinc upsampling, checked to 0.05 dB 20 Hz-20 kHz). A rate without
  a file runs the biquads only (logged). FIR length up to 131072 taps here (192 kHz copies are 4x longer).
- **Log**: `C:\ProgramData\AudioFilterEQ\foobar.log` (+ one line per state change in foobar's console). The
  Spectrum app's menu shows the component version from the log's `FOO_SEQ_VERSION=` line.
- Delay: FIR presets add the block (256 samples) + the filter's lead; reported to foobar for visualisation sync.

## Build

Needs Visual Studio Build Tools (MSVC, C++20) and the foobar2000 SDK (https://www.foobar2000.org/SDK):
unpack it so that `foobar\sdk_dl\sdk\foobar2000\SDK` exists, then `foobar\build.cmd` (x64, static CRT;
built against SDK 2026-12-03, foobar2000 2.26). PFFFT comes from the `third_party/pffft` submodule.

## Install

1. Close foobar2000, copy `foo_spectrum_eq.dll` to `<profile>\user-components-x64\foo_spectrum_eq\`
   (or install it via Preferences > Components > Install…).
2. Preferences > Playback > DSP Manager: move **Spectrum EQ (exclusive / ASIO)** to the active list.
3. Preferences > Playback > Output: pick the DAC's **[exclusive]** device (Windows must allow exclusive
   mode: Sound control panel > device > Properties > Advanced).
4. Play: the console shows `Spectrum EQ: ON - output bypasses Windows (…)` and `config loaded at 44100 Hz …`.
