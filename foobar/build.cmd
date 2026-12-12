@echo off
rem Builds foo_spectrum_eq.dll (x64) with MSVC Build Tools. SDK = sdk_dl\sdk (foobar2000 SDK 2026-12-03).
setlocal
cd /d "%~dp0"
set "PATH=%PATH%;C:\Program Files (x86)\Microsoft Visual Studio\Installer"
call "C:\Program Files (x86)\Microsoft Visual Studio\18\BuildTools\VC\Auxiliary\Build\vcvars64.bat" >nul || exit /b 1
set SDK=sdk_dl\sdk
set PF=..\third_party\pffft
set CF=/nologo /c /O2 /MT /EHsc /std:c++20 /permissive- /W0 /DNDEBUG /DUNICODE /D_UNICODE /D_WIN32_WINNT=0x0601 /I%SDK% /I%SDK%\foobar2000 /I%PF%/include/pffft /utf-8
if not exist obj mkdir obj
if not exist obj\sdk.done (
  cl %CF% /Foobj\ %SDK%\pfc\*.cpp || exit /b 1
  cl %CF% /Foobj\ %SDK%\foobar2000\SDK\*.cpp || exit /b 1
  cl %CF% /Foobj\ %SDK%\foobar2000\foobar2000_component_client\component_client.cpp || exit /b 1
  cl /nologo /c /O2 /MT /W0 /DPFFFT_STATIC_DEFINE /D_USE_MATH_DEFINES /DPFFFT_COMMON_NO_DOUBLE /I%PF%/include/pffft /I%PF%/src /Foobj\ %PF%\src\pffft.c %PF%\src\pffft_common.c || exit /b 1
  echo.>obj\sdk.done
)
cl %CF% /Foobj\foo_spectrum_eq.obj foo_spectrum_eq.cpp || exit /b 1
link /nologo /DLL /OUT:foo_spectrum_eq.dll obj\*.obj %SDK%\foobar2000\shared\shared-x64.lib user32.lib ole32.lib shell32.lib advapi32.lib gdi32.lib comctl32.lib uxtheme.lib shlwapi.lib || exit /b 1
echo built foo_spectrum_eq.dll
