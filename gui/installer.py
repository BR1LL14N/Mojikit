"""Simple, zero-dependency Tkinter GUI installer for Mojikit .mjkpatch packages."""

from __future__ import annotations

import argparse
import queue
import sys
import threading
from pathlib import Path
from typing import Any

from core import __version__
from core.patcher import (
    check_base_fingerprints,
    inspect_patch_package,
    install_patch_package,
    list_installed_patches,
    uninstall_installed_patch,
    verify_installed_patch,
)


def _resource_path(rel_path: str) -> Path:
    """Resolve bundled asset path cleanly both in source tree and PyInstaller onefile builds."""
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))
    return (base / rel_path).resolve()


class InstallerController:
    """Headless controller encapsulating all .mjkpatch installer state and operations."""

    def __init__(self) -> None:
        self.patch_path: Path | None = None
        self.manifest: dict[str, Any] | None = None
        self.game_dir: Path | None = None
        self.installed_patches: list[dict[str, Any]] = []

    def load_patch(self, patch_path: str | Path) -> dict[str, Any]:
        try:
            resolved = Path(patch_path).resolve()
            manifest = inspect_patch_package(resolved)
        except (FileNotFoundError, ValueError, OSError) as exc:
            self.patch_path = None
            self.manifest = None
            return {"ok": False, "error": str(exc), "summary": None}

        self.patch_path = resolved
        self.manifest = manifest
        summary = {
            "patch_id": str(manifest.get("patch_id") or ""),
            "package_key": str(manifest.get("package_key") or ""),
            "title": str(manifest.get("title") or manifest.get("slug") or ""),
            "engine": str(manifest.get("engine") or ""),
            "target_locale": str(manifest.get("target_locale") or ""),
            "patch_version": str(manifest.get("patch_version") or ""),
            "mode": str(manifest.get("mode") or ""),
            "partial": bool(manifest.get("partial", False)),
            "author": str(manifest.get("author") or ""),
            "notes": str(manifest.get("notes") or ""),
            "file_count": len(manifest.get("files") or []),
            "base_hash_count": len(manifest.get("base_fingerprints") or {}),
            "warnings": list(manifest.get("warnings") or []),
        }
        return {"ok": True, "error": "", "summary": summary}

    def set_game_dir(self, game_dir: str | Path) -> dict[str, Any]:
        resolved = Path(game_dir).resolve()
        if not resolved.is_dir():
            return {"ok": False, "error": f"Game directory not found: {resolved}"}
        self.game_dir = resolved
        self.refresh_installed()
        return {"ok": True, "error": "", "game_dir": str(resolved)}

    def refresh_installed(self) -> list[dict[str, Any]]:
        if self.game_dir is None or not self.game_dir.is_dir():
            self.installed_patches = []
            return []
        self.installed_patches = list_installed_patches(self.game_dir)
        return list(self.installed_patches)

    def check_compatibility(self) -> dict[str, Any]:
        if self.manifest is None or self.game_dir is None:
            return {
                "status": "pending",
                "message": "Select both a .mjkpatch file and the target game directory.",
                "checks": [],
            }
        base_fps = self.manifest.get("base_fingerprints") or {}
        if not base_fps:
            return {
                "status": "no_hashes",
                "message": "Package has no base file fingerprints (overlay/unchecked).",
                "checks": [],
            }
        try:
            ok, checks = check_base_fingerprints(self.game_dir, base_fps)
        except (NotADirectoryError, ValueError, OSError) as exc:
            return {"status": "error", "message": str(exc), "checks": []}

        if ok:
            return {
                "status": "compatible",
                "message": f"Compatible ({len(checks)}/{len(checks)} base file hash(es) matched).",
                "checks": checks,
            }
        mismatched = [c for c in checks if c["status"] != "ok"]
        return {
            "status": "mismatch",
            "message": f"Version mismatch ({len(mismatched)}/{len(checks)} base file(s) differ or missing).",
            "checks": checks,
        }

    def install(self, *, force: bool = False) -> dict[str, Any]:
        if self.patch_path is None or self.manifest is None:
            return {"ok": False, "error": "No .mjkpatch package loaded."}
        if self.game_dir is None:
            return {"ok": False, "error": "No target game directory selected."}
        try:
            result = install_patch_package(self.patch_path, self.game_dir, force=force)
            self.refresh_installed()
            return {"ok": True, "error": "", "result": result}
        except (
            FileNotFoundError,
            NotADirectoryError,
            ValueError,
            NotImplementedError,
            RuntimeError,
            OSError,
        ) as exc:
            return {"ok": False, "error": str(exc), "result": None}

    def verify(self, patch_id: str) -> dict[str, Any]:
        if self.game_dir is None:
            return {"ok": False, "error": "No target game directory selected.", "details": []}
        ok, details = verify_installed_patch(self.game_dir, patch_id)
        return {"ok": ok, "error": "" if ok else "Verification failed.", "details": details}

    def uninstall(self, patch_id: str) -> dict[str, Any]:
        if self.game_dir is None:
            return {"ok": False, "error": "No target game directory selected.", "actions": []}
        try:
            actions = uninstall_installed_patch(self.game_dir, patch_id)
            self.refresh_installed()
            return {"ok": True, "error": "", "actions": actions}
        except (FileNotFoundError, NotADirectoryError, ValueError, OSError) as exc:
            return {"ok": False, "error": str(exc), "actions": []}


