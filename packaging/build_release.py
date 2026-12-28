"""Rebuildable onedir ZIP, matching source ZIP and audited checksum manifest."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from passenger import __version__

ROOT_FILES = ("app.py", "blender_pipeline.py", "blender_export.py", "preview_viewer.py",
              "runtime_setup.py", "toolchain.lock.json", "README.md", "LICENSE",
              "THIRD_PARTY_NOTICES.md", "CHANGELOG.md", "RELEASE_NOTES.md", ".gitignore")
SOURCE_DIRS = ("passenger", "packaging", "tests", "docs", "examples", "licenses")
EXCLUDED_PARTS = {"__pycache__", ".git", "runtime", "work", "projects", "outputs", "backups", "logs",
                  "png_accessory_builder", "validation", "deliverables"}


def source_files(root=ROOT):
    root = Path(root)
    for name in ROOT_FILES:
        path = root / name
        if not path.is_file():
            raise FileNotFoundError("配布に必要なファイルがありません: " + name)
        yield path
    for name in SOURCE_DIRS:
        for path in sorted((root / name).rglob("*")):
            relative = path.relative_to(root)
            if path.is_file() and not EXCLUDED_PARTS.intersection(relative.parts) and path.suffix not in {".pyc", ".blend", ".blend1"}:
                if path.is_symlink() or not path.resolve().is_relative_to(root.resolve()):
                    raise ValueError("公開用ソースの外部リンクです: " + str(relative))
                yield path


def audit_zip(path, source=False):
    with zipfile.ZipFile(path) as archive:
        if archive.testzip():
            raise ValueError("配布ZIPのCRCが不正です。")
        names = archive.namelist()
        for name in names:
            parts = Path(name).parts
            if EXCLUDED_PARTS.intersection(parts) or Path(name).name in {"settings.json", "model_presets.json"}:
                raise ValueError("個人用データが配布ZIPに含まれています: " + name)
            if Path(name).suffix.lower() in {".vrm", ".pmx", ".pmd", ".scs", ".blend", ".blend1"} and not name.endswith("examples/simple_passenger.pmx"):
                raise ValueError("許可されていないモデル・ゲームデータです: " + name)
        required = "app.py" if source else "PassengerModBuilder.exe"
        if not any(n.endswith("/" + required) for n in names):
            raise ValueError("起動ファイルがZIPにありません。")
    return len(names)


def zip_tree(folder, output, files=None):
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        for path in files or sorted(Path(folder).rglob("*")):
            if path.is_file():
                archive.write(path, Path(folder).name + "/" + path.relative_to(folder).as_posix())


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--skip-build", action="store_true", help="既存のexe資材でZIPを再作成")
    args = parser.parse_args()
    # 旧PDFをそのまま次の配布物に入れない。固定版・フォントが揃わない
    # 場合はZIP作成前に終了する（--skip-buildでも同じ）。
    from build_manual import verify_pdf_dependencies
    pdf_versions = verify_pdf_dependencies()
    subprocess.run([sys.executable, str(ROOT / "packaging/build_manual.py")],
                   cwd=ROOT, check=True)
    work = ROOT / "work/release_build"
    out = ROOT / "deliverables" / ("PassengerModBuilder-" + __version__)
    work.mkdir(parents=True, exist_ok=True)
    out.mkdir(parents=True, exist_ok=True)
    temporary = work / "tmp"
    temporary.mkdir(exist_ok=True)
    env = dict(os.environ)
    env.update({key: str(temporary) for key in ("TEMP", "TMP", "TMPDIR")})
    env["PYTHONPYCACHEPREFIX"] = str(work / "pycache")
    env["PYINSTALLER_CONFIG_DIR"] = str(work / "pyinstaller_cache")
    if not args.skip_build:
        subprocess.run([sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean",
                        "--workpath", str(work / "pyinstaller"), "--distpath", str(work / "dist"),
                        str(ROOT / "packaging/PassengerModBuilder.spec")], cwd=ROOT, env=env, check=True)
    binary = work / "dist/PassengerModBuilder"
    shutil.copytree(ROOT / "docs", binary / "_internal/docs", dirs_exist_ok=True)
    # COLLECT gives data files a build-time mtime. Preserve sample metadata so
    # an unchanged bundled model keeps its saved review across program updates.
    for path in (ROOT / "examples").rglob("*"):
        if path.is_file():
            shutil.copy2(path, binary / "_internal/examples" / path.relative_to(ROOT / "examples"))
    for name in ("README.md", "LICENSE", "THIRD_PARTY_NOTICES.md", "CHANGELOG.md", "RELEASE_NOTES.md"):
        shutil.copy2(ROOT / name, binary / name)
    shutil.copytree(ROOT / "licenses", binary / "licenses", dirs_exist_ok=True)
    (binary / "はじめに.html").write_text('<!doctype html><meta charset="utf-8"><meta http-equiv="refresh" content="0;url=_internal/docs/manual.html">'
                                       '<a href="_internal/docs/manual.html">使い方を開く</a>', encoding="utf-8")
    shutil.copy2(ROOT / "docs/manual.pdf", binary / "マニュアル.pdf")
    binary_zip = out / ("PassengerModBuilder-" + __version__ + "-windows-x64.zip")
    source_zip = out / ("PassengerModBuilder-" + __version__ + "-source.zip")
    zip_tree(binary, binary_zip)
    zip_tree(ROOT, source_zip, list(source_files()))
    report = {"version": __version__, "format": "onedir", "platform": "windows-x64",
              "binary_entries": audit_zip(binary_zip), "source_entries": audit_zip(source_zip, source=True),
              "pdf_dependencies": pdf_versions,
              "public_release_approved": False,
              "pending": ["clean_machine_end_to_end", "ETS2_ATS_in_game_display", "beginner_manual_acceptance"]}
    lines = []
    for path in (binary_zip, source_zip):
        with path.open("rb") as stream:
            lines.append(hashlib.file_digest(stream, "sha256").hexdigest() + "  " + path.name)
    (out / "SHA256SUMS.txt").write_text("\n".join(lines) + "\n", encoding="ascii")
    (out / "package_audit.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(out)


if __name__ == "__main__":
    main()
