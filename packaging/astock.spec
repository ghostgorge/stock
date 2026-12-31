# PyInstaller 配置：pyinstaller packaging/astock.spec
# 生成 dist/AStock：AStock.exe 没有命令行窗口，astock-cli.exe 供命令行使用，两者共用同一份程序文件
import shutil
import sys
from importlib.metadata import distributions
from pathlib import Path

# pyarrow、PIL 只是 pandas、openpyxl 的可选组件，用不到
from PyInstaller.utils.hooks import collect_all, collect_data_files, collect_submodules

ROOT = Path(SPECPATH).parent
sys.path.insert(0, str(ROOT))
from app import DISCLAIMER, __version__

datas = [(str(ROOT / "app/web"), "app/web"), (str(ROOT / "app/strategy/models"), "app/strategy/models")]
datas += collect_data_files("akshare") + collect_data_files("tzdata")
binaries, hidden = [], collect_submodules("app") + collect_submodules("uvicorn")
for name in ("py_mini_racer", "duckdb"):
    d, b, h = collect_all(name)
    datas, binaries, hidden = datas + d, binaries + b, hidden + h

a = Analysis([str(ROOT / "packaging/entry.py")], pathex=[str(ROOT)], datas=datas, binaries=binaries, hiddenimports=hidden,
             excludes=["tkinter", "matplotlib", "IPython", "pytest", "ruff", "scipy", "pyarrow", "PIL", "setuptools", "PyQt5", "PyQt6", "PySide6"])
pyz = PYZ(a.pure)
icon = str(ROOT / "packaging/astock.ico")
version = None
if sys.platform == "win32":
    from PyInstaller.utils.win32.versioninfo import FixedFileInfo, StringFileInfo, StringStruct, StringTable, VarFileInfo, VarStruct, VSVersionInfo

    v = tuple(int(x) for x in __version__.split(".")) + (0,)
    text = {"ProductName": "A 股投研", "FileDescription": "A 股投研", "ProductVersion": __version__, "FileVersion": __version__, "Comments": DISCLAIMER}
    version = VSVersionInfo(FixedFileInfo(v, v), [StringFileInfo([StringTable("080404B0", [StringStruct(k, x) for k, x in text.items()])]),
                                                  VarFileInfo([VarStruct("Translation", [2052, 1200])])])
exe = [EXE(pyz, a.scripts, exclude_binaries=True, name=n, console=c, icon=icon, version=version, upx=False)
       for n, c in (("AStock", False), ("astock-cli", True))]
coll = COLLECT(*exe, a.binaries, a.datas, name="AStock", upx=False)

# 用到的开源软件许可证随程序一起发布
out = Path(coll.name) / "licenses"
used = {n.split(".")[0].lower() for n, *_ in a.pure} | {Path(n).parts[0].split(".")[0].lower() for n, *_ in a.binaries}
for dist in distributions():
    tops = {str(f).replace("\\", "/").split("/")[0].split(".")[0].lower() for f in dist.files or []}
    if dist.name == "pytest" or not tops & used:
        continue
    for f in dist.files or []:
        if any(k in f.name.upper() for k in ("LICENSE", "LICENCE", "COPYING", "NOTICE")) and f.suffix != ".py" and f.locate().is_file():
            (out / dist.name).mkdir(parents=True, exist_ok=True)
            shutil.copy(f.locate(), out / dist.name / f.name)
