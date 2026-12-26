"""Python 内联脚本静态分析：只读表达式白名单与写目标提取。

供 cmd_policy / gate 使用：
- `readonly_expr(code)`：`python -c` 只读白名单，严格 AST 枚举允许节点、模块与只读方法，
  `open` 仅允许只读模式；任何未识别节点、动态属性或危险调用一律拒绝（fail-closed）。
- `analyze_script(code)`：提取写/执行目标，用于 build 下 Python heredoc/-c 的受保护路径判定：
  - status=safe：无写操作，或全部写目标可静态解析（由调用方再核对受保护路径）；
  - status=writes：targets 列出可解析目标（wildcard=True 表示目录下全部文件）；
  - status=unknown：存在无法解析的写/执行操作，调用方继续走原有行内扫描（fail-closed）。
"""
from __future__ import annotations

import ast
import os
import re

import _common as C

MAX_CODE = C.limit("max_code")

# ---------------------------------------------------------------- 只读表达式白名单

RO_MODULE_ATTRS = {
    "json": {"load", "loads", "dumps"},
    "re": {"match", "search", "findall", "finditer", "fullmatch", "sub", "split",
           "compile", "escape", "IGNORECASE", "MULTILINE", "DOTALL", "VERBOSE",
           "I", "M", "S", "X"},
    "math": {"ceil", "floor", "fabs", "sqrt", "pow", "log", "log2", "log10", "exp",
             "sin", "cos", "tan", "pi", "e", "isnan", "isinf", "gcd", "lcm",
             "factorial", "comb", "perm", "trunc", "isfinite"},
    "datetime": {"datetime", "date", "time", "timedelta", "timezone"},
    "pathlib": {"Path", "PurePath", "PurePosixPath", "PureWindowsPath"},
    "collections": {"Counter", "defaultdict", "OrderedDict", "deque", "namedtuple"},
    "itertools": {"chain", "islice", "groupby", "product", "combinations",
                  "permutations", "zip_longest", "count", "cycle", "repeat",
                  "starmap", "tee", "accumulate"},
    "string": {"ascii_letters", "ascii_lowercase", "ascii_uppercase", "digits",
               "hexdigits", "octdigits", "punctuation", "printable", "whitespace"},
    "subprocess": {"run", "check_output"},
    "sqlite3": {"connect"},
    "os": {"path", "getcwd", "listdir", "sep", "name"},
}

# 二级模块的只读属性（如 os.path.getsize）：必须显式列名，不按前缀猜
RO_DOTTED_ATTRS = {
    ("os", "path"): {
        "abspath", "basename", "commonpath", "commonprefix", "dirname",
        "exists", "getatime", "getctime", "getmtime", "getsize", "isabs",
        "isdir", "isfile", "islink", "ismount", "join", "lexists", "normcase",
        "normpath", "realpath", "relpath", "samefile", "split", "splitext",
    },
}

RO_SAFE_ATTRS = {
    # 容器与字符串只读/本地方法
    "get", "keys", "values", "items", "copy", "count", "index",
    "append", "extend", "insert", "pop", "sort", "reverse", "update",
    "setdefault", "add", "discard", "union", "intersection", "difference",
    "split", "rsplit", "splitlines", "strip", "lstrip", "rstrip",
    "lower", "upper", "title", "capitalize", "startswith", "endswith",
    "find", "rfind", "isdigit", "isalpha", "isalnum", "isspace",
    "join", "format", "encode", "decode", "zfill", "ljust", "rjust", "center",
    # pathlib 只读
    "read_text", "read_bytes", "exists", "is_file", "is_dir", "is_absolute",
    "is_relative_to", "glob", "rglob", "iterdir", "resolve", "joinpath",
    "with_name", "with_suffix", "name", "stem", "suffix", "suffixes",
    "parent", "parents", "parts", "cwd", "home", "as_posix", "as_uri",
    "stat", "lstat",
    # 正则 match 对象与文件只读
    "group", "groups", "groupdict", "span", "start", "end", "pattern", "flags",
    "read", "readline", "readlines", "close", "seek", "tell", "encoding",
    # datetime
    "year", "month", "day", "hour", "minute", "second", "microsecond",
    "isoformat", "timestamp", "strftime", "weekday", "now", "today",
    "fromisoformat", "date", "time",
    # subprocess 结果的只读属性
    "stdout", "stderr", "returncode", "args",
}

RO_BUILTINS = {
    "print", "len", "sorted", "list", "dict", "set", "tuple", "range",
    "enumerate", "zip", "map", "filter", "any", "all", "sum", "min", "max",
    "int", "float", "str", "bool", "round", "abs", "isinstance", "chr", "ord",
    "repr", "format", "open", "reversed", "slice", "iter", "next",
}
RO_READ_OPEN_MODES = {"", "r", "rb", "rt", "rU", "U", "ru"}
RO_STMT_NODES = (ast.Expr, ast.Assign, ast.AugAssign, ast.For, ast.While,
                 ast.If, ast.With, ast.Import, ast.ImportFrom, ast.Pass,
                 ast.Break, ast.Continue, ast.Assert)

SQL_MAX = C.limit("sql_max")
SQL_START_RE = re.compile(r"^\s*(select|with|values)\b", re.IGNORECASE)
SQL_FORBIDDEN_RE = re.compile(
    r"(?i)\b(insert|update|delete|drop|create|alter|attach|detach|pragma|"
    r"vacuum|reindex|begin|commit|rollback|savepoint|release|load_extension|"
    r"writefile|readfile|edit|fts3_tokenizer)\b")
