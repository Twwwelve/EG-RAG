"""Open the configured vault through Obsidian's registered local URI."""
import json
import os
from pathlib import Path
from urllib.parse import urlencode


def vault_uri(vault, registry_path=None):
    target=Path(vault).resolve()
    registry=Path(registry_path) if registry_path else Path(os.environ.get('APPDATA',''))/'obsidian/obsidian.json'
    try:
        registered=json.loads(registry.read_text(encoding='utf-8'))
    except (OSError,ValueError):
        raise ValueError(f'请先在 Obsidian 中选择“打开文件夹作为仓库”，打开 {target}，然后重试。') from None
    for identity, entry in registered.get('vaults',{}).items():
        if isinstance(entry,dict) and isinstance(entry.get('path'),str) and Path(entry['path']).resolve()==target:
            return 'obsidian://open?'+urlencode({'vault':identity})
    raise ValueError(f'当前知识库尚未登记到 Obsidian。请在 Obsidian 中打开文件夹：{target}')


def open_vault(vault):
    uri=vault_uri(vault)
    if os.name!='nt':
        raise ValueError('当前本机打开适配器仅支持 Windows。')
    try:
        os.startfile(uri)
    except OSError:
        raise ValueError('无法唤起 Obsidian。请先启动一次 Obsidian，注册本机链接协议后重试。') from None
    return {'requested':True,'vault':str(Path(vault).resolve())}
