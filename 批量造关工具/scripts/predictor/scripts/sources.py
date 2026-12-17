"""Read-only template resolution and local preference / model loading."""

from __future__ import annotations


import hashlib
import json


from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "运行数据"
MODELS = ROOT / "resources" / "models"
MODEL_RELEASE = Path("resources/model-release.json")
MODEL_RUNTIME = frozenset(path.name for path in (ROOT / "scripts").glob("*.py"))

FALLBACK_REPOSITORY = Path.home() / "tileleveltemplate" / "Template"
STANDARD_RELATIVE = Path("Tile/Assets/Resources/TileMatchLevelData")
MAX_TEMPLATE_BYTES = 2 * 1024 * 1024


from sim_core.template_reader import parse_level_bytes


def _json(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (ValueError, OSError):
        return {}


def model_path() -> Path:
    return MODELS / "online-player-model.json"


def is_model_component(relative: Path) -> bool:
    return (relative.parts[:2] == ("resources", "models") and relative.suffix == ".json"
            or relative.parts[:2] == ("scripts", "sim_core") and relative.suffix == ".py"
            or relative.parent == Path("scripts") and relative.name in MODEL_RUNTIME)


def verify_model_release(root=ROOT):
    manifest = root / MODEL_RELEASE
    if not manifest.is_file():
        raise ValueError("缺少模型校验清单，请恢复同一次 Git 提交中的代码和模型。")
    info = _json(manifest)
    digests = info.get("sha256")
    if (info.get("version") != 1 or not isinstance(digests, dict)
            or "resources/models/online-player-model.json" not in digests
            or not all(f"scripts/{name}" in digests for name in MODEL_RUNTIME)):
        raise ValueError("模型校验清单损坏，请恢复同一次 Git 提交中的代码和模型。")
    component_dirs = (root / "resources/models", root / "scripts/sim_core")
    actual_files = {path.relative_to(root).as_posix()
                    for directory in component_dirs for path in directory.rglob("*")
                    if path.is_file() and is_model_component(path.relative_to(root))}
    extra = sorted(actual_files - digests.keys())
    if extra:
        raise ValueError(f"{Path(extra[0]).name} 未出现在模型校验清单中，请核对工具版本。")
    for name, expected in digests.items():
        relative = Path(name)
        if relative.is_absolute() or ".." in relative.parts or not is_model_component(relative):
            raise ValueError("模型校验清单存在无效条目，请核对工具版本。")
        try:
            actual = hashlib.sha256((root / relative).read_bytes()).hexdigest()
        except OSError as exc:
            raise ValueError(f"缺少 {relative.name}，请恢复同一次 Git 提交中的代码和模型。") from exc
        if actual != expected:
            raise ValueError(f"{relative.name} 与模型校验清单不一致，请恢复同一次 Git 提交中的代码和模型。")
