"""检查打包结果有没有漏掉运行库：任何文件依赖的 VC 运行库和 Python 库都必须随包提供，不能指望使用者电脑上有。"""

import re
import sys
from pathlib import Path

import pefile  # 在 Windows 上随 PyInstaller 安装

root = Path(sys.argv[1])
files = [f for f in root.rglob("*") if f.suffix.lower() in (".exe", ".dll", ".pyd")]
have = {f.name.lower() for f in files}
missing: dict[str, list[str]] = {}
for f in files:
    pe = pefile.PE(str(f), fast_load=True)
    pe.parse_data_directories([pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_IMPORT"], pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_DELAY_IMPORT"]])
    for entry in [*getattr(pe, "DIRECTORY_ENTRY_IMPORT", []), *getattr(pe, "DIRECTORY_ENTRY_DELAY_IMPORT", [])]:
        name = entry.dll.decode().lower()
        if re.match(r"(msvcp|vcruntime|concrt|vcomp|mfc|python3)", name) and name not in have:
            missing.setdefault(name, []).append(f.name)
    pe.close()
for name in ("mini_racer.dll", "webview2loader.dll", "icudtl.dat"):  # 运行时才加载，依赖表里看不到
    if not any(f.name.lower() == name for f in root.rglob("*")):
        missing[name] = ["运行时加载"]
print(f"检查了 {len(files)} 个文件", missing or "，运行库齐全")
sys.exit(bool(missing))
