"""Bounded ZIP extraction shared by official tools and user vehicle MODs."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import zipfile


@dataclass(frozen=True)
class ZipLimits:
    files: int = 50000
    member_bytes: int = 1024**3
    total_bytes: int = 8 * 1024**3
    ratio: int = 1000
    reserve_bytes: int = 256 * 1024**2


MOD_LIMITS = ZipLimits()
TOOL_LIMITS = ZipLimits(files=100000, member_bytes=2 * 1024**3)
RESERVED = re.compile(r"^(?:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\.|$)", re.I)


def check_cancel(check):
    if check():
        raise InterruptedError("ZIPの展開を中止しました。既存のキャッシュは保持されます。")


def is_link(path):
    info = Path(path).lstat()
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400))


def extract_checked(archive, destination, check=lambda: False, limits=MOD_LIMITS):
    destination = Path(destination).resolve()
    with zipfile.ZipFile(archive) as source:
        members = source.infolist()
        if len(members) > limits.files:
            raise ValueError("ZIPのファイル数が上限を超えています。")
        total, seen, planned = 0, set(), []
        # Validate every entry before creating any output files.
        for member in members:
            check_cancel(check)
            name = member.filename.replace("\\", "/").rstrip("/")
            parts = name.split("/")
            mode = member.external_attr >> 16
            if (not name or PurePosixPath(name).is_absolute() or
                    any(p in {"", ".", ".."} or p.endswith((" ", ".")) or RESERVED.match(p)
                        for p in parts) or re.search(r'[\x00-\x1f<>:"|?*]', name) or
                    stat.S_ISLNK(mode) or
                    (stat.S_IFMT(mode) not in {0, stat.S_IFREG, stat.S_IFDIR})):
                raise ValueError("安全でないZIP内のパスです: " + name)
            key = name.casefold()
            if key in seen:
                raise ValueError("ZIP内のパスが重複しています: " + name)
            seen.add(key)
            target = destination.joinpath(*parts)
            if not target.resolve().is_relative_to(destination):
                raise ValueError("ZIPの展開先が保存領域外です: " + name)
            for parent in [target, *target.parents]:
                if parent == destination:
                    break
                if parent.exists() and is_link(parent):
                    raise ValueError("ZIPの展開先にリンクがあります: " + name)
            if (member.file_size > limits.member_bytes or
                    member.file_size > max(1, member.compress_size) * limits.ratio):
                raise ValueError("ZIPの単体容量または圧縮率が上限を超えています: " + name)
            total += member.file_size
            if total > limits.total_bytes:
                raise ValueError("ZIPの合計展開容量が上限を超えています。")
            planned.append((member, target))
        probe = destination
        while not probe.exists():
            probe = probe.parent
        if shutil.disk_usage(probe).free < total + limits.reserve_bytes:
            raise ValueError("ZIPを展開する空き容量が不足しています（256 MiBの余裕を保持）。")
        actual_total = 0
        for member, target in planned:
            check_cancel(check)
            if member.is_dir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            actual = 0
            with source.open(member) as incoming, target.open("xb") as output:
                while block := incoming.read(1024 * 1024):
                    check_cancel(check)
                    actual += len(block)
                    actual_total += len(block)
                    if actual > member.file_size or actual > limits.member_bytes or actual_total > limits.total_bytes:
                        raise ValueError("ZIPの実際の展開容量が上限を超えています。")
                    output.write(block)
            if actual != member.file_size:
                raise ValueError("ZIPの展開容量が記録と一致しません: " + member.filename)
