"""Explicit, secret-free DSH connection configuration validation."""
from __future__ import annotations

import os
import re
import shlex
import shutil
import string

from scripts.runner_installations import DSH_NAMES, dsh_desktop_cli, dsh_on_path

ENV_NAME = re.compile(r'TALK_DSH_CONNECTION_[A-Z0-9_]+_API_KEY\Z')
TARGET_ENV_NAME = re.compile(r'[A-Z][A-Z0-9_]*_API_KEY\Z')
SAFE_TOKEN = re.compile(r'[A-Za-z0-9._:/@\-]+\Z')
DIMENSIONS = ('runner_id', 'runtime', 'model_source', 'provider_id', 'connection_ref', 'model_id', 'model_alias')
PROFILES = ('review', 'tools')
PUBLIC_MAPPING_FIELDS = frozenset(DIMENSIONS + ('auth_type', 'api_key_env', 'target_api_key_env', 'command_template', 'tools_command_template'))


class ConnectionSetupError(RuntimeError):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


def _fail(code):
    raise ConnectionSetupError(code)


def _check_argv(parts, secret=None):
    if not parts:
        _fail('dsh_command_invalid')
    for part in parts:
        lower = part.lower()
        if (re.match(r'^--?(?:api[-_]?key|key|token|authorization)(?:=|:|$)', lower)
                or re.match(r'^authorization(?:\s*:|$)', lower)
                or re.match(r'^(?:-h|--header[= ])\s*authorization\s*:', lower)
                or re.match(r'^[a-z_][a-z0-9_]*(?:api_?key|token|authorization)=', lower)
                or (secret and secret in part)):
            _fail('dsh_command_invalid')


def _template_parts(template, require_model_id=True):
    if not isinstance(template, str) or not template:
        _fail('dsh_command_invalid')
    try:
        parsed = list(string.Formatter().parse(template))
        if any(spec or conversion for _, field, spec, conversion in parsed if field is not None):
            _fail('dsh_command_invalid')
        fields = [field for _, field, _, _ in parsed if field is not None]
        if not fields or not set(fields) <= {'model', 'model_id', 'native_home'}:
            _fail('dsh_command_invalid')
        if require_model_id and 'model_id' not in fields:
            _fail('dsh_command_invalid')
        parts = shlex.split(template, posix=True)
    except ValueError:
        _fail('dsh_command_invalid')
    _check_argv(parts)
    return parts


def resolve_connection(config, binding):
    recipe = config.get('dsh') if isinstance(config, dict) else None
    if not isinstance(recipe, dict) or recipe.get('enabled') is not True:
        _fail('dsh_connection_required')
    if not isinstance(binding, dict):
        _fail('dsh_connection_mismatch')
    ref = binding.get('connection_ref')
    connections = recipe.get('connections')
    entry = connections.get(ref) if isinstance(connections, dict) and isinstance(ref, str) else None
    if not isinstance(entry, dict):
        _fail('dsh_connection_required')
    if any(field not in PUBLIC_MAPPING_FIELDS for field in entry):
        _fail('dsh_connection_mismatch')
    for field in DIMENSIONS:
        expected = binding.get(field)
        if not isinstance(expected, str) or not SAFE_TOKEN.fullmatch(expected) or entry.get(field) != expected:
            _fail('dsh_connection_mismatch')
    target = entry.get('target_api_key_env')
    auth_type = entry.get('auth_type')
    if auth_type == 'api_key':
        if (not ENV_NAME.fullmatch(str(entry.get('api_key_env') or ''))
                or not TARGET_ENV_NAME.fullmatch(str(target or ''))
                or target.startswith('TALK_')):
            _fail('dsh_connection_mismatch')
    elif auth_type == 'native':
        if ('api_key_env' in entry
                or not TARGET_ENV_NAME.fullmatch(str(target or ''))
                or target.startswith('TALK_')):
            _fail('dsh_connection_mismatch')
    else:
        _fail('dsh_connection_mismatch')
    for field in ('command_template', 'tools_command_template'):
        if field in entry:
            _template_parts(entry[field], require_model_id=auth_type != 'native')
    return dict(entry)


