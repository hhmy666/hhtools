"""Use the configuration directory selected by the calibration job."""

from pathlib import Path

REQUIRED = tuple(f'{name}.csv' for name in (
    'config_client_game', 'config_client_level_fuuu_dup', 'config_client_tile',
    'config_client_level_tile', 'config_level', 'config_level_list'))


def normalize_config(path):
    path = Path(path).expanduser().resolve()
    if (path / 'csv').is_dir():
        path /= 'csv'
    return path


def require_config(path=None):
    path = normalize_config(path) if path is not None else None
    if path is None:
        raise ValueError('未发现唯一可用的 ulinkconfig 仓库。请在左下角“设置”中选择配置目录（通常为 ~/ulinkconfig/csv）。')
    missing = [name for name in REQUIRED if not (path / name).is_file()]
    if missing:
        raise ValueError(f'配置目录 {path} 缺少：{"、".join(missing)}。请在“设置”中核对配置目录。')
    return path
