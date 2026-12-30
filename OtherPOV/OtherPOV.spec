# PyInstaller: turns the project into dist/OtherPOV/OtherPOV.exe
import sys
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

a = Analysis(["otherpov/__main__.py"], pathex=["."], datas=datas, binaries=binaries,
             hiddenimports=hidden, excludes=["tkinter", "matplotlib", "pytest", "IPython"])
exe = EXE(PYZ(a.pure), a.scripts, exclude_binaries=True, name="OtherPOV", console=False,
          icon="otherpov/ui/icon.ico", upx=False)
COLLECT(exe, a.binaries, a.datas, name="OtherPOV", upx=False)
