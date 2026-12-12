@echo off
rem Build afx_apo.dll (and the offline test host) with the pip "ziglang" clang toolchain.
rem   build.cmd           normal: log level 1 (errors + lock/unlock + config loads)
rem   build.cmd debug     log level 2: also every COM call / format check / interface query
rem   build.cmd quiet     log level 0: errors only
rem Log lines above the chosen level are removed at compile time (no code, no cost).
cd /d "%~dp0"
set LVL=1
if /i "%1"=="debug" set LVL=2
if /i "%1"=="quiet" set LVL=0
rem PFFFT (third_party/pffft, BSD-like licence): SSE real FFT for the FIR convolution
set PF=../third_party/pffft
if not exist obj mkdir obj
for %%F in (pffft pffft_common) do python -m ziglang cc -target x86_64-windows-gnu -O2 -c -DPFFFT_STATIC_DEFINE ^
  -D_USE_MATH_DEFINES -DPFFFT_COMMON_NO_DOUBLE -I%PF%/include/pffft -I%PF%/src %PF%/src/%%F.c -o obj/%%F.o || exit /b 1
python -m ziglang c++ -target x86_64-windows-gnu -shared -O2 -s -fno-exceptions -fno-rtti -DAFX_LOG_LEVEL=%LVL% ^
  -I%PF%/include/pffft -o afx_apo.dll afx_apo.cpp obj/pffft.o obj/pffft_common.o -lole32 -luuid || exit /b 1
python -m ziglang c++ -target x86_64-windows-gnu -O2 -fno-exceptions -fno-rtti ^
  -o test_host.exe test_host.cpp -lole32 -luuid || exit /b 1
echo built (log level %LVL%)
