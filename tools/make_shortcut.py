"""Desktop shortcut "Spectrum": the app's icon (spectrum.ico) and its taskbar identity (AppUserModelID),
so the running window, the shortcut and a pinned taskbar button all show the same icon and group together.

    python tools\\make_shortcut.py        -> updates (or creates) Spectrum.lnk on your desktop

An existing shortcut keeps its target and arguments; only the icon and the id are set.
Needs pywin32 (pip install pywin32).
"""
import sys
from pathlib import Path

import pythoncom
from win32com.client import Dispatch
from win32com.propsys import propsys, pscon
from win32com.shell import shell, shellcon

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import make_icon  # noqa: E402

APP_ID = "AudioFilterEQ.Spectrum"                        # same as spectrum.APP_ID


def main():
    ico = make_icon.build()
    desktop = Path(shell.SHGetFolderPath(0, shellcon.CSIDL_DESKTOPDIRECTORY, None, 0))
    lnk = desktop / "Spectrum.lnk"
    ws = Dispatch("WScript.Shell")
    sc = ws.CreateShortcut(str(lnk))
    if not lnk.exists():
        pyw = Path(sys.executable).with_name("pythonw.exe")
        sc.TargetPath = str(pyw if pyw.exists() else sys.executable)
        sc.Arguments = f'"{ROOT / "spectrum.py"}"'
    sc.WorkingDirectory = str(ROOT)
    sc.IconLocation = f"{ico},0"
    sc.Description = "Spectrum + system-wide EQ"
    sc.Save()
    store = propsys.SHGetPropertyStoreFromParsingName(str(lnk), None, shellcon.GPS_READWRITE,
                                                      propsys.IID_IPropertyStore)
    store.SetValue(pscon.PKEY_AppUserModel_ID, propsys.PROPVARIANTType(APP_ID, pythoncom.VT_LPWSTR))
    store.Commit()
    print(f"{lnk}\n  icon {ico}\n  AppUserModelID {APP_ID}")


if __name__ == "__main__":
    main()
