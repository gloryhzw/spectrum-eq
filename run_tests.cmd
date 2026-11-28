@echo off
rem All tests: EQ maths, the plug-in DLL (offline), and the UI scenarios.
rem Headless: no window appears, your real EQ / settings are not touched, no UAC, no audio restart.
rem Screenshots of the UI tests go to %TEMP%\afx_ui_shots.
cd /d "%~dp0"
python -m pytest tests -q -p no:cacheprovider %*