SQL_REPLACE_INTO_RE = re.compile(r"(?i)\breplace\s+into\b")
SQLITE_RO_URI_RE = re.compile(r"(?i)[?&]mode=ro(?:&|$)")
SQLITE_BAD_MODE_RE = re.compile(r"(?i)[?&]mode=(?!ro(?:&|$))[^&]*")
# 只读 PRAGMA 白名单：无赋值、无括号赋值；写型 PRAGMA 与未列入的一律拒
SQL_PRAGMA_RO = {
    "journal_mode", "page_count", "page_size", "freelist_count",
    "schema_version", "user_version", "integrity_check", "quick_check",
    "table_info", "table_xinfo", "table_list", "index_list", "index_info",
    "index_xinfo", "foreign_key_list", "database_list", "compile_options",
    "collation_list", "function_list", "module_list", "pragma_list",
}
SQL_PRAGMA_STMT_RE = re.compile(r"(?is)^\s*pragma\s+([a-z_][a-z0-9_]*)\s*(?:\([^()]*\))?\s*;?\s*$")


def _sql_readonly(text) -> bool:
    """SQL 字符串是否为单条只读查询（与 sqlite_ro.py 约束同口径的保守静态判定）。"""
    s = str(text or "").strip()
    sql_max = C.limit("sql_max")
    if not s or len(s) > sql_max:
        return False
    for line in s.splitlines():
        if line.strip().startswith("."):
            return False
    pm = SQL_PRAGMA_STMT_RE.match(s)
    if pm:
        return "=" not in s and pm.group(1).lower() in SQL_PRAGMA_RO
    if not SQL_START_RE.match(s):
        return False
    if ";" in s:
        body = s.rstrip()
        if not body.endswith(";"):
            return False
        body = body[:-1].rstrip()
        if ";" in body:
            return False
        s = body
    if SQL_FORBIDDEN_RE.search(s) or SQL_REPLACE_INTO_RE.search(s):
        return False
    return True


def _sqlite_connect_ok(node) -> bool:
    """sqlite3.connect 仅允许 file: URI + mode=ro + uri=True 且参数为字面量。"""
    db_node = None
    if len(node.args) > 1:
        return False
    if node.args:
        db_node = node.args[0]
    uri = False
    for kw in node.keywords:
        if kw.arg is None:
            return False
        if kw.arg == "database":
            if db_node is not None:
                return False
            db_node = kw.value
        elif kw.arg == "uri":
            if not (isinstance(kw.value, ast.Constant) and kw.value.value is True):
                return False
            uri = True
        else:
            return False
    if not uri or db_node is None:
        return False
    if not (isinstance(db_node, ast.Constant) and isinstance(db_node.value, str)):
        return False
    target = db_node.value.strip()
    # file: 后必须有内容；仅接受带 mode=ro 查询参数的 URI
    if not target.lower().startswith("file:") or len(target) <= 5:
        return False
    if not SQLITE_RO_URI_RE.search(target):
        return False
    if SQLITE_BAD_MODE_RE.search(target):
        return False
    return True


def _argv_readonly(parts: list) -> bool:
    """subprocess argv 必须是纯字面量只读命令；复用 cmd_policy 单一真源。"""
    if not parts or any(not isinstance(p, str) or not p for p in parts):
        return False
    verb = parts[0].replace("\\", "/").rsplit("/", 1)[-1].lower()
    for suf in (".exe", ".bat", ".cmd", ".ps1"):
        if verb.endswith(suf):
            verb = verb[:-len(suf)]
    if verb in ("python", "python3", "py", "node", "bash", "sh", "zsh",
                "cmd", "powershell", "pwsh", "awk", "find", "sed", "xargs") \
            or re.match(r"^python\d+(\.\d+)?$", verb):
        return False
    try:
        import cmd_policy as P
    except Exception:
        return False
    if verb not in (set(P.READ_SIMPLE) | {"git", "gh"}):
        return False
    import shlex
    cmd = " ".join(shlex.quote(p) for p in parts)
    try:
        res = P.analyze(cmd)
    except Exception:
        return False
    if not (res.get("ok") and res.get("segments") and res.get("all_read")):
        return False
    seg = res["segments"][0]
    return (seg.get("verb") or "") not in P.CONTROL_FLOW_WORDS


def _subprocess_call_ok(node, attr: str) -> bool:
    if attr not in ("run", "check_output"):
        return False
    if len(node.args) != 1 or not isinstance(node.args[0], (ast.List, ast.Tuple)):
        return False
    parts = []
    for elt in node.args[0].elts:
        if not (isinstance(elt, ast.Constant) and isinstance(elt.value, str)):
            return False
        parts.append(elt.value)
    if not _argv_readonly(parts):
        return False
    allowed_kw = {"capture_output", "text", "encoding", "errors", "timeout",
                  "check", "input", "universal_newlines", "shell"}
    for kw in node.keywords:
        if kw.arg is None or kw.arg not in allowed_kw:
            return False
        if kw.arg == "shell":
            if not (isinstance(kw.value, ast.Constant) and kw.value.value is False):
                return False
        elif not isinstance(kw.value, ast.Constant):
            return False
    return True


def _literal_params(node) -> bool:
    if isinstance(node, ast.Constant):
        return isinstance(node.value, (str, bytes, int, float, bool, type(None)))
    if isinstance(node, (ast.Tuple, ast.List, ast.Set)):
        return all(_literal_params(elt) for elt in node.elts)
    if isinstance(node, ast.Dict):
        return all(k is not None and _literal_params(k) for k in node.keys) \
            and all(_literal_params(v) for v in node.values)
    return False


class _Reject(Exception):
    pass


def _mode_is_readonly(mode_node) -> bool:
    if mode_node is None:
        return True
    if not isinstance(mode_node, ast.Constant) or not isinstance(mode_node.value, str):
        raise _Reject("open 模式必须为字面量")
    return mode_node.value in RO_READ_OPEN_MODES


