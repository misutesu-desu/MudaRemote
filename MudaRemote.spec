# -*- mode: python ; coding: utf-8 -*-
from pathlib import Path
from PyInstaller.utils.hooks import collect_submodules

project_root = Path(SPECPATH)

# The web interface: page files plus the settings schema made from the editor source.
import runpy
schema_dir = project_root / 'build' / 'ui_schema'
runpy.run_path(str(project_root / 'android' / 'generate_schema.py'))['main'](str(project_root), str(schema_dir))
# The exe never carries the development fake bridge or its fixture.
ui_datas = [(str(p), p.parent.relative_to(project_root).as_posix())
            for folder in ('shared', 'pc') for p in sorted((project_root / 'ui' / folder).rglob('*'))
            if p.is_file() and p.name not in ('bridge.fake.js', 'fixture.schema.js')]
hiddenimports = [
    'mudae_bot',
    'mudae_preset_editor',
    'mudae_core',
    'requests',
    'discord',
    'discord.ext.commands',
    'discord.http',
    'inquirer',
    'keyring',
    'webview',
]
hiddenimports += collect_submodules('mudae_core')

a = Analysis(
    [str(project_root / 'mudae_app.py')],
    pathex=[str(project_root)],
    binaries=[],
    datas=[(str(project_root / 'mudae_emoji_assets'), 'mudae_emoji_assets'),
           (str(schema_dir), 'ui_schema')] + ui_datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name='MudaRemote',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    # Packed binaries are more likely to trigger heuristic antivirus engines.
    # Keep UPX disabled even when it happens to be installed on the build host.
    upx=False,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=[str(project_root / 'icon.png')],
    version=str(project_root / 'packaging' / 'windows_version_info.txt'),
)
