# PyInstaller: turns the project into dist/OtherPOV/OtherPOV.exe
import re
import sys
from pathlib import Path
from PyInstaller.utils.hooks import collect_all, collect_data_files, copy_metadata

datas = [("otherpov/ui", "otherpov/ui"), ("licenses", "licenses"),
         ("clipsvalorant/*.sql", "clipsvalorant")]
if sys.platform == "win32":
    datas.append(("bin", "bin"))
datas += collect_data_files("rapidocr_onnxruntime") + copy_metadata("keyring")
binaries, hidden = [], ["rapidocr_onnxruntime"]
ort_data, ort_bin, ort_hidden = collect_all("onnxruntime")
datas += ort_data; binaries += ort_bin
if sys.platform == "win32":
    hidden += ["keyring.backends.Windows", "pystray._win32", "webview.platforms.edgechromium",
               "webview.platforms.winforms", "clr"]

# Who made it and what it is, for Windows to show under Properties. An exe
# that doesn't say is one more reason for a virus scanner to be wary.
about = None
if sys.platform == "win32":
    from PyInstaller.utils.win32.versioninfo import (FixedFileInfo, StringFileInfo, StringStruct, StringTable,
                                                     VarFileInfo, VarStruct, VSVersionInfo)
    version = re.search(r'__version__ = "(.+)"', Path("otherpov/__init__.py").read_text(encoding="utf-8"))[1]
    four = tuple(int(n) for n in (version.split(".") + ["0"] * 4)[:4])
    about = VSVersionInfo(ffi=FixedFileInfo(filevers=four, prodvers=four), kids=[
        StringFileInfo([StringTable("040904B0", [StringStruct(k, v) for k, v in {
            "CompanyName": "2kweef", "ProductName": "OtherPOV", "ProductVersion": version, "FileVersion": version,
            "FileDescription": "OtherPOV", "InternalName": "OtherPOV", "OriginalFilename": "OtherPOV.exe",
            "LegalCopyright": "https://github.com/2kweef/OtherPOV"}.items()])]),
        VarFileInfo([VarStruct("Translation", [1033, 1200])])])

a = Analysis(["otherpov/__main__.py"], pathex=["."], datas=datas, binaries=binaries,
             hiddenimports=hidden, excludes=["tkinter", "matplotlib", "pytest", "IPython"])
exe = EXE(PYZ(a.pure), a.scripts, exclude_binaries=True, name="OtherPOV", console=False,
          icon="otherpov/ui/icon.ico", upx=False, version=about)
COLLECT(exe, a.binaries, a.datas, name="OtherPOV", upx=False)
