"""Local checkout discovery and directory receipts for completed template syncs."""
import hashlib
import hmac
import json
import logging
import os
import time
from collections import deque
from pathlib import Path


SYNC_DIRECTORY_KEYS = {'template':'repo', 'tile':'tileRepo'}
TILE_ASSETS = Path('Assets/Resources/TileMatchLevelData')
SUFFIXES = {'repo':Path('tileleveltemplate/Template'), 'tileRepo':Path('tile/Tile') / TILE_ASSETS}


def discover_directories(keys, home, workspace):
    found = {key:'' for key in keys}
    if not keys:
        return found

    def check(parent):
        for key in keys:
            path = parent / SUFFIXES[key]
            if not found[key] and path.is_dir():
                found[key] = str(path.resolve())

    for parent in (home, home/'Documents', home/'Projects', workspace):
        check(parent)
    if all(found.values()):
        return found

    # Look for checkouts under other work folders without traversing large assets or caches.
    skip = {'Library','AppData','node_modules','Assets','Temp','build','target','vendor',
            'tileleveltemplate','tile','Applications','Pictures','Movies','Music'}
    pending = deque([(home, 0)])
    deadline = time.monotonic() + 1
    visited = 0
    while pending and time.monotonic() < deadline:
        parent, depth = pending.popleft()
        check(parent)
        if all(found.values()):
            break
        if depth >= 3 or visited >= 3000:
            continue
        try:
            with os.scandir(parent) as entries:
                children = []
                for entry in entries:
                    visited += 1
                    if visited >= 3000 or time.monotonic() >= deadline:
                        break
                    if not entry.name.startswith('.') and entry.name not in skip and entry.is_dir(follow_symlinks=False):
                        children.append(Path(entry.path))
                pending.extend((child, depth + 1) for child in sorted(children))
        except OSError as exc:
            logging.warning('自动查找仓库时跳过目录 %s · %s',parent,exc)
    return found


def repository_directory(key, path):
    suffixes = (Path('Template'),) if key == 'repo' else (Path('Tile') / TILE_ASSETS, TILE_ASSETS)
    for suffix in suffixes:
        if (path/suffix).is_dir():
            return (path/suffix).resolve()
    if not path.is_dir():
        raise ValueError('找不到模板仓库目录。' if key == 'repo' else '找不到 Tile 仓目录。')
    return path


def _directory_signature(secret, target, folder, issued):
    stat = folder.stat()
    data = json.dumps(['sync-directory',target,str(folder),stat.st_dev,stat.st_ino,issued]).encode()
    return hmac.new(secret,data,hashlib.sha256).hexdigest()


def completed_folders(rows, secret):
    issued = int(time.time())
    folders = {}
    for row in rows:
        target = row['target']
        if target in folders or row['status'] not in ('created','replaced','same'):
            continue
        path = Path(row['path']).parent
        try:
            signature = _directory_signature(secret,target,path,issued)
        except OSError as exc:
            logging.warning('同步后无法读取目录 %s · %s',path,exc)
            continue
        folders[target] = dict(target=target,path=str(path),token=f'{issued}.{signature}')
    return list(folders.values())


def confirmed_folder(body, settings, secret):
    target, token = body.get('target'), body.get('token')
    if not isinstance(target,str) or target not in SYNC_DIRECTORY_KEYS or not isinstance(token,str):
        raise ValueError('请选择本次同步成功的目录。')
    timestamp, _, signature = token.partition('.')
    folder = settings[SYNC_DIRECTORY_KEYS[target]]
    if not folder or not timestamp.isascii() or not timestamp.isdigit() or len(timestamp)>12:
        raise ValueError('同步目录凭据无效。')
    issued = int(timestamp)
    path = Path(folder)
    if not 0 <= time.time()-issued <= 86400 or not path.is_dir() or path.resolve()!=path:
        raise ValueError('同步目录已移动或凭据已过期。')
    if not hmac.compare_digest(signature.encode(),_directory_signature(secret,target,path,issued).encode()):
        raise ValueError('同步目录已变更或凭据无效。')
    return folder