class _ReadOnlyVisitor(ast.NodeVisitor):
    """严格白名单遍历：未显式允许的节点/调用直接拒绝。"""

    def __init__(self):
        self.scopes = [set()]
        self.module_aliases = {}
        self.from_modules = {}
        self.callables = set(RO_BUILTINS)
        self.sqlite_conns = set()
        self.sqlite_cursors = set()

    def _call_module_attr(self, node):
        func = node.func
        if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name):
            mod = self.module_aliases.get(func.value.id)
            if mod:
                return mod, func.attr
        if isinstance(func, ast.Name) and func.id in self.from_modules:
            return self.from_modules[func.id]
        return None, None

    def _sqlite_kind(self, node):
        """返回 sqlite 只读连接/游标表达式类型；未识别返回 None。"""
        if isinstance(node, ast.Name):
            if node.id in self.sqlite_conns:
                return "conn"
            if node.id in self.sqlite_cursors:
                return "cursor"
            return None
        if isinstance(node, ast.Call):
            mod, attr = self._call_module_attr(node)
            if mod == "sqlite3" and attr == "connect" and _sqlite_connect_ok(node):
                return "conn"
            func = node.func
            if isinstance(func, ast.Attribute):
                kind = self._sqlite_kind(func.value)
                if kind and func.attr == "execute" and node.args \
                        and isinstance(node.args[0], ast.Constant) \
                        and isinstance(node.args[0].value, str) \
                        and _sql_readonly(node.args[0].value):
                    return "cursor"
                if kind and func.attr == "cursor":
                    return "cursor"
        return None

    def visit(self, node):
        method = "visit_" + type(node).__name__
        fn = getattr(self, method, None)
        if fn is None:
            raise _Reject("不允许的语法节点：%s" % type(node).__name__)
        return fn(node)

    def visit_Module(self, node):
        for stmt in node.body:
            self.visit(stmt)

    def visit_Expr(self, node):
        self.visit(node.value)

    def visit_Pass(self, node):
        return None

    def visit_Break(self, node):
        return None

    def visit_Continue(self, node):
        return None

    def visit_Assert(self, node):
        self.visit(node.test)

    def visit_Constant(self, node):
        if not isinstance(node.value, (str, bytes, int, float, bool, type(None))):
            raise _Reject("不允许的常量类型")
        return None

    def visit_Name(self, node):
        name = node.id
        if name.startswith("_"):
            raise _Reject("不允许下划线/双下划线名称：%s" % name)
        if isinstance(node.ctx, ast.Store):
            self.scopes[-1].add(name)
            self.callables.discard(name)
            self.sqlite_conns.discard(name)
            self.sqlite_cursors.discard(name)
            return None
        if isinstance(node.ctx, ast.Load):
            if name in self.module_aliases or name in self.callables:
                return None
            if any(name in scope for scope in self.scopes):
                return None
            raise _Reject("不允许的名称：%s" % name)
        raise _Reject("不允许的名称上下文")

    def visit_Attribute(self, node):
        if not isinstance(node.ctx, ast.Load):
            raise _Reject("不允许属性写入/删除")
        attr = node.attr
        if attr.startswith("_"):
            raise _Reject("不允许下划线属性：%s" % attr)
        self.visit(node.value)
        if isinstance(node.value, ast.Name) and node.value.id in self.module_aliases:
            mod = self.module_aliases[node.value.id]
            if attr not in RO_MODULE_ATTRS.get(mod, set()):
                raise _Reject("模块 %s 不允许属性：%s" % (mod, attr))
            return None
        if (isinstance(node.value, ast.Attribute)
                and isinstance(node.value.value, ast.Name)
                and node.value.value.id in self.module_aliases):
            mod = self.module_aliases[node.value.value.id]
            allowed = RO_DOTTED_ATTRS.get((mod, node.value.attr), set())
            if attr not in allowed:
                raise _Reject("模块 %s.%s 不允许属性：%s" % (mod, node.value.attr, attr))
            return None
        if self._sqlite_kind(node.value) and attr in (
                "description", "rowcount", "execute", "cursor",
                "fetchone", "fetchmany", "fetchall", "close"):
            return None
        if attr not in RO_SAFE_ATTRS:
            raise _Reject("不允许属性：%s" % attr)
        return None

    def visit_Subscript(self, node):
        self.visit(node.value)
        self.visit(node.slice)
        return None

    def visit_Slice(self, node):
        for part in (node.lower, node.upper, node.step):
            if part is not None:
                self.visit(part)

    def visit_Tuple(self, node):
        for elt in node.elts:
            self.visit(elt)

    visit_List = visit_Tuple
    visit_Set = visit_Tuple

    def visit_Dict(self, node):
        for k in node.keys:
            if k is not None:
                self.visit(k)
        for v in node.values:
            self.visit(v)

    def visit_BinOp(self, node):
        self.visit(node.left)
        self.visit(node.right)

    def visit_UnaryOp(self, node):
        self.visit(node.operand)

    def visit_BoolOp(self, node):
        for v in node.values:
            self.visit(v)

    def visit_Compare(self, node):
        self.visit(node.left)
        for c in node.comparators:
            self.visit(c)

    def visit_IfExp(self, node):
        self.visit(node.test)
        self.visit(node.body)
        self.visit(node.orelse)

    def visit_JoinedStr(self, node):
        for v in node.values:
            self.visit(v)

    def visit_FormattedValue(self, node):
        self.visit(node.value)

    def visit_keyword(self, node):
        if node.arg is None:
            raise _Reject("不允许 **kwargs")
        self.visit(node.value)

    def visit_Call(self, node):
        func = node.func
        if isinstance(func, ast.Name):
            name = func.id
            fm = self.from_modules.get(name)
            if fm:
                mod, attr = fm
                if mod == "subprocess" and not _subprocess_call_ok(node, attr):
                    raise _Reject("subprocess 仅允许只读 argv 的 run/check_output")
                if mod == "sqlite3" and (attr != "connect" or not _sqlite_connect_ok(node)):
                    raise _Reject("sqlite3 仅允许 file: URI mode=ro + uri=True 的 connect")
                self.visit(func)
            else:
                if name not in self.callables:
                    raise _Reject("不允许的调用：%s" % name)
                if name == "open":
                    if len(node.args) > 1 and not _mode_is_readonly(node.args[1]):
                        raise _Reject("open 仅允许只读模式")
                    for kw in node.keywords:
                        if kw.arg == "mode" and not _mode_is_readonly(kw.value):
                            raise _Reject("open 仅允许只读模式")
                self.visit(func)
        elif isinstance(func, ast.Attribute):
            mod = self.module_aliases.get(func.value.id) \
                if isinstance(func.value, ast.Name) else None
            if mod == "subprocess" and not _subprocess_call_ok(node, func.attr):
                raise _Reject("subprocess 仅允许只读 argv 的 run/check_output")
            if mod == "sqlite3" and (func.attr != "connect" or not _sqlite_connect_ok(node)):
                raise _Reject("sqlite3 仅允许 file: URI mode=ro + uri=True 的 connect")
            kind = self._sqlite_kind(func.value) if mod is None else None
            if kind:
                attr = func.attr
                if attr == "execute":
                    if not node.args or not isinstance(node.args[0], ast.Constant) \
                            or not isinstance(node.args[0].value, str):
                        raise _Reject("sqlite execute 仅允许字面量只读 SQL")
                    sql_text = node.args[0].value
                    max_sql = C.limit("sql_max")
                    if len(sql_text.strip()) > max_sql:
                        raise _Reject("SQL 超长（实际 %d 字符，上限 %d 字符）"
                                      % (len(sql_text.strip()), max_sql))
                    if not _sql_readonly(sql_text):
                        raise _Reject("sqlite execute 仅允许字面量只读 SQL")
                    if len(node.args) > 2 or (len(node.args) == 2
                                              and not _literal_params(node.args[1])):
                        raise _Reject("sqlite execute 参数必须为字面量")
                    if node.keywords:
                        raise _Reject("sqlite execute 不接受关键字参数")
                elif attr in ("fetchall", "fetchone", "close", "cursor"):
                    if node.args or node.keywords:
                        raise _Reject("sqlite %s 不接受参数" % attr)
                elif attr == "fetchmany":
                    if len(node.args) > 1 or node.keywords or (node.args and not (
                            isinstance(node.args[0], ast.Constant)
                            and isinstance(node.args[0].value, int))):
                        raise _Reject("sqlite fetchmany 仅允许整数字面量")
                else:
                    raise _Reject("sqlite 只读连接不允许方法：%s" % attr)
            self.visit(func)
        else:
            raise _Reject("不允许的调用形式")
        for arg in node.args:
            if isinstance(arg, ast.Starred):
                raise _Reject("不允许 *args")
            self.visit(arg)
        for kw in node.keywords:
            self.visit(kw)
        return None

    def visit_Import(self, node):
        for alias in node.names:
            root = alias.name.split(".")[0]
            if root not in RO_MODULE_ATTRS or alias.name != root:
                raise _Reject("不允许的模块：%s" % alias.name)
            bound = alias.asname or root
            self.module_aliases[bound] = root
            self.scopes[-1].add(bound)

    def visit_ImportFrom(self, node):
        if node.level or node.module not in RO_MODULE_ATTRS:
            raise _Reject("不允许的模块导入：%s" % node.module)
        allowed = RO_MODULE_ATTRS[node.module]
        for alias in node.names:
            if alias.name == "*" or alias.name not in allowed:
                raise _Reject("不允许导入：%s.%s" % (node.module, alias.name))
            bound = alias.asname or alias.name
            self.scopes[-1].add(bound)
            self.callables.add(bound)
            self.from_modules[bound] = (node.module, alias.name)

    def _bind_target(self, target):
        if isinstance(target, ast.Name):
            self.visit(target)
            return
        if isinstance(target, (ast.Tuple, ast.List)):
            for elt in target.elts:
                self._bind_target(elt)
            return
        if isinstance(target, ast.Subscript):
            self.visit(target)
            return
        raise _Reject("不允许的赋值目标")

    def visit_Assign(self, node):
        self.visit(node.value)
        kind = self._sqlite_kind(node.value)
        for target in node.targets:
            self._bind_target(target)
            if isinstance(target, ast.Name):
                if kind == "conn":
                    self.sqlite_conns.add(target.id)
                elif kind == "cursor":
                    self.sqlite_cursors.add(target.id)

    def visit_AugAssign(self, node):
        self.visit(node.value)
        self._bind_target(node.target)

    def visit_For(self, node):
        self.visit(node.iter)
        self.scopes.append(set())
        self._bind_target(node.target)
        for stmt in node.body:
            self.visit(stmt)
        self.scopes.pop()
        for stmt in node.orelse:
            self.visit(stmt)

    def visit_While(self, node):
        self.visit(node.test)
        self.scopes.append(set())
        for stmt in node.body:
            self.visit(stmt)
        self.scopes.pop()
        for stmt in node.orelse:
            self.visit(stmt)

    def visit_If(self, node):
        self.visit(node.test)
        self.scopes.append(set())
        for stmt in node.body:
            self.visit(stmt)
        self.scopes.pop()
        self.scopes.append(set())
        for stmt in node.orelse:
            self.visit(stmt)
        self.scopes.pop()

    def visit_With(self, node):
        for item in node.items:
            self.visit(item.context_expr)
            kind = self._sqlite_kind(item.context_expr)
            if item.optional_vars is not None:
                self._bind_target(item.optional_vars)
                if isinstance(item.optional_vars, ast.Name):
                    if kind == "conn":
                        self.sqlite_conns.add(item.optional_vars.id)
                    elif kind == "cursor":
                        self.sqlite_cursors.add(item.optional_vars.id)
        for stmt in node.body:
            self.visit(stmt)

    def _comp(self, node, parts):
        self.scopes.append(set())
        for gen in node.generators:
            self.visit(gen.iter)
            self._bind_target(gen.target)
            for cond in gen.ifs:
                self.visit(cond)
        for part in parts:
            self.visit(part)
        self.scopes.pop()

    def visit_ListComp(self, node):
        self._comp(node, [node.elt])

    visit_SetComp = visit_ListComp
    visit_GeneratorExp = visit_ListComp

    def visit_DictComp(self, node):
        self._comp(node, [node.key, node.value])


