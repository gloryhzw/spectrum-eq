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
python -m ziglang c++ -target x86_64-windows-gnu -shared -O2 -s -fno-exceptions -fno-rtti -DAFX_LOG_LEVEL=%LVL% ^
  -o afx_apo.dll afx_apo.cpp -lole32 -luuid || exit /b 1
python -m ziglang c++ -target x86_64-windows-gnu -O2 -fno-exceptions -fno-rtti ^
  -o test_host.exe test_host.cpp -lole32 -luuid || exit /b 1
echo built (log level %LVL%)
