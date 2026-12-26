"""受管组件的实装清单和可重试的文件发布。"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import sqlite3
import tempfile
from pathlib import Path


INVENTORY = Path(".agov/INSTALLATION.json")
JOURNAL = Path(".agov/.install-journal.json")
COMPONENTS = ("hook", "docs", "knowledge")
HOST_FILES = {
    "trae": Path(".trae") / "hooks.json",
    "codex": Path(".codex") / "hooks.json",
    # pi 没有外部命令 hook：项目级扩展文件由 install.py 从 assets/hooks/pi.ts 写入，
    # 需要 project trust 才会加载（.pi/extensions 属受信任资源）。
    "pi": Path(".pi") / "extensions" / "agent-governance.ts",
}
# WorkBuddy 桌面端以 --setting-sources user 启动，只加载用户级 settings.json。
# 同机可并存 AI 版（~/.workbuddy-ai）与 CN 版（~/.workbuddy），各自只读自己的配置目录。
WORKBUDDY_HOST = "workbuddy"
WORKBUDDY_DIRS = (".workbuddy-ai", ".workbuddy")
HOST_NAMES = ("trae", "codex", WORKBUDDY_HOST, "pi")


def workbuddy_settings_paths():
    """WorkBuddy 用户级 settings.json 列表：$WORKBUDDY_CONFIG_DIR 优先（单一路径）；
    否则返回所有已存在的桌面端配置目录（AI 版与 CN 版并存时两个都写），都没有时回落 ~/.workbuddy。"""
    configured = os.environ.get("WORKBUDDY_CONFIG_DIR", "").strip()
    if configured:
        return [Path(configured).expanduser() / "settings.json"]
    home = Path.home()
    existing = [home / name / "settings.json"
                for name in WORKBUDDY_DIRS if (home / name).is_dir()]
    if existing:
        return existing
    return [home / ".workbuddy" / "settings.json"]


def workbuddy_settings_path():
    """单路径入口：取 workbuddy_settings_paths() 的第一个。"""
    return workbuddy_settings_paths()[0]


def host_path(host, root):
    """宿主配置文件路径：trae/codex/pi 在目标仓库内，workbuddy 在用户级配置目录。"""
    if host == WORKBUDDY_HOST:
        return workbuddy_settings_path()
    return Path(root) / HOST_FILES[host]


def host_configuration(host, root):
    """宿主配置摘要：workbuddy 多目录时对全部 settings.json 摘要再合成，单目录与旧版一致。"""
    if host == WORKBUDDY_HOST:
        paths = workbuddy_settings_paths()
        if len(paths) == 1:
            return digest(content(paths[0]))
        parts = [digest(content(path)) or "" for path in paths]
        if not any(parts):
            return None
        return digest("\n".join(parts).encode("ascii"))
    return digest(content(Path(root) / HOST_FILES[host]))


def digest(data):
    return hashlib.sha256(data).hexdigest() if data is not None else None


def content(path):
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None


def encode(record):
    return (json.dumps(record, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8")


def read_record(path):
    raw = content(path)
    if raw is None:
        return {}
    value = json.loads(raw.decode("utf-8"))
    if not isinstance(value, dict) or value.get("version") != 1:
        raise ValueError("无法读取 %s 的版本" % path.name)
    return value


def replace(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    name = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix="." + path.name + ".",
                                         delete=False) as temporary:
            name = temporary.name
            temporary.write(data)
            temporary.flush()
            os.fsync(temporary.fileno())
        try:
            os.replace(name, path)
        except PermissionError:
            # 宿主进程正打开目标（如运行中的 WorkBuddy 持有 settings.json）时无法原子替换，退回原位覆写。
            with open(path, "wb") as target:
                target.write(data)
                target.flush()
                os.fsync(target.fileno())
    finally:
        if name and Path(name).exists():
            Path(name).unlink()


class Publication:
    """发布前记录目标与新旧摘要，恢复时核验已经写过的文件。"""

    def __init__(self, root):
        self.root = root
        self.files = {}
        self.observed = {}

    def path(self, relative):
        relative = Path(relative)
        if relative.is_absolute() or ".." in relative.parts:
            raise ValueError("安装记录路径非法：" + str(relative))
        path = self.root / relative
        if not path.resolve().is_relative_to(self.root) or path.is_symlink():
            raise ValueError("安装路径指向受管目标以外：" + str(relative))
        return path

    def get(self, relative):
        relative = Path(relative)
        if relative in self.files:
            return self.files[relative][1]
        data = content(self.path(relative))
        self.observed[relative] = digest(data)
        return data

    def put(self, relative, data):
        relative = Path(relative)
        path = self.path(relative)
        old = content(path)
        if old != data:
            self.files[relative] = (digest(old), data)

    def apply(self, identity):
        if not self.files and not self.path(JOURNAL).exists():
            return
        path = self.path(JOURNAL)
        path.parent.mkdir(parents=True, exist_ok=True)
        # SQLite 跨进程锁在异常退出后由 OS 释放，恢复记录单独原子替换。
        lock = sqlite3.connect(str(path.with_name(".install-lock.db")))
        try:
            lock.execute("BEGIN EXCLUSIVE")
            self._apply_locked(path, identity)
        finally:
            lock.close()

    def rollback(self):
        journal = self.path(JOURNAL)
        if not journal.is_file():
            raise ValueError("没有未完成的安装")
        with sqlite3.connect(str(journal.with_name(".install-lock.db"))) as lock:
            lock.execute("BEGIN EXCLUSIVE")
            record = read_record(journal)
            if not record:
                raise ValueError("安装已经结束")
            changes = record["files"]
            originals = {}
            for name, entry in changes.items():
                if digest(content(self.path(name))) not in (entry["before"], entry["after"]):
                    raise ValueError("中断后目标已被其他操作修改：" + name)
                original = entry["original"]
                payload = None if original is None else base64.b64decode(original, validate=True)
                if digest(payload) != entry["before"]:
                    raise ValueError("恢复副本摘要不符：" + name)
                originals[name] = payload
            for name, entry in reversed(list(changes.items())):
                path = self.path(name)
                if digest(content(path)) == entry["before"]:
                    continue
                payload = originals[name]
                if payload is None:
                    path.unlink()
                else:
                    replace(path, payload)
            journal.unlink()

    def _apply_locked(self, path, identity):
        prior = read_record(path)
        for relative, expected in self.observed.items():
            if relative not in self.files and digest(content(self.path(relative))) != expected:
                raise ValueError("准备期间组件已改变，请重新执行：" + relative.as_posix())
        requested = {str(p.as_posix()): {"before": old, "after": digest(new)}
                     for p, (old, new) in self.files.items()}
        if prior:
            if prior.get("identity") != identity:
                raise ValueError("存在未完成安装，请以同一来源包与参数重试")
            planned = prior["files"]
            for name, entry in planned.items():
                actual = digest(content(self.path(name)))
                if actual not in (entry["before"], entry["after"]):
                    raise ValueError("中断后目标已被修改：" + name)
                if actual == entry["before"] and name not in requested:
                    raise ValueError("重试缺少尚未写入的文件：" + name)
            for name, entry in requested.items():
                if name not in planned or planned[name]["after"] != entry["after"]:
                    raise ValueError("与未完成安装的发布计划不一致：" + name)
        else:
            planned = requested
            for name, entry in planned.items():
                original = content(self.path(name))
                if digest(original) != entry["before"]:
                    raise ValueError("准备期间目标已改变，请重新执行：" + name)
                entry["original"] = None if original is None else base64.b64encode(original).decode("ascii")
            replace(path, encode({"version": 1, "identity": identity, "files": planned}))
        for relative, (old, new) in self.files.items():
            destination = self.path(relative)
            actual = digest(content(destination))
            if actual == digest(new):
                continue
            if actual != old:
                raise ValueError("发布期间目标已改变：" + relative.as_posix())
            replace(destination, new)
            if digest(content(destination)) != digest(new):
                raise OSError("写入后摘要不符：" + relative.as_posix())
        path.unlink()


def package_files(assets):
    """以安装包实际受管范围为准，校验包内摘要。"""
    snapshot = assets / "SNAPSHOT.txt"
    all_files = {}
    for component in COMPONENTS:
        base = assets / ".agov" / component
        all_files[component] = sorted(
            f.relative_to(assets) for f in base.rglob("*")
            if f.is_file() and "__pycache__" not in f.parts and f.suffix != ".pyc")
    if snapshot.is_file():
        entries = {}
        for line in snapshot.read_text(encoding="utf-8").splitlines()[3:]:
            code, sep, name = line.partition("  ")
            if sep:
                entries[name] = code
        for name, paths in all_files.items():
            listed = {path for path in entries if path.startswith("assets/.agov/" + name + "/")}
            if listed != {"assets/" + path.as_posix() for path in paths}:
                raise ValueError("安装包组件文件清单不符：" + name)
            for path in paths:
                if not digest(content(assets / path)).startswith(entries.get("assets/" + path.as_posix(), "!")):
                    raise ValueError("安装包文件与 SNAPSHOT 不符：" + path.as_posix())
    return all_files


def inventory(transaction, assets, selected, source_package, hosts):
    old = read_record(transaction.path(INVENTORY))
    pending = read_record(transaction.path(JOURNAL)).get("files", {})
    groups = {}
    for component, paths in package_files(assets).items():
        previous = old.get("components", {}).get(component, {})
        expected = {path.as_posix(): digest(content(assets / path)) for path in paths}
        names = set(previous.get("files", {})) | set(expected)
        actual = {name: digest(transaction.get(name)) for name in sorted(names)}
        matches = bool(expected) and {name: code for name, code in actual.items() if code} == expected
        same = previous.get("files") == actual
        source = previous.get("source") if same else None
        if component in selected and matches:
            source = source_package
        result = ("匹配来源包" if matches else "有差异或缺失") if component in selected else "本次未选择"
        groups[component] = {"source": source, "files": actual, "result": result}
    observed = {}
    for host in HOST_NAMES:
        if host in HOST_FILES:
            rel = HOST_FILES[host]
            current = digest(transaction.get(rel))
            changed = rel in transaction.files or rel.as_posix() in pending
        else:
            current = host_configuration(host, transaction.root)
            changed = hosts.get(host) == "已写入"
        previous = old.get("hosts", {}).get(host, {})
        result = hosts.get(host, "本次未操作")
        if changed:
            result = "已写入"
            trust = "需重新核对"
        elif current and current == previous.get("configuration"):
            trust = previous.get("trust", "未知")
            if host in hosts and previous.get("result") == "已写入":
                result = "已写入"
        else:
            trust = "未知"
        observed[host] = {"configuration": current, "result": result, "trust": trust}
    return {"version": 1, "components": groups, "hosts": observed}


def inspect(root, assets=None):
    """复验记录对应的磁盘摘要，历史包的组件仍可核对自身。"""
    publication = Publication(root)
    record = read_record(publication.path(INVENTORY))
    journal = read_record(publication.path(JOURNAL))
    changed, actuals = {}, {}
    candidate = package_files(assets) if assets and (assets / ".agov").is_dir() else {}
    for name, paths in candidate.items():
        actuals[name] = {p.as_posix(): digest(publication.get(p)) for p in paths}
    for name, entry in record.get("components", {}).items():
        changed[name] = [path for path, code in entry["files"].items()
                         if digest(publication.get(path)) != code]
    hosts = {}
    for name in HOST_NAMES:
        entry = record.get("hosts", {}).get(name, {})
        actual = host_configuration(name, root)
        hosts[name] = {**entry, "actual": actual, "trust": (
            entry.get("trust", "未知") if actual == entry.get("configuration") else "未知")}
    return {"record": record, "changed": changed, "hosts": hosts, "actuals": actuals,
            "interrupted": bool(journal)}
