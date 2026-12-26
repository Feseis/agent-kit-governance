"""文档类型与状态的单一真源：允许组合、默认值、历史态与展示顺序。

类型（kind）描述文档角色，状态（status）描述生命周期；两者分开定义，
避免「待办类型 / 待办状态」撞名和已完成待办借用「生效」。
"""
from __future__ import annotations

STATUS_ORDER = ("生效", "待办", "已完成", "搁置", "已废弃", "已删除")
HISTORICAL_STATUS = frozenset({"已废弃", "已删除"})
RECENT_STATUSES = frozenset({"生效", "待办", "已完成"})

KIND_ORDER = ("decision", "spec", "manual", "todo", "draft", "archive")
KIND_LABELS = {
    "decision": "决策",
    "spec": "规范",
    "manual": "手册",
    "todo": "任务",
    "draft": "草稿",
    "archive": "归档",
}

# 每个类型允许的状态；顺序按 STATUS_ORDER 展示。
KIND_STATUSES = {
    "decision": ("生效", "搁置", "已废弃", "已删除"),
    "spec": ("生效", "搁置", "已废弃", "已删除"),
    "manual": ("生效", "搁置", "已废弃", "已删除"),
    "todo": ("待办", "已完成", "搁置", "已废弃", "已删除"),
    "draft": ("生效", "搁置", "已废弃", "已删除"),
    "archive": ("生效", "搁置", "已废弃", "已删除"),
}

DEFAULT_STATUS = {
    "decision": "生效",
    "spec": "生效",
    "manual": "生效",
    "todo": "待办",
    "draft": "生效",
    "archive": "生效",
}

# 待办就绪度（readiness）：不改变生命周期 status，仅细化「待办」桶内的可执行状态。
# 空值表示未标注；仅 todo 类型允许设置。
READINESS_ORDER = ("进行中", "可做", "待排期", "保留", "待定", "阻塞")
READINESS_KINDS = frozenset({"todo"})

# 已废弃必须指向后继条目的类型；待办/草稿/归档允许直接放弃或合并。
REQUIRES_SUCCESSOR = {
    "已废弃": frozenset({"decision", "spec", "manual"}),
}


def allowed_statuses(kind: str) -> tuple:
    return KIND_STATUSES.get(kind, ())


def is_allowed(kind: str, status: str) -> bool:
    return status in allowed_statuses(kind)


def default_status(kind: str) -> str:
    return DEFAULT_STATUS.get(kind, "生效")


def requires_successor(kind: str, status: str) -> bool:
    return kind in REQUIRES_SUCCESSOR.get(status, ())


def readiness_allowed(kind: str) -> bool:
    return kind in READINESS_KINDS


def is_allowed_readiness(value: str) -> bool:
    return value in READINESS_ORDER


def readiness_label(value) -> str:
    return value if value else "未标注"


def is_historical(status: str) -> bool:
    return status in HISTORICAL_STATUS


def kind_label(kind: str) -> str:
    return KIND_LABELS.get(kind, kind)


def model_metadata() -> dict:
    """供 docs.json 与预览页使用的确定性元数据。"""
    return {
        "statuses": list(STATUS_ORDER),
        "historical": [s for s in STATUS_ORDER if s in HISTORICAL_STATUS],
        "recent_statuses": [s for s in STATUS_ORDER if s in RECENT_STATUSES],
        "kinds": [{"id": k, "label": KIND_LABELS[k]} for k in KIND_ORDER],
        "allowed": {k: list(v) for k, v in KIND_STATUSES.items()},
        "defaults": dict(DEFAULT_STATUS),
        "readiness": list(READINESS_ORDER),
        "readiness_kinds": sorted(READINESS_KINDS),
    }
