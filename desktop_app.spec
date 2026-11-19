# -*- mode: python ; coding: utf-8 -*-
from PyInstaller.utils.hooks import collect_all

webauthn_datas, webauthn_binaries, webauthn_hiddenimports = collect_all("webauthn")
google_api_datas, google_api_binaries, google_api_hiddenimports = collect_all("googleapiclient")
google_oauth_datas, google_oauth_binaries, google_oauth_hiddenimports = collect_all("google_auth_oauthlib")
keyring_datas, keyring_binaries, keyring_hiddenimports = collect_all("keyring")
crypto_datas, crypto_binaries, crypto_hiddenimports = collect_all("cryptography")

a = Analysis(
    ["desktop_app.py"],
    pathex=["."],
    binaries=webauthn_binaries + google_api_binaries + google_oauth_binaries + keyring_binaries + crypto_binaries,
    datas=webauthn_datas + google_api_datas + google_oauth_datas + keyring_datas + crypto_datas + [("vendor", "vendor"), ("index.html", "."), ("assets", "assets")],
    hiddenimports=webauthn_hiddenimports + google_api_hiddenimports + google_oauth_hiddenimports + keyring_hiddenimports + crypto_hiddenimports,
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
    name="VBCCPAS-Soft",
    icon="assets/society-logo.ico",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
)