def readonly_expr(code: str) -> bool:
    """`python -c` 只读表达式白名单：严格 AST 判定，异常/超长/未知节点一律 False。"""
    text = str(code or "")
    if not text.strip() or len(text) > C.limit("max_code"):
        return False
    try:
        tree = ast.parse(text, mode="exec")
        _ReadOnlyVisitor().visit(tree)
        return True
    except (_Reject, SyntaxError, ValueError, RecursionError):
        return False


# ---------------------------------------------------------------- 写目标提取

RO_CALLS = {
    "print", "len", "sorted", "list", "dict", "set", "tuple", "range",
    "enumerate", "zip", "map", "filter", "any", "all", "sum", "min", "max",
    "int", "float", "str", "bool", "round", "abs", "isinstance", "chr", "ord",
    "repr", "format", "reversed", "slice", "iter", "next", "bytes", "bytearray",
}
RO_METHODS = {
    "get", "keys", "values", "items", "copy", "count", "index", "append",
    "extend", "insert", "pop", "sort", "reverse", "update", "setdefault",
    "add", "discard", "union", "intersection", "difference", "split", "rsplit",
    "splitlines", "strip", "lstrip", "rstrip", "lower", "upper", "title",
    "capitalize", "startswith", "endswith", "find", "rfind", "replace",
    "isdigit", "isalpha", "isalnum", "isspace", "join", "format", "encode",
    "decode", "zfill", "ljust", "rjust", "center", "read_text", "read_bytes",
    "exists", "is_file", "is_dir", "is_absolute", "is_relative_to", "glob",
    "rglob", "iterdir", "resolve", "absolute", "expanduser", "joinpath",
    "with_name", "with_suffix", "as_posix", "as_uri", "stat", "lstat",
    "group", "groups", "groupdict", "span", "start", "end", "read", "readline",
    "readlines", "seek", "tell", "isoformat", "strftime", "timestamp",
    "weekday", "fromisoformat", "now", "today", "get", "load", "loads", "dumps",
}
PATH_CTORS = {("pathlib", "Path"), ("pathlib", "PurePath"),
              ("pathlib", "PurePosixPath"), ("pathlib", "PureWindowsPath")}
