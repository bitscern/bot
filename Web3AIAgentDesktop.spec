# -*- mode: python ; coding: utf-8 -*-

# 排除项目脚本，避免打包到 _MEIPASS 导致 FileNotFoundError
_EXCLUDE = ('app_frontend.py', 'backend_worker.py', 'dingtalk_command_listener.py',
            'monitor_worker.ps1', 'run_dingtalk_listener.ps1', 'start_all.ps1',
            'stop_all.ps1', 'status_all.ps1')

a = Analysis(
    ['desktop_app.py'],
    pathex=[],
    binaries=[],
    datas=[],
    hiddenimports=[],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=['pyi_rth_meipass_fix.py'],
    excludes=[],
    noarchive=False,
    optimize=0,
)
a.datas = [x for x in a.datas if not any(n in str(x) for n in _EXCLUDE)]
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name='Web3AIAgentDesktop',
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
    icon=['C:\\Users\\86137\\web3_ai_agent\\app_icon.ico'],
)
