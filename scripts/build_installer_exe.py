#!/usr/bin/env python3
"""Optional helper to build a reusable standalone MojikitInstaller executable via PyInstaller."""

from __future__ import annotations

import argparse
import importlib.util
import os
import subprocess
import sys
import tempfile
from pathlib import Path

WORKSPACE_ROOT = Path(__file__).resolve().parent.parent


def _try_build_ico(png_path: Path, out_ico: Path) -> Path | None:
    if not png_path.is_file():
        return None
    try:
        from PIL import Image
    except ImportError:
        return None
    try:
        im = Image.open(png_path).convert("RGBA")
        out_ico.parent.mkdir(parents=True, exist_ok=True)
        im.save(out_ico, format="ICO", sizes=[(256, 256), (128, 128), (64, 64), (32, 32), (16, 16)])
        return out_ico
    except OSError:
        return None


def build_pyinstaller_command(
    output_dir: str | Path,
    *,
    onefile: bool = True,
    icon_ico: str | Path | None = None,
    work_dir: str | Path | None = None,
) -> list[str]:
    """Construct the PyInstaller CLI invocation for bundling gui/installer.py."""
    out_path = Path(output_dir).resolve()
    entry_script = (WORKSPACE_ROOT / "gui" / "installer.py").resolve()
    icon_png = (WORKSPACE_ROOT / "assets" / "icon.png").resolve()

    cmd: list[str] = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--windowed",
        "--onefile" if onefile else "--onedir",
        "--name",
        "MojikitInstaller",
        "--distpath",
        str(out_path),
        "--collect-submodules",
        "engines",
        "--collect-submodules",
        "core",
    ]
    if work_dir is not None:
        cmd.extend(["--workpath", str(Path(work_dir).resolve())])
        cmd.extend(["--specpath", str(Path(work_dir).resolve())])
    if icon_png.is_file():
        cmd.extend(["--add-data", f"{icon_png}{os.pathsep}assets"])
    if icon_ico is not None and Path(icon_ico).is_file():
        cmd.extend(["--icon", str(Path(icon_ico).resolve())])

    cmd.append(str(entry_script))
    return cmd


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="build_installer_exe.py",
        description="Build a reusable standalone MojikitInstaller executable using PyInstaller.",
    )
    parser.add_argument(
        "--out-dir",
        default=str(WORKSPACE_ROOT / "dist"),
        help="Output directory for the built executable (default: dist/).",
    )
    parser.add_argument(
        "--onedir",
        action="store_true",
        help="Build a directory bundle instead of a single --onefile executable.",
    )
    args = parser.parse_args(argv)

    if importlib.util.find_spec("PyInstaller") is None:
        print(
            "Error: PyInstaller is not installed. Install optional packager extra first:\n"
            '  pip install -e ".[packager]"',
            file=sys.stderr,
        )
        return 1

    with tempfile.TemporaryDirectory(prefix="mojikit_pyi_") as tmp:
        tmp_path = Path(tmp)
        ico_path = _try_build_ico(WORKSPACE_ROOT / "assets" / "icon.png", tmp_path / "mojikit.ico")
        if ico_path is None:
            print("Note: Pillow not installed or icon missing; building without embedded Windows .ico.")

        cmd = build_pyinstaller_command(
            args.out_dir,
            onefile=not args.onedir,
            icon_ico=ico_path,
            work_dir=tmp_path / "work",
        )
        print("Running:", " ".join(cmd))
        res = subprocess.run(cmd, cwd=str(WORKSPACE_ROOT), check=False)
        if res.returncode != 0:
            return res.returncode

    print(f"\nBuild complete -> {Path(args.out_dir).resolve()}")
    print(
        "Note: Unsigned Windows executables may trigger a Microsoft Defender SmartScreen prompt "
        "on other PCs. Share one reusable MojikitInstaller.exe alongside small .mjkpatch files."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