DATA_METHODS = {
    "read_text", "read_bytes", "read", "readline", "readlines", "decode", "encode",
    "strip", "lstrip", "rstrip", "replace", "split", "rsplit", "splitlines",
    "join", "lower", "upper", "format", "dumps", "loads", "get", "keys", "values",
    "items", "as_posix", "as_uri", "name", "stem", "suffix",
}
WRITE_METHODS = {
    "write_text", "write_bytes", "touch", "mkdir", "unlink", "rmdir",
    "rename", "replace", "chmod", "symlink_to", "hardlink_to", "link_to",
}
FILE_WRITE_METHODS = {"write", "writelines", "truncate"}
OS_WRITE_FUNCS = {
    "remove", "unlink", "rmdir", "removedirs", "rename", "renames", "replace",
    "mkdir", "makedirs", "chmod", "chown", "truncate", "symlink", "link",
}
OS_EXEC_FUNCS = {
    "system", "popen", "fork", "execv", "execve", "execvp", "execvpe",
    "execl", "execle", "execlp", "execlpe", "spawnl", "spawnle", "spawnv",
    "spawnve", "spawnvp", "spawnvpe",
}
SHUTIL_DEST_FUNCS = {"copy", "copy2", "copyfile", "copytree"}
SHUTIL_BOTH_FUNCS = {"move", "rmtree"}


def _norm(p: str) -> str:
    return str(p or "").replace("\\", "/")


def _join(*parts) -> str:
    items = [_norm(p) for p in parts if str(p or "")]
    if not items:
        return ""
    out = items[0]
    for item in items[1:]:
        out = out.rstrip("/") + "/" + item.lstrip("/")
    return os.path.normpath(out).replace("\\", "/")