def launch_gui(
    initial_patch: str | None = None,
    initial_game_dir: str | None = None,
) -> int:
    """Launch the Mojikit Tkinter patch installer window."""
    try:
        import tkinter as tk
        from tkinter import filedialog, messagebox, ttk
    except ImportError as exc:
        print(
            f"Error: Tkinter is not available in this Python installation ({exc}). "
            "Use CLI commands 'mojikit patch-install / patch-verify / patch-uninstall' instead.",
            file=sys.stderr,
        )
        return 1

    ctrl = InstallerController()
    event_queue: queue.Queue[tuple[str, Any]] = queue.Queue()
    busy = {"active": False}

    root = tk.Tk()
    root.title(f"Mojikit Patch Installer v{__version__}")
    root.geometry("680x560")
    root.minsize(580, 480)

    # Load optional Mojikit icon gracefully
    icon_ref: dict[str, Any] = {"photo": None}
    icon_file = _resource_path("assets/icon.png")
    if icon_file.is_file():
        try:
            photo = tk.PhotoImage(file=str(icon_file))
            icon_ref["photo"] = photo
            root.iconphoto(True, photo)
        except tk.TclError:
            pass

    main_frame = ttk.Frame(root, padding=14)
    main_frame.pack(fill="both", expand=True)
    main_frame.columnconfigure(1, weight=1)

    # Header
    header = ttk.Frame(main_frame)
    header.grid(row=0, column=0, columnspan=3, sticky="ew", pady=(0, 10))
    ttk.Label(header, text="Mojikit Patch Installer", font=("TkDefaultFont", 14, "bold")).pack(anchor="w")
    ttk.Label(
        header,
        text="Install, verify, or uninstall portable .mjkpatch localization packages safely with .bak backups.",
    ).pack(anchor="w")

    # Row 1: Patch picker
    patch_var = tk.StringVar()
    ttk.Label(main_frame, text="Patch (.mjkpatch):").grid(row=1, column=0, sticky="w", pady=4)
    ttk.Entry(main_frame, textvariable=patch_var).grid(row=1, column=1, sticky="ew", padx=6, pady=4)

    # Row 2: Game dir picker
    game_var = tk.StringVar()
    ttk.Label(main_frame, text="Game Directory:").grid(row=2, column=0, sticky="w", pady=4)
    ttk.Entry(main_frame, textvariable=game_var).grid(row=2, column=1, sticky="ew", padx=6, pady=4)

    # Row 3: Patch info card
    info_frame = ttk.LabelFrame(main_frame, text="Package Summary", padding=8)
    info_frame.grid(row=3, column=0, columnspan=3, sticky="ew", pady=(8, 6))
    info_var = tk.StringVar(value="No .mjkpatch file loaded.")
    ttk.Label(info_frame, textvariable=info_var, justify="left", wraplength=620).pack(anchor="w")

    # Row 4: Compatibility status + Force toggle
    status_row = ttk.Frame(main_frame)
    status_row.grid(row=4, column=0, columnspan=3, sticky="ew", pady=4)
    compat_var = tk.StringVar(value="Status: Pending — select a patch and game folder.")
    ttk.Label(status_row, textvariable=compat_var, font=("TkDefaultFont", 9, "bold")).pack(side="left")
    force_var = tk.BooleanVar(value=False)
    force_chk = ttk.Checkbutton(status_row, text="Force install on version mismatch", variable=force_var)
    force_chk.pack(side="right")

    # Row 5: Installed patches selector
    installed_row = ttk.Frame(main_frame)
    installed_row.grid(row=5, column=0, columnspan=3, sticky="ew", pady=4)
    ttk.Label(installed_row, text="Installed Patch:").pack(side="left")
    installed_var = tk.StringVar()
    installed_combo = ttk.Combobox(installed_row, textvariable=installed_var, state="readonly", width=36)
    installed_combo.pack(side="left", padx=8, fill="x", expand=True)

    # Row 6: Action buttons
    btn_row = ttk.Frame(main_frame)
    btn_row.grid(row=6, column=0, columnspan=3, sticky="ew", pady=(6, 6))

    # Row 7: Progress + Log
    progress = ttk.Progressbar(main_frame, mode="indeterminate")
    progress.grid(row=7, column=0, columnspan=3, sticky="ew", pady=(0, 6))

    log_frame = ttk.LabelFrame(main_frame, text="Activity Log", padding=6)
    log_frame.grid(row=8, column=0, columnspan=3, sticky="nsew")
    main_frame.rowconfigure(8, weight=1)
    log_text = tk.Text(log_frame, height=11, wrap="word", state="disabled")
    log_scroll = ttk.Scrollbar(log_frame, orient="vertical", command=log_text.yview)
    log_text.configure(yscrollcommand=log_scroll.set)
    log_text.pack(side="left", fill="both", expand=True)
    log_scroll.pack(side="right", fill="y")

    action_buttons: list[ttk.Button] = []

    def append_log(message: str) -> None:
        log_text.configure(state="normal")
        log_text.insert("end", message + "\n")
        log_text.see("end")
        log_text.configure(state="disabled")

    def set_busy(is_busy: bool) -> None:
        busy["active"] = is_busy
        state = "disabled" if is_busy else "normal"
        for btn in action_buttons:
            btn.configure(state=state)
        force_chk.configure(state=state)
        if is_busy:
            progress.start(12)
        else:
            progress.stop()

    def update_status_and_installed() -> None:
        compat = ctrl.check_compatibility()
        compat_var.set(f"Status: {compat['message']}")
        installed = ctrl.refresh_installed()
        keys = [item["package_key"] for item in installed]
        installed_combo["values"] = keys
        if keys:
            if installed_var.get() not in keys:
                installed_var.set(keys[0])
        else:
            installed_var.set("")

    def load_patch_from_path(path_str: str) -> None:
        if not path_str.strip():
            return
        patch_var.set(path_str)
        res = ctrl.load_patch(path_str)
        if not res["ok"]:
            info_var.set(f"Failed to load patch: {res['error']}")
            append_log(f"[ERROR] {res['error']}")
            update_status_and_installed()
            return
        s = res["summary"]
        lines = [
            f"Title: {s['title']} | Engine: {s['engine']} | Locale: {s['target_locale']}",
            f"Patch ID: {s['patch_id']} (v{s['patch_version']}) | Mode: {s['mode']}"
            + (" [partial]" if s["partial"] else ""),
            f"Files: {s['file_count']} | Base Fingerprints: {s['base_hash_count']}"
            + (f" | Author: {s['author']}" if s["author"] else ""),
        ]
        if s["notes"]:
            lines.append(f"Notes: {s['notes']}")
        for w in s["warnings"]:
            lines.append(f"Warning: {w}")
        info_var.set("\n".join(lines))
        append_log(f"[LOADED] {s['patch_id']} ({s['mode']}, {s['file_count']} files)")
        update_status_and_installed()

    def load_game_dir_from_path(dir_str: str) -> None:
        if not dir_str.strip():
            return
        game_var.set(dir_str)
        res = ctrl.set_game_dir(dir_str)
        if not res["ok"]:
            append_log(f"[ERROR] {res['error']}")
        else:
            append_log(f"[GAME DIR] {res['game_dir']}")
        update_status_and_installed()

    def browse_patch() -> None:
        chosen = filedialog.askopenfilename(
            title="Select Mojikit Patch Package",
            filetypes=[("Mojikit Patch", "*.mjkpatch *.zip"), ("All Files", "*.*")],
        )
        if chosen:
            load_patch_from_path(chosen)

    def browse_game_dir() -> None:
        chosen = filedialog.askdirectory(title="Select Target Game Directory")
        if chosen:
            load_game_dir_from_path(chosen)

    def run_in_background(label: str, fn: Any) -> None:
        if busy["active"]:
            return
        set_busy(True)
        append_log(f"[START] {label}...")

        def _worker() -> None:
            try:
                result = fn()
                event_queue.put(("done", (label, result)))
            except Exception as exc:  # pragma: no cover - defensive UI guard
                event_queue.put(("error", (label, str(exc))))

        threading.Thread(target=_worker, daemon=True).start()

    def on_install() -> None:
        if ctrl.manifest is None and patch_var.get().strip():
            load_patch_from_path(patch_var.get().strip())
        if ctrl.game_dir is None and game_var.get().strip():
            load_game_dir_from_path(game_var.get().strip())
        compat = ctrl.check_compatibility()
        use_force = bool(force_var.get())
        if compat["status"] == "mismatch" and not use_force:
            proceed = messagebox.askyesno(
                "Game Version Mismatch",
                f"{compat['message']}\n\nYour game files do not match the expected base SHA-256 hashes. "
                "Installing anyway may fail or behave unexpectedly.\n\nForce install anyway?",
            )
            if not proceed:
                append_log("[CANCELLED] Install aborted due to version mismatch.")
                return
            use_force = True
        run_in_background("Install Patch", lambda: ctrl.install(force=use_force))

    def on_verify() -> None:
        pid = installed_var.get().strip() or (
            str(ctrl.manifest.get("package_key") or "") if ctrl.manifest else ""
        )
        if not pid:
            append_log("[ERROR] No installed patch selected to verify.")
            return
        run_in_background(f"Verify ({pid})", lambda: ctrl.verify(pid))

    def on_uninstall() -> None:
        pid = installed_var.get().strip()
        if not pid:
            append_log("[ERROR] No installed patch selected to uninstall.")
            return
        if not messagebox.askyesno(
            "Confirm Uninstall",
            f"Uninstall '{pid}' and restore original .bak files?",
        ):
            return
        run_in_background(f"Uninstall ({pid})", lambda: ctrl.uninstall(pid))

    def poll_queue() -> None:
        try:
            while True:
                kind, payload = event_queue.get_nowait()
                set_busy(False)
                if kind == "error":
                    label, err = payload
                    append_log(f"[FAILED] {label}: {err}")
                    messagebox.showerror(label, err)
                else:
                    label, res = payload
                    if not res.get("ok"):
                        append_log(f"[FAILED] {label}: {res.get('error', 'Unknown error')}")
                        for line in res.get("details", []):
                            append_log(f"  {line}")
                        messagebox.showerror(label, res.get("error") or "\n".join(res.get("details", [])))
                    else:
                        append_log(f"[OK] {label} completed successfully.")
                        if res.get("result"):
                            r = res["result"]
                            append_log(
                                f"  Deployed {r['file_count']} file(s) -> {r['manifest_path']}"
                            )
                        for line in res.get("details", [])[:20]:
                            append_log(f"  {line}")
                        for act in res.get("actions", [])[:20]:
                            append_log(f"  {act}")
                update_status_and_installed()
        except queue.Empty:
            pass
        root.after(100, poll_queue)

    browse_patch_btn = ttk.Button(main_frame, text="Browse...", command=browse_patch)
    browse_patch_btn.grid(row=1, column=2, pady=4)
    browse_game_btn = ttk.Button(main_frame, text="Browse...", command=browse_game_dir)
    browse_game_btn.grid(row=2, column=2, pady=4)

    install_btn = ttk.Button(btn_row, text="Install Patch", command=on_install)
    install_btn.pack(side="left", padx=(0, 6))
    verify_btn = ttk.Button(btn_row, text="Verify", command=on_verify)
    verify_btn.pack(side="left", padx=(0, 6))
    uninstall_btn = ttk.Button(btn_row, text="Uninstall", command=on_uninstall)
    uninstall_btn.pack(side="left", padx=(0, 6))
    refresh_btn = ttk.Button(btn_row, text="Refresh", command=update_status_and_installed)
    refresh_btn.pack(side="right")

    action_buttons.extend(
        [browse_patch_btn, browse_game_btn, install_btn, verify_btn, uninstall_btn, refresh_btn]
    )

    if initial_patch:
        load_patch_from_path(initial_patch)
    if initial_game_dir:
        load_game_dir_from_path(initial_game_dir)

    root.after(100, poll_queue)
    root.mainloop()
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="mojikit-installer",
        description="Launch the Mojikit desktop GUI installer for portable .mjkpatch packages.",
    )
    parser.add_argument(
        "patch_file",
        nargs="?",
        default=None,
        help="Optional .mjkpatch file to pre-load on startup.",
    )
    parser.add_argument(
        "--game-dir",
        default=None,
        help="Optional target game directory to pre-select on startup.",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return launch_gui(initial_patch=args.patch_file, initial_game_dir=args.game_dir)


if __name__ == "__main__":
    raise SystemExit(main())