def _connection_parts(entry, binding, profile, native_home):
    if profile not in PROFILES:
        _fail('dsh_task_profile_invalid')
    template = entry.get('command_template' if profile == 'review' else 'tools_command_template')
    parts = _template_parts(template, require_model_id=entry.get('auth_type') != 'native')
    parts = [part.replace('{model_id}', binding['model_id']) for part in parts]
    if native_home is not None:
        parts = [part.replace('{native_home}', str(native_home)) for part in parts]
    if any('{native_home}' in part for part in parts):
        _fail('dsh_command_invalid')
    return parts


def connection_command(entry, binding, profile, native_home=None):
    return shlex.join(_connection_parts(entry, binding, profile, native_home))


def _native_secret(name, environ=None):
    source = os.environ if environ is None else environ
    value = source.get(name)
    if (not isinstance(value, str) or not value.strip()) and os.name == 'nt':
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, 'Environment') as key:
                value, _ = winreg.QueryValueEx(key, name)
        except (OSError, ValueError):
            value = None
    if not isinstance(value, str) or not value.strip():
        _fail('dsh_connection_secret_missing')
    return value


def connection_environment(entry, environ=None):
    if entry.get('auth_type') == 'native':
        name = entry['target_api_key_env']
        return {name: _native_secret(name, environ)}
    source = os.environ if environ is None else environ
    value = source.get(entry['api_key_env'])
    if not isinstance(value, str) or not value.strip():
        _fail('dsh_connection_secret_missing')
    return {entry['target_api_key_env']: value}


def _launch_parts(entry, binding, profile, which, secret, native_home):
    parts = _connection_parts(entry, binding, profile, native_home)
    token = parts[0].replace('{model}', binding['model_alias'])
    # A bare official CLI name selects the local installation. An existing
    # absolute override wins, and missing custom wrappers fail as configured.
    bare = token.lower() in DSH_NAMES
    found = (dsh_desktop_cli() or which(token) or dsh_on_path(which)) if bare else which(token)
    if not found and os.path.isabs(token) and os.path.basename(token).lower() in DSH_NAMES:
        found = dsh_desktop_cli() or dsh_on_path(which)
    if not found:
        _fail('native_cli_missing')
    if isinstance(found, str) and os.path.isabs(found):
        parts[0] = found
    _check_argv([part.replace('{model}', binding['model_alias']) for part in parts], secret)
    return parts


def validate_command(entry, binding, profile='tools', *, which=shutil.which, secret=None, native_home=None):
    parts = _launch_parts(entry, binding, profile, which, secret, native_home)
    return [part.replace('{model}', binding['model_alias']) for part in parts]


def resolved_connection_command(entry, binding, profile, *, secret=None, native_home=None):
    return shlex.join(_launch_parts(entry, binding, profile, shutil.which, secret, native_home))


def validate_dsh_config(config):
    recipe = config.get('dsh')
    if recipe is None:
        return
    if (not isinstance(recipe, dict) or type(recipe.get('enabled')) is not bool
            or any(field not in {'enabled', 'task_profiles', 'connections'} for field in recipe)
            or not isinstance(recipe.get('task_profiles', {}), dict)
            or any(not isinstance(member, str) or not member or profile not in PROFILES
                   for member, profile in recipe.get('task_profiles', {}).items())
            or not isinstance(recipe.get('connections'), dict)):
        _fail('runtime_host_config_invalid')
    if recipe['enabled']:
        for ref, entry in recipe['connections'].items():
            if not isinstance(ref, str) or not ref or not isinstance(entry, dict) or entry.get('connection_ref') != ref:
                _fail('runtime_host_config_invalid')
            try:
                resolve_connection(config, entry)
            except ConnectionSetupError:
                _fail('runtime_host_config_invalid')
