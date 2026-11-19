# -*- mode: python ; coding: utf-8 -*-
from PyInstaller.utils.hooks import collect_all

keyring_datas, keyring_binaries, keyring_hiddenimports = collect_all("keyring")

a = Analysis(
    ["updater_app.py"],
    pathex=["."],
    binaries=keyring_binaries,
    datas=keyring_datas + [("assets", "assets")],
    hiddenimports=keyring_hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="VBCCPAS-Updater",
    icon="assets/society-logo.ico",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
)
