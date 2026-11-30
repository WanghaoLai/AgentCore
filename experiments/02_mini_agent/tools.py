"""工具注册、参数校验与三个内置工具（不提供 Shell）。"""

from __future__ import annotations

import ast
import json
import operator
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from config import BASE_DIR

_TYPES = {
    "string": str,
    "integer": int,
    "number": (int, float),
    "boolean": bool,
    "array": list,
    "object": dict,
}


@dataclass
class Tool:
    name: str
    description: str
    parameters: dict[str, dict]
    handler: Callable[..., Any]


class ToolRegistry:
    """注册工具、生成 OpenAI function schema、校验参数并执行。"""

    def __init__(self) -> None:
        self._tools: dict[str, Tool] = {}

    def tool(
        self,
        name: str,
        description: str,
        parameters: dict[str, dict] | None = None,
    ) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
        def register(handler: Callable[..., Any]) -> Callable[..., Any]:
            self._tools[name] = Tool(name, description, parameters or {}, handler)
            return handler

        return register

    def schemas(self) -> list[dict[str, Any]]:
        return [
            {
                "type": "function",
                "function": {
                    "name": tool.name,
                    "description": tool.description,
                    "parameters": {
                        "type": "object",
                        "properties": {
                            name: {
                                key: rule[key]
                                for key in ("type", "description", "enum", "minimum", "maximum")
                                if key in rule
                            }
                            for name, rule in tool.parameters.items()
                        },
                        "required": [
                            name
                            for name, rule in tool.parameters.items()
                            if rule.get("required", True)
                        ],
                    },
                },
            }
            for tool in self._tools.values()
        ]

    def execute(self, name: str, arguments: str) -> dict[str, Any]:
        tool = self._tools.get(name)
        if tool is None:
            return {"ok": False, "content": f"未知工具：{name}"}
        try:
            parsed = json.loads(arguments) if isinstance(arguments, str) else arguments
            args = _validate(tool.parameters, parsed or {})
            content = tool.handler(**args)
        except (ValueError, TypeError, json.JSONDecodeError) as exc:
            return {"ok": False, "content": f"调用失败：{exc}"}
        except Exception as exc:  # noqa: BLE001 - 将自定义工具异常转为工具结果
            return {"ok": False, "content": f"工具异常：{type(exc).__name__}: {exc}"}
        return {"ok": True, "content": "（无输出）" if content is None else str(content)}


def _validate(parameters: dict[str, dict], args: Any) -> dict[str, Any]:
    if not isinstance(args, dict):
        raise TypeError("参数必须是 JSON 对象")
    unknown = set(args) - set(parameters)
    if unknown:
        raise ValueError(f"未知参数：{', '.join(sorted(unknown))}")

    cleaned: dict[str, Any] = {}
    for name, rule in parameters.items():
        if name not in args:
            if rule.get("required", True):
                raise ValueError(f"缺少参数：{name}")
            cleaned[name] = rule.get("default")
            continue

        value = args[name]
        expected = rule.get("type", "string")
        if expected in {"integer", "number"} and isinstance(value, bool):
            raise TypeError(f"参数 {name} 应为 {expected}")
        if not isinstance(value, _TYPES[expected]):
            raise TypeError(f"参数 {name} 应为 {expected}")
        if "enum" in rule and value not in rule["enum"]:
            raise ValueError(f"参数 {name} 只能是 {rule['enum']}")
        if "minimum" in rule and value < rule["minimum"]:
            raise ValueError(f"参数 {name} 不能小于 {rule['minimum']}")
        if "maximum" in rule and value > rule["maximum"]:
            raise ValueError(f"参数 {name} 不能大于 {rule['maximum']}")
        cleaned[name] = value
    return cleaned


# ---------------------------------------------------------------------------
# 内置工具
# ---------------------------------------------------------------------------

_OPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}
_UNARY_OPS = {ast.UAdd: operator.pos, ast.USub: operator.neg}


