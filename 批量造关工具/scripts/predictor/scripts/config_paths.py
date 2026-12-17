"""Use only the directory chosen by the parent process."""
from pathlib import Path


def require_config(path):
    if not path or not Path(path).is_dir():
        raise ValueError('请检查 CSV 配置目录。')
    return Path(path)