class _Analyzer:
    def __init__(self, cwd=None):
        self.module_aliases = {}
        self.from_imports = {}
        self.env = {}
        self.targets = []
        self.sink_nodes = []
        self.assign_nodes = {}
        self.cwd = cwd or os.getcwd()
        self.unresolved = False
        self.reasons = []

    def _is_path_class(self, node):
        if isinstance(node, ast.Name):
            return self.from_imports.get(node.id) in PATH_CTORS
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
            mod = self.module_aliases.get(node.value.id)
            return (mod, node.attr) in PATH_CTORS
        return False

    # ---- 环境值：("str", s) / ("path", s) / ("derived", root) / ("file",) / ("unknown",)
    def _env_get(self, name):
        vals = self.env.get(name)
        if not vals or len(vals) != 1:
            return ("unknown",)
        return next(iter(vals))

    def _env_set(self, name, val):
        if val[0] == "unknown":
            self.env[name] = set()
            return
        self.env.setdefault(name, set()).add(val)

    def _resolve_name(self, node):
        if isinstance(node, ast.Name):
            return self._env_get(node.id)
        return ("unknown",)

    def _resolve_expr(self, node):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return ("str", node.value)
        if isinstance(node, ast.Name):
            return self._env_get(node.id)
        if isinstance(node, ast.Attribute):
            base = self._resolve_expr(node.value)
            if base[0] == "path" and node.attr in ("parent",):
                return ("path", _join(base[1], ".."))
            return ("unknown",)
        if isinstance(node, ast.BinOp):
            left, right = self._resolve_expr(node.left), self._resolve_expr(node.right)
            if isinstance(node.op, ast.Div) and left[0] in ("path", "str") and right[0] in ("path", "str"):
                return ("path", _join(left[1], right[1]))
            if isinstance(node.op, ast.Add) and left[0] == "str" and right[0] == "str":
                return ("str", left[1] + right[1])
            return ("unknown",)
        if isinstance(node, ast.Call):
            q = self._qualname(node.func)
            if q in ((None, "open"), ("io", "open")):
                return ("file",)
            if (isinstance(node.func, ast.Attribute) and node.func.attr in ("cwd", "home")
                    and not node.args and self._is_path_class(node.func.value)):
                return ("path", self.cwd if node.func.attr == "cwd" else os.path.expanduser("~"))
            if q == ("os", "getcwd") and not node.args:
                return ("path", self.cwd)
            if q in (("os", "path.abspath"), ("os", "path.realpath")) and node.args:
                v = self._resolve_expr(node.args[0])
                if v[0] in ("str", "path"):
                    return ("path", v[1])
            if q in PATH_CTORS or q in (("os", "path.join"), ("pathlib", "Path")):
                if not node.args:
                    return ("path", ".")
                vals = [self._resolve_expr(a) for a in node.args]
                if all(v[0] in ("str", "path") for v in vals):
                    return ("path", _join(*[v[1] for v in vals]))
                return ("unknown",)
            if isinstance(node.func, ast.Attribute) and node.func.attr == "joinpath":
                base = self._resolve_expr(node.func.value)
                vals = [self._resolve_expr(a) for a in node.args]
                if base[0] in ("path", "str") and all(v[0] in ("str", "path") for v in vals):
                    return ("path", _join(base[1], *[v[1] for v in vals]))
                return ("unknown",)
            if isinstance(node.func, ast.Attribute) and node.func.attr in (
                    "resolve", "absolute", "expanduser") and not node.args:
                base = self._resolve_expr(node.func.value)
                return base if base[0] == "path" else ("unknown",)
            if isinstance(node.func, ast.Attribute) and node.func.attr in DATA_METHODS:
                return ("data",)
            if isinstance(node.func, ast.Name) and node.func.id == "str" and len(node.args) == 1:
                v = self._resolve_expr(node.args[0])
                if v[0] in ("str", "path"):
                    return ("str", v[1])
            return ("unknown",)
        return ("unknown",)

    def _qualname(self, func):
        if isinstance(func, ast.Name):
            if func.id in self.from_imports:
                return self.from_imports[func.id]
            return (None, func.id)
        if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name):
            mod = self.module_aliases.get(func.value.id)
            if mod:
                return (mod, func.attr)
        if (isinstance(func, ast.Attribute)
                and isinstance(func.value, ast.Attribute)
                and isinstance(func.value.value, ast.Name)):
            mod = self.module_aliases.get(func.value.value.id)
            if mod and func.value.attr == "path":
                return (mod, "path." + func.attr)
        return (None, None)

    def _collect_imports(self, tree):
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    bound = alias.asname or alias.name.split(".")[0]
                    self.module_aliases[bound] = alias.name
            elif isinstance(node, ast.ImportFrom) and not node.level and node.module:
                for alias in node.names:
                    if alias.name != "*":
                        self.from_imports[alias.asname or alias.name] = (node.module, alias.name)

    def _iter_root(self, node):
        """若 iterable 是 root.rglob/glob/iterdir 或其 sorted/list 包装，返回 root 值。"""
        if isinstance(node, ast.Call):
            fn = node.func
            if isinstance(fn, ast.Name) and fn.id in ("sorted", "list", "tuple", "set", "reversed"):
                if node.args:
                    return self._iter_root(node.args[0])
            if isinstance(fn, ast.Attribute) and fn.attr in ("rglob", "glob", "iterdir"):
                base = self._resolve_expr(fn.value)
                if base[0] == "path":
                    return ("derived", base[1])
        return ("unknown",)

    def _collect_assignments(self, tree):
        """记录变量赋值/循环来源，供 unknown 回退时做 sink 级传递分析。"""
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign):
                for tgt in node.targets:
                    for name in self._target_names(tgt):
                        self.assign_nodes.setdefault(name, []).append(node.value)
            elif isinstance(node, ast.AnnAssign) and node.value is not None:
                for name in self._target_names(node.target):
                    self.assign_nodes.setdefault(name, []).append(node.value)
            elif isinstance(node, ast.AugAssign):
                for name in self._target_names(node.target):
                    self.assign_nodes.setdefault(name, []).append(node)
            elif isinstance(node, ast.For):
                for name in self._target_names(node.target):
                    self.assign_nodes.setdefault(name, []).append(node.iter)
            elif isinstance(node, ast.With):
                for item in node.items:
                    for name in self._target_names(item.optional_vars):
                        self.assign_nodes.setdefault(name, []).append(item.context_expr)

    def _target_names(self, target):
        if target is None:
            return []
        if isinstance(target, ast.Name):
            return [target.id]
        if isinstance(target, (ast.Tuple, ast.List)):
            out = []
            for elt in target.elts:
                out.extend(self._target_names(elt))
            return out
        return []

    def _learn(self, tree):
        """多轮传播赋值与循环变量（简单数据流，最多 4 轮至稳定）。"""
        self._collect_assignments(tree)
        nodes = list(ast.walk(tree))
        for _ in range(4):
            before = {k: set(v) for k, v in self.env.items()}
            for node in nodes:
                if isinstance(node, ast.Assign):
                    val = self._resolve_expr(node.value)
                    for tgt in node.targets:
                        if isinstance(tgt, ast.Name):
                            self._env_set(tgt.id, val)
                elif isinstance(node, ast.AnnAssign) and node.value is not None:
                    if isinstance(node.target, ast.Name):
                        self._env_set(node.target.id, self._resolve_expr(node.value))
                elif isinstance(node, ast.AugAssign):
                    if isinstance(node.target, ast.Name):
                        self._env_set(node.target.id, ("unknown",))
                elif isinstance(node, ast.For):
                    root = self._iter_root(node.iter)
                    if isinstance(node.target, ast.Name):
                        self._env_set(node.target.id, root)
                    else:
                        for tgt in ast.walk(node.target):
                            if isinstance(tgt, ast.Name):
                                self._env_set(tgt.id, ("unknown",))
                elif isinstance(node, ast.With):
                    for item in node.items:
                        if (isinstance(item.optional_vars, ast.Name)
                                and isinstance(item.context_expr, ast.Call)
                                and self._qualname(item.context_expr.func) in ((None, "open"), ("io", "open"))):
                            self._env_set(item.optional_vars.id, ("file",))
            if before == self.env:
                break

    def _target_of(self, node):
        val = self._resolve_expr(node)
        if val[0] in ("str", "path"):
            return ("path", val[1], False)
        if val[0] == "derived":
            return ("wild", val[1], True)
        return None

    def _record_sink(self, *nodes):
        for node in nodes:
            if node is not None:
                self.sink_nodes.append(node)

    def _add_target(self, node):
        self._record_sink(node)
        tgt = self._target_of(node)
        if tgt is None:
            self.unresolved = True
            self.reasons.append("写目标无法静态解析")
            return
        self.targets.append(tgt)

    def _add_unresolved(self, reason, *nodes):
        self._record_sink(*nodes)
        self.unresolved = True
        self.reasons.append(reason)

    def _mode_write(self, call):
        mode = None
        if len(call.args) > 1:
            mode = call.args[1]
        for kw in call.keywords:
            if kw.arg == "mode":
                mode = kw.value
        if mode is None:
            return False
        if isinstance(mode, ast.Constant) and isinstance(mode.value, str):
            m = mode.value.lower()
            return any(ch in m for ch in "wax+")
        return True                      # 模式未知：按潜在写处理

    def _visit_calls(self, tree):
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            self._check_call(node)

    def _check_call(self, call):
        q = self._qualname(call.func)
        mod, name = q
        if mod in ("os",):
            if name in OS_EXEC_FUNCS:
                self._add_unresolved("os.%s 执行外部命令" % name, call)
                return
            if name in OS_WRITE_FUNCS:
                if name in ("rename", "renames", "replace", "symlink", "link"):
                    for arg in call.args[:2]:
                        self._add_target(arg)
                else:
                    for arg in call.args[:1]:
                        self._add_target(arg)
                return
            if name.startswith("path.") or name in ("path", "getcwd", "listdir", "walk",
                                                    "stat", "exists", "isfile", "isdir"):
                return
            self._add_unresolved("os.%s 未识别" % name, call)
            return
        if mod == "subprocess":
            self._add_unresolved("subprocess 执行外部命令", call)
            return
        if mod == "shutil":
            if name in SHUTIL_DEST_FUNCS:
                if len(call.args) > 1:
                    self._add_target(call.args[1])
                else:
                    self._add_unresolved("shutil.%s 目标缺失" % name, call)
                return
            if name in SHUTIL_BOTH_FUNCS:
                for arg in call.args[:2]:
                    self._add_target(arg)
                return
            self._add_unresolved("shutil.%s 未识别" % name, call)
            return
        if mod == "sqlite3":
            if name == "connect" and call.args:
                val = self._resolve_expr(call.args[0])
                if val[0] in ("str", "path"):
                    if val[1] != ":memory:":
                        self.targets.append(("path", val[1], False))
                else:
                    self._add_unresolved("sqlite3.connect 目标无法解析", call.args[0])
                return
            self._add_unresolved("sqlite3.%s 未识别" % name, call)
            return
        if mod == "json":
            if name == "dump":
                if len(call.args) > 1:
                    recv = self._resolve_expr(call.args[1])
                    if recv[0] != "file":
                        self._add_unresolved("json.dump 目标未知", call.args[1])
                return
            if name in ("load", "loads", "dumps"):
                return
            self._add_unresolved("json.%s 未识别" % name, call)
            return
        if mod == "io":
            if name == "open":
                if self._mode_write(call) and call.args:
                    self._add_target(call.args[0])
                return
            self._add_unresolved("io.%s 未识别" % name, call)
            return
        if mod in ("pathlib",) and name in ("Path", "PurePath", "PurePosixPath", "PureWindowsPath"):
            return
        if mod == "builtins" or (mod is None and name in ("open", "eval", "exec", "__import__")):
            if name == "open":
                if self._mode_write(call) and call.args:
                    self._add_target(call.args[0])
                return
            if name in ("eval", "exec", "__import__", "compile"):
                self._add_unresolved("动态执行 %s" % name, call)
                return
        if isinstance(call.func, ast.Attribute):
            attr = call.func.attr
            recv = self._resolve_expr(call.func.value)
            if attr in WRITE_METHODS:
                if attr == "replace":
                    if recv[0] in ("data", "str"):
                        return
                    if recv[0] not in ("path", "derived"):
                        self._add_unresolved("replace 目标来源未知", call.func.value, *call.args)
                        return
                self._add_target_from_val(recv, call.func.value)
                if attr in ("rename", "replace", "symlink_to", "hardlink_to", "link_to") and call.args:
                    self._add_target(call.args[0])
                return
            if attr in FILE_WRITE_METHODS:
                if recv[0] == "file":
                    return
                self._add_unresolved("文件写方法 %s 来源未知" % attr, call.func.value, *call.args)
                return
            if attr == "open":
                if self._mode_write(call):
                    self._add_target_from_val(recv, call.func.value)
                return
            if attr in RO_METHODS or attr in ("get", "items", "values", "keys"):
                return
            self._add_unresolved("未知方法调用：.%s" % attr, call)
            return
        if isinstance(call.func, ast.Name):
            fname = call.func.id
            if fname in RO_CALLS:
                return
            if fname in self.from_imports:
                fmod, fattr = self.from_imports[fname]
                if (fmod, fattr) in PATH_CTORS:
                    return
                if fmod == "os" and fattr in OS_WRITE_FUNCS:
                    for arg in call.args[:1]:
                        self._add_target(arg)
                    return
                if fmod == "os" and fattr in OS_EXEC_FUNCS:
                    self._add_unresolved("os.%s 执行外部命令" % fattr, call)
                    return
                if fmod in ("json", "re", "math", "datetime", "collections", "itertools", "string"):
                    return
                self._add_unresolved("未知导入调用：%s" % fname, call)
                return
            self._add_unresolved("未知函数调用：%s" % fname, call)
            return
        self._add_unresolved("未知调用形式", call)

    def _add_target_from_val(self, val, node=None):
        if node is not None:
            self._record_sink(node)
        if val[0] in ("path", "str"):
            self.targets.append(("path", val[1], False))
        elif val[0] == "derived":
            self.targets.append(("wild", val[1], True))
        else:
            self.unresolved = True
            self.reasons.append("写目标无法静态解析")

    def risk_literals(self) -> list:
        """unknown 回退：只收集写/执行 sink 表达式及其传递赋值里的字符串字面量。"""
        out = []
        seen_names = set()

        def collect(node):
            if node is None:
                return
            val = self._resolve_expr(node)
            if val[0] in ("str", "path"):
                out.append(val[1])
            for sub in ast.walk(node):
                if isinstance(sub, ast.Name) and isinstance(sub.ctx, ast.Load):
                    if sub.id in seen_names:
                        continue
                    seen_names.add(sub.id)
                    for expr in self.assign_nodes.get(sub.id, []):
                        collect(expr)
                elif isinstance(sub, ast.Constant) and isinstance(sub.value, (str, bytes)):
                    text = sub.value.decode("utf-8", "ignore") if isinstance(sub.value, bytes) else sub.value
                    out.append(text)
                elif isinstance(sub, (ast.BinOp, ast.JoinedStr, ast.Call)):
                    val2 = self._resolve_expr(sub)
                    if val2[0] in ("str", "path"):
                        out.append(val2[1])

        for node in self.sink_nodes:
            collect(node)
        return list(dict.fromkeys(x for x in out if x))


