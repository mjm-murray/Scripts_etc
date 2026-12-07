# -*- mode: python ; coding: utf-8 -*-
from PyInstaller.utils.hooks import collect_data_files
from PyInstaller.utils.hooks import collect_dynamic_libs

datas = [('C:/Users/mmurray/Documents/GitHub/Scripts_etc/meetings-recorder-tool/../meetings-transcriber-installer/resources/transcribe.ps1', 'resources'), ('C:/Users/mmurray/Documents/GitHub/Scripts_etc/meetings-recorder-tool/../meetings-transcriber-installer/resources/md-to-docx.py', 'resources')]
binaries = []
datas += collect_data_files('imageio_ffmpeg')
binaries += collect_dynamic_libs('imageio_ffmpeg')


a = Analysis(
    ['record_gui.py'],
    pathex=[],
    binaries=binaries,
    datas=datas,
    hiddenimports=[],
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
    name='MeetingTool',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
