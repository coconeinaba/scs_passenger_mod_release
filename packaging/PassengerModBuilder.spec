# SPDX-License-Identifier: GPL-3.0-or-later
from pathlib import Path
root = Path(SPECPATH).parent
datas = [(str(root / "toolchain.lock.json"), "."),
         (str(root / "docs"), "docs"),
         (str(root / "examples"), "examples")]
for name in ("blender_pipeline.py", "blender_export.py", "preview_viewer.py"):
    datas.append((str(root / name), "scripts"))
for path in sorted((root / "passenger").glob("*.py")):
    datas.append((str(path), "scripts/passenger"))
a = Analysis([str(root / "app.py")], pathex=[str(root)], binaries=[], datas=datas,
             hiddenimports=[], hookspath=[], runtime_hooks=[], excludes=["reportlab", "PIL", "unittest", "pip"],
             noarchive=False)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="PassengerModBuilder",
          debug=False, bootloader_ignore_signals=False, strip=False, upx=False,
          console=False, disable_windowed_traceback=False, contents_directory="_internal")
coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name="PassengerModBuilder")
