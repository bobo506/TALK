"""Discover public runner installation paths without opening native configuration."""
from __future__ import annotations

import os
from pathlib import Path
import re
import shutil


CODEX_NAMES = {'codex.exe', 'codex'}
DSH_NAMES = {'dsh.cmd', 'dsh.exe', 'dsh'}
WORKBUDDY_NAMES = {'workbuddy.exe', 'workbuddy-app.exe'}


def _installed(value, names):
    if not isinstance(value, (str, Path)) or not value:
        return None
    path = Path(value)
    return path if path.is_absolute() and path.name.lower() in names and path.is_file() else None


def _installation_roots(product):
    for name, suffix in (('LOCALAPPDATA', ('Programs', product)),
                         ('PROGRAMFILES', (product,)), ('PROGRAMFILES(X86)', (product,))):
        root = os.environ.get(name)
        if root and Path(root).is_absolute():
            yield Path(root).joinpath(*suffix)


def _desktop_codex():
    injected = _installed(os.environ.get('CODEX_APP_RUNTIME_CLI_PATH'), CODEX_NAMES)
    if injected:
        return injected
    local = os.environ.get('LOCALAPPDATA')
    if not local or not Path(local).is_absolute():
        return None
    root = Path(local) / 'OpenAI' / 'Codex' / 'bin'
    try:
        return max((exe for exe in root.glob('*/codex.exe')
                    if re.fullmatch(r'[0-9a-fA-F]{16}', exe.parent.name) and exe.is_file()),
                   key=lambda exe: (exe.stat().st_mtime_ns, exe.parent.name), default=None)
    except OSError:
        return None


def _codex_on_path():
    shims = []
    for name in ('codex.exe', 'codex', 'codex.cmd'):
        value = shutil.which(name)
        executable = _installed(value, CODEX_NAMES)
        if executable:
            return executable
        shim = _installed(value, {'codex.cmd', 'codex.bat'})
        if shim:
            shims.append(shim)
    for shim in shims:
        package = shim.parent / 'node_modules' / '@openai' / 'codex'
        preferred = (package / 'node_modules/@openai/codex-win32-x64/vendor'
                     / 'x86_64-pc-windows-msvc/bin/codex.exe')
        if preferred.is_file():
            return preferred
        match = next((path for path in sorted(package.rglob('codex.exe')) if path.is_file()), None)
        if match:
            return match
    return None


def codex_executable(configured=None, *, discover_first=False):
    if configured is not None and (not isinstance(configured, str) or not Path(configured).is_absolute()
                                   or Path(configured).name.lower() not in CODEX_NAMES):
        return None
    pinned = _installed(configured, CODEX_NAMES)
    if pinned and not discover_first:
        return str(pinned)
    selected = _desktop_codex() or _codex_on_path() or pinned
    return str(selected) if selected else None


def codex_recipe():
    executable = codex_executable()
    return {'enabled': True, 'executable': executable, 'auto_discover': True} if executable else None


def _windows_fixed_drives():
    if os.name != 'nt':
        return
    import ctypes
    kernel = ctypes.windll.kernel32
    mask = kernel.GetLogicalDrives()
    for index in range(26):
        if mask & (1 << index):
            root = f'{chr(ord("A") + index)}:\\'
            if kernel.GetDriveTypeW(root) == 3:  # DRIVE_FIXED
                yield Path(root)


def dsh_desktop_cli():
    override = os.environ.get('DSH_DESKTOP_HOME')
    roots = [Path(override)] if override and Path(override).is_absolute() else []
    roots.extend(_installation_roots('DeepSeek Harness'))
    roots.extend(drive / 'DeepSeek Harness' for drive in _windows_fixed_drives())
    for root in roots:
        shim = root / 'resources/runtime/cli/bin/dsh.cmd'
        if shim.is_file() and dsh_desktop_command(shim):
            return str(shim)
    return None


def dsh_desktop_command(shim):
    """The installed Desktop shim's argv, without a Windows batch shell."""
    path = Path(shim)
    if not path.is_absolute() or tuple(part.lower() for part in path.parts[-5:]) != (
            'resources', 'runtime', 'cli', 'bin', 'dsh.cmd'):
        return None
    root = path.parents[4]
    electron = root / 'DeepSeek Harness.exe'
    archive = root / 'resources/app.asar'
    if not electron.is_file() or not archive.is_file():
        return None
    entry = archive / 'dsh/node_modules/@deepseek-ai/dsh-desktop-host/lib/cli.js'
    return [str(electron), '--expose-internals', str(entry)]


def dsh_on_path(which):
    return next((found for name in ('dsh.cmd', 'dsh', 'dsh.exe') if (found := which(name))), None)


def workbuddy_launcher():
    candidates = [os.environ.get('WORKBUDDY_EXE')]
    candidates.extend(root / 'WorkBuddy.exe' for root in _installation_roots('WorkBuddy'))
    for candidate in candidates:
        if candidate and Path(candidate).is_absolute() and Path(candidate).is_file():
            return Path(candidate)
    return _installed(shutil.which('WorkBuddy.exe'), WORKBUDDY_NAMES)


def workbuddy_recipe():
    profile = os.environ.get('USERPROFILE')
    if not profile or not Path(profile).is_absolute():
        return None
    models_home = Path(profile) / '.workbuddy'
    if not (models_home / 'models.json').is_file():
        return None
    launcher = workbuddy_launcher()
    return {'executable': str(launcher), 'models_home': str(models_home)} if launcher else None


def workbuddy_runtime(executable):
    path = _installed(executable, WORKBUDDY_NAMES)
    if not path:
        return None
    if path.name.lower() == 'workbuddy-app.exe':
        return path if (path.parent / 'resources/app.asar').is_file() else None
    candidates = []
    for folder in (path.parent / 'versions').glob('*'):
        if re.fullmatch(r'\d+(?:\.\d+){1,3}', folder.name):
            app = folder / 'WorkBuddy-app.exe'
            if app.is_file() and (folder / 'resources/app.asar').is_file():
                candidates.append((tuple(map(int, folder.name.split('.'))), app))
    # Legacy desktop-connected models only need the launcher. The embedded CLI
    # probe separately requires the resource archive before running the engine.
    return max(candidates, default=((), path))[1]
