"""Verify that the vendored inference and model snapshots match."""

import hashlib
import json
from pathlib import Path


def verify_model_release():
    root = Path(__file__).resolve().parent
    manifest = json.loads((root / "release.json").read_text(encoding="utf-8"))
    files = {file.relative_to(root).as_posix(): file
             for file in (*root.glob("*.py"), *root.glob("sim_core/*.py"), *root.glob("models/*.json"))}
    if manifest["sha256"].keys() != files.keys():
        raise ValueError("关键结构工具内置玩家模型缺少文件或混用了其他版本。")
    for name, file in files.items():
        if hashlib.sha256(file.read_bytes()).hexdigest() != manifest["sha256"][name]:
            raise ValueError(f"关键结构工具内置玩家模型的 {name} 与当前版本不匹配。")
