#!/usr/bin/env python3
"""脚本位置解析：技能包（源仓库/打包产物）与已安装仓库 `.agov/scripts/` 均可用。

用法（各分发脚本与随安装复制的校验脚本共用）：
  import _paths
  pkg = _paths.package_root(args.skill_dir)   # 技能包根；已安装 .agov/scripts/ 下运行时为 None
  root = _paths.skill_root(args.skill_dir)    # 技能包根，缺失时回落到仓库根或脚本父目录
  scripts = _paths.scripts_dir(pkg)           # 技能包/产物内 scripts/；不传参数为脚本所在目录
  assets = _paths.require_assets(root)        # 缺包时给可读提示并退出 2
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

ENV = "AGENT_GOVERNANCE_SKILL_DIR"


def script_dir() -> Path:
    return Path(__file__).resolve().parent


def _looks_like_skill(path: Path) -> bool:
    return (path / "SKILL.md").is_file() or (path / "assets" / ".agov").is_dir()


def installed_root() -> Path | None:
    """脚本位于已安装仓库 `.agov/scripts/` 时返回仓库根，否则 None。"""
    here = script_dir()
    if here.name == "scripts" and here.parent.name == ".agov":
        return here.parent.parent
    return None


def package_root(explicit: str = "") -> Path | None:
    """解析技能包根目录；已安装仓库 `.agov/scripts/` 且未显式指定时返回 None。

    显式/环境变量指向非法目录时报可读错误（退出码 2）。
    """
    for source, raw in (("--skill-dir", explicit), (ENV, os.environ.get(ENV, ""))):
        val = str(raw or "").strip()
        if not val:
            continue
        p = Path(val).expanduser().resolve()
        if p.is_dir() and _looks_like_skill(p):
            return p
        print("[agent-governance] %s 指向的不是技能包目录：%s（应包含 SKILL.md 或 assets/.agov）"
              % (source, p), file=sys.stderr)
        raise SystemExit(2)
    parent = script_dir().parent
    if _looks_like_skill(parent):
        return parent
    return None


def skill_root(explicit: str = "") -> Path:
    """技能包根；位于已安装仓库 `.agov/scripts/` 时回落到仓库根。"""
    pkg = package_root(explicit)
    if pkg is not None:
        return pkg
    return installed_root() or script_dir().parent


def scripts_dir(root: Path | None = None) -> Path:
    """脚本目录：传 root 取 `<root>/scripts`；不传取本脚本所在目录（安装后即 `.agov/scripts/`）。"""
    if root is None:
        return script_dir()
    return Path(root) / "scripts"


def require_assets(root: Path) -> Path:
    assets = Path(root) / "assets"
    if not (assets / ".agov").is_dir():
        print("[agent-governance] 安装源缺失：%s" % (assets / ".agov"), file=sys.stderr)
        print("  源仓库请先打包：py -3 tools/package.py --to ..\\agent-governance-installer", file=sys.stderr)
        print("  再用产物目录执行，或设置 %s 指向技能包目录" % ENV, file=sys.stderr)
        raise SystemExit(2)
    return assets