def _eval(node: ast.AST) -> Any:
    if isinstance(node, ast.Constant):
        if isinstance(node.value, bool) or not isinstance(node.value, (int, float)):
            raise ValueError("只支持数字")  # noqa: TRY004 - 保留计算器的表达式错误契约
        return node.value
    if isinstance(node, ast.BinOp) and type(node.op) in _OPS:
        left, right = _eval(node.left), _eval(node.right)
        if isinstance(node.op, ast.Pow) and abs(right) > 128:
            raise ValueError("指数过大")
        return _OPS[type(node.op)](left, right)
    if isinstance(node, ast.UnaryOp) and type(node.op) in _UNARY_OPS:
        return _UNARY_OPS[type(node.op)](_eval(node.operand))
    raise ValueError("仅支持数字、括号和 + - * / // % **")


def calculator(expression: str) -> str:
    if len(expression) > 200:
        raise ValueError("表达式过长")
    try:
        value = _eval(ast.parse(expression, mode="eval").body)
    except SyntaxError as exc:
        raise ValueError(f"表达式语法错误：{exc.msg}") from exc
    except (ZeroDivisionError, OverflowError):
        raise ValueError("计算失败（除零或溢出）") from None
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return str(value)


def current_time(
    timezone: str = "local",
    time_format: str = "%Y-%m-%d %H:%M:%S %Z",
) -> str:
    if timezone.lower() in {"", "local"}:
        now = datetime.now().astimezone()
    else:
        try:
            now = datetime.now(ZoneInfo(timezone))
        except (ValueError, ZoneInfoNotFoundError):
            raise ValueError(f"未知时区：{timezone}") from None
    try:
        return now.strftime(time_format)
    except ValueError as exc:
        raise ValueError(f"时间格式无效：{exc}") from exc


def read_test_file(root: Path, path: str, max_bytes: int = 4096) -> str:
    target = (root / path).resolve()
    if target != root and root not in target.parents:
        raise ValueError("不能访问测试目录之外的文件")
    if not target.is_file():
        raise ValueError(f"文件不存在：{path}")
    if any(part.startswith(".") for part in target.relative_to(root).parts):
        raise ValueError("不能读取隐藏文件")

    with target.open("rb") as handle:
        data = handle.read(max_bytes + 1)
    truncated = len(data) > max_bytes
    data = data[:max_bytes]
    if b"\x00" in data[:1024]:
        raise ValueError("检测到二进制内容")
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise ValueError("文件不是 UTF-8 文本") from None
    if truncated:
        text += f"\n...（已截断，仅显示前 {max_bytes} 字节）"
    return text or "（文件为空）"


def build_default_registry(file_root: Path | str = BASE_DIR) -> ToolRegistry:
    root = Path(file_root).expanduser().resolve()
    registry = ToolRegistry()

    registry.tool(
        "calculator",
        "计算算术表达式，支持 + - * / // % ** 和括号。",
        {"expression": {"type": "string", "description": "例如 (12+3)*4"}},
    )(calculator)

    registry.tool(
        "get_current_time",
        "获取当前日期时间，可指定 IANA 时区。",
        {
            "timezone": {
                "type": "string",
                "description": "例如 Asia/Shanghai，默认本机时区",
                "required": False,
                "default": "local",
            },
            "time_format": {
                "type": "string",
                "description": "strftime 格式，默认 %Y-%m-%d %H:%M:%S %Z",
                "required": False,
                "default": "%Y-%m-%d %H:%M:%S %Z",
            },
        },
    )(current_time)

    registry.tool(
        "read_test_file",
        f"读取测试目录（{root}）内的 UTF-8 文本文件，只接受相对路径。",
        {
            "path": {"type": "string", "description": "例如 notes.txt"},
            "max_bytes": {
                "type": "integer",
                "description": "最多读取的字节数，默认 4096",
                "required": False,
                "default": 4096,
                "minimum": 1,
                "maximum": 65536,
            },
        },
    )(lambda path, max_bytes=4096: read_test_file(root, path, max_bytes))

    return registry