def analyze_script(code: str, cwd: str = None) -> dict:
    """分析内联 Python 脚本的写目标；返回 status/targets/unresolved/reason。

    parsed=True 的 unknown 附带 risk_literals（仅来自写/执行 sink 及其传递赋值），
    调用方据此按实际写目标判定，不再扫描无关注释/替换数据里的受保护字样。
    """
    text = str(code or "")
    max_code = C.limit("max_code")
    if not text.strip():
        return {"status": "unknown", "targets": [], "unresolved": True,
                "reason": "脚本为空", "parsed": False, "risk_literals": []}
    if len(text) > max_code:
        return {"status": "unknown", "targets": [], "unresolved": True,
                "reason": "脚本超长（实际 %d 字符，上限 %d 字符）" % (len(text), max_code),
                "parsed": False, "risk_literals": []}
    try:
        tree = ast.parse(text, mode="exec")
    except (SyntaxError, ValueError, RecursionError) as exc:
        return {"status": "unknown", "targets": [], "unresolved": True,
                "reason": "无法解析：%s" % exc, "parsed": False, "risk_literals": []}
    an = _Analyzer(cwd=cwd)
    an._collect_imports(tree)
    an._learn(tree)
    an._visit_calls(tree)
    if an.unresolved:
        return {"status": "unknown", "targets": [], "unresolved": True,
                "reason": "；".join(dict.fromkeys(an.reasons))[:C.limit("error_detail_max")],
                "parsed": True, "risk_literals": an.risk_literals()}
    if not an.targets:
        return {"status": "safe", "targets": [], "unresolved": False,
                "reason": "", "parsed": True, "risk_literals": []}
    uniq = []
    seen = set()
    for kind, path, wildcard in an.targets:
        key = (kind, _norm(path))
        if key in seen:
            continue
        seen.add(key)
        uniq.append({"kind": kind, "path": _norm(path), "wildcard": wildcard})
    return {"status": "writes", "targets": uniq, "unresolved": False,
            "reason": "", "parsed": True, "risk_literals": []}
