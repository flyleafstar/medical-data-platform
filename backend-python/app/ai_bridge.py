"""通过 importlib 无冲突加载仓库内 ai-ascend-qwen/app 生产算法模块."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import ModuleType

PROD_ROOT = Path(__file__).resolve().parent.parent.parent
AI_APP_DIR = PROD_ROOT / "ai-ascend-qwen" / "app"

_CACHE: dict[str, ModuleType] = {}


def load_ai_module(module_stem: str) -> ModuleType:
    if module_stem in _CACHE:
        return _CACHE[module_stem]
    file_path = AI_APP_DIR / f"{module_stem}.py"
    if not file_path.is_file():
        raise FileNotFoundError(f"未找到 AI 算法模块: {file_path}")
    mod_name = f"_lingshu_ai_{module_stem}"
    spec = importlib.util.spec_from_file_location(mod_name, str(file_path))
    if spec is None or spec.loader is None:
        raise ImportError(f"无法加载模块 spec: {file_path}")
    mod = importlib.util.module_from_spec(spec)
    import sys

    sys.modules[mod_name] = mod
    spec.loader.exec_module(mod)
    _CACHE[module_stem] = mod
    return mod
