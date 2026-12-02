"""
MudaRemote Build Script
Compiles MudaRemote (mudae_app.py: the web interface; --classic opens the
classic editor, --preset/--all run headless) into a standalone .exe using PyInstaller.

Usage:
    python build.py                   # Default: --onedir build
    python build.py --onefile          # Single-file build
    python build.py --console          # Build with console window visible
    python build.py --onefile --console
    python build.py --update-source-manifest  # No build; preserves exe_sha256
"""

import argparse
import hashlib
import json
import os
import sys

# The fake bridge and its generated fixture are for development and tests only; never packed.
UI_DEV_ONLY_FILES = ("bridge.fake.js", "fixture.schema.js")


def update_source_manifest(script_dir):
    """Refresh source fingerprints without modifying the executable checksum."""
    manifest_path = os.path.join(script_dir, "version.json")
    with open(manifest_path, "r", encoding="utf-8") as handle:
        manifest = json.load(handle)
    for entry in manifest["source_files"]:
        source_path = os.path.join(script_dir, *entry["path"].split("/"))
        with open(source_path, "rb") as source_file:
            entry["sha256"] = hashlib.sha256(source_file.read()).hexdigest()
    with open(manifest_path, "w", encoding="utf-8", newline="\n") as handle:
        json.dump(manifest, handle, indent=2, ensure_ascii=False)
        handle.write("\n")


def build(onefile=False, console=False, update_manifest=False):
    """Run PyInstaller to compile MudaRemote."""
    try:
        import PyInstaller.__main__
    except ImportError:
        print("[BUILD] ERROR: PyInstaller is not installed.")
        print("[BUILD] Install the pinned build dependencies with:")
        print(f"[BUILD]   {sys.executable} -m pip install -r requirements-dev.txt")
        sys.exit(1)

    script_dir = os.path.dirname(os.path.abspath(__file__))
    entry_point = os.path.join(script_dir, "mudae_app.py")
    icon_path = os.path.join(script_dir, "icon.png")
    emoji_assets_path = os.path.join(script_dir, "mudae_emoji_assets")
    release_spec = os.path.join(script_dir, "MudaRemote.spec")
    version_file = os.path.join(script_dir, "packaging", "windows_version_info.txt")
    spec_dir = os.path.join(script_dir, "build", "spec")
    os.makedirs(spec_dir, exist_ok=True)

    if not os.path.exists(entry_point):
        print(f"[BUILD] ERROR: {entry_point} not found.")
        sys.exit(1)

    if onefile:
        # The checked-in spec is the canonical release definition. Keeping CI,
        # local builds, metadata and antivirus-hardening flags in one place
        # prevents different machines from silently producing different layouts.
        args = [release_spec, "--noconfirm", "--clean"]
        print("[BUILD] Mode: Single file (.exe)")
    else:
        args = [
            entry_point,
            "--noconfirm",
            "--clean",
            "--noupx",
            "--name=MudaRemote",
            f"--specpath={spec_dir}",
            "--onedir",
            # Include mudae_bot.py as hidden import so the bundle contains all bot logic.
            "--hidden-import=mudae_bot",
            "--hidden-import=requests",
            "--hidden-import=discord",
            "--hidden-import=discord.ext.commands",
            "--hidden-import=discord.http",
            "--hidden-import=inquirer",
            "--collect-submodules=mudae_core",
            "--hidden-import=keyring",
            "--hidden-import=mudae_preset_editor",
            "--hidden-import=webview",
            f"--version-file={version_file}",
        ]
        if os.path.isdir(emoji_assets_path):
            args.append(f"--add-data={emoji_assets_path}{os.pathsep}mudae_emoji_assets")
        # The web interface (mudae_core.pc_host): page files and the settings schema.
        schema_dir = os.path.join(script_dir, "build", "ui_schema")
        import runpy
        runpy.run_path(os.path.join(script_dir, "android", "generate_schema.py"))["main"](script_dir, schema_dir)
        args.append(f"--add-data={schema_dir}{os.pathsep}ui_schema")
        for folder in ("shared", "pc"):
            for current, _dirs, files in os.walk(os.path.join(script_dir, "ui", folder)):
                target = os.path.relpath(current, script_dir).replace(os.sep, "/")
                for name in sorted(files):
                    if name not in UI_DEV_ONLY_FILES:  # development only
                        args.append(f"--add-data={os.path.join(current, name)}{os.pathsep}{target}")
        print("[BUILD] Mode: Directory (faster startup)")

    if onefile:
        print("[BUILD] Window and icon settings: MudaRemote.spec")
    else:
        # IMPORTANT: We MUST use --console (not --windowed) because the exe needs to
        # spawn visible console windows for headless bot mode (--preset).
        # The console is hidden programmatically via ctypes when launching the GUI.
        args.append("--console")
        if console:
            print("[BUILD] Window: Console (always visible)")
        else:
            print("[BUILD] Window: Console (hidden automatically in GUI mode)")

        if os.path.exists(icon_path):
            args.append(f"--icon={icon_path}")
            print(f"[BUILD] Icon: {icon_path}")
        else:
            print(f"[BUILD] WARNING: icon.png not found at {icon_path}, building without icon.")

    print(f"\n[BUILD] Starting PyInstaller...\n{'='*60}")
    print(f"[BUILD] Command: pyinstaller {' '.join(args)}\n")

    PyInstaller.__main__.run(args)

    print(f"\n{'='*60}")
    print("[BUILD] Build complete!")
    if onefile:
        output_path = os.path.join(script_dir, "dist", "MudaRemote.exe")
    else:
        output_path = os.path.join(script_dir, "dist", "MudaRemote", "MudaRemote.exe")
    print(f"[BUILD] Output: {output_path}")
    if os.path.isfile(output_path):
        with open(output_path, "rb") as executable:
            digest = hashlib.sha256(executable.read()).hexdigest()
        print(f"[BUILD] SHA256: {digest}")
        if update_manifest:
            if not onefile:
                print("[BUILD] ERROR: --update-manifest requires --onefile.")
                sys.exit(1)
            manifest_path = os.path.join(script_dir, "version.json")
            update_source_manifest(script_dir)
            with open(manifest_path, "r", encoding="utf-8") as handle:
                manifest = json.load(handle)
            manifest["exe_sha256"] = digest
            with open(manifest_path, "w", encoding="utf-8", newline="\n") as handle:
                json.dump(manifest, handle, indent=2, ensure_ascii=False)
                handle.write("\n")
            print("[BUILD] Updated version.json checksums for this exact release set.")
    print("[BUILD] Make sure presets.json is in the same directory as the .exe when running.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Build MudaRemote into a standalone .exe")
    parser.add_argument("--onefile", action="store_true", help="Build as a single .exe file (slower startup)")
    parser.add_argument("--console", action="store_true", help="Show console window (useful for debugging)")
    parser.add_argument("--update-manifest", action="store_true", help="Write the exact one-file EXE checksum to version.json")
    parser.add_argument("--update-source-manifest", action="store_true", help="Refresh source hashes without building or changing exe_sha256")
    args = parser.parse_args()

    if args.update_source_manifest:
        if args.update_manifest or args.onefile or args.console:
            parser.error("--update-source-manifest cannot be combined with build options")
        update_source_manifest(os.path.dirname(os.path.abspath(__file__)))
    else:
        build(onefile=args.onefile, console=args.console, update_manifest=args.update_manifest)
