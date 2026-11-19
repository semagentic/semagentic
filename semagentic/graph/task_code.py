"""Portable source files and statically declared tools for one agent task."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from keyword import iskeyword
from pathlib import PurePosixPath

from ..runtime.errors import GraphError

CODE_TOOL = "CodeTool"
CODE_TOOL_PREFIX = CODE_TOOL + "__"
MAX_CODE_FILES = 128
MAX_CODE_BYTES = 512 * 1024
_MAX_REGISTRATION_BYTES = 128 * 1024
_TOOL_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_-]{0,47}")
_BAD_PATH_CHAR = re.compile(r'[\x00-\x1f\\/:*?"<>|]')
_INPUT_TYPES = ("string", "integer", "number", "boolean", "array", "object")


def _plain_name(name) -> bool:
    return (
        isinstance(name, str) and 0 < len(name) <= 128 and name == name.strip()
        and not name.startswith(".") and not name.endswith(".") and not _BAD_PATH_CHAR.search(name)
    )


def validate_python(path: str, source: bytes) -> None:
    """Check syntax with this interpreter without executing the source."""
    try:
        compile(source, path, "exec", dont_inherit=True)
    except SyntaxError as error:
        raise GraphError(f"{path}:{error.lineno or 1}:{error.offset or 1}: {error.msg}",
                         code="graph.task_code.python_syntax") from error
    except (ValueError, RecursionError) as error:
        raise GraphError(f"{path}: could not compile Python: {error}",
                         code="graph.task_code.python_compile") from error


@dataclass(frozen=True)
class TaskCode:
    folder: str
    files: dict[str, str]
    entrypoint: str = ""
    description: str = ""
    tools: list[dict] = field(default_factory=list)

    @classmethod
    def from_data(cls, raw, task: str) -> TaskCode | None:
        if raw is None:
            return None
        if not isinstance(raw, dict) or set(raw) - {"folder", "files", "entrypoint", "description", "tools"}:
            raise GraphError(f"task '{task}': code needs a folder and files and can include tool registrations",
                             code="graph.task_code.invalid_bundle")
        folder, files = raw.get("folder"), raw.get("files")
        if not _plain_name(folder) or not isinstance(files, dict) or not 0 < len(files) <= MAX_CODE_FILES:
            raise GraphError(f"task '{task}': code needs a visible folder with 1 to {MAX_CODE_FILES} files",
                             code="graph.task_code.invalid_folder")
        checked = {}
        size = 0
        for path, source in files.items():
            parts = path.split("/") if isinstance(path, str) else []
            if (not parts or len(parts) > 16 or not all(map(_plain_name, parts))
                    or PurePosixPath(path).suffix not in {".py", ".md"} or not isinstance(source, str)):
                raise GraphError(f"task '{task}': {path!r} must be a relative .py or .md file in the code folder",
                                 code="graph.task_code.invalid_file")
            source = source.replace("\r\n", "\n").replace("\r", "\n")
            try:
                size += len(source.encode("utf-8"))
            except UnicodeError as error:
                raise GraphError(f"task '{task}': {path!r} is not UTF-8 text",
                                 code="graph.task_code.invalid_encoding") from error
            checked[path] = source
        for path in checked:
            if any(parent.as_posix() in checked for parent in PurePosixPath(path).parents):
                raise GraphError(f"task '{task}': {path!r} has a file in place of a parent folder",
                                 code="graph.task_code.path_collision")
        if size > MAX_CODE_BYTES:
            raise GraphError(f"task '{task}': the code folder exceeds {MAX_CODE_BYTES // 1024} KiB",
                             code="graph.task_code.bundle_too_large")
        entrypoint, description = raw.get("entrypoint", ""), raw.get("description", "")
        if not isinstance(entrypoint, str) or (entrypoint and (entrypoint not in checked or not entrypoint.endswith(".py"))):
            raise GraphError(f"task '{task}': the code entrypoint must name an uploaded Python file",
                             code="graph.task_code.invalid_entrypoint")
        if not isinstance(description, str) or len(description) > 500:
            raise GraphError(f"task '{task}': the entrypoint description must be at most 500 characters",
                             code="graph.task_code.invalid_description")
        tools = raw.get("tools", [])
        if not isinstance(tools, list) or len(tools) > 32 or bool(tools) != bool(entrypoint):
            raise GraphError(f"task '{task}': choose a Python file and register 1 to 32 tools, or leave the entrypoint blank",
                             code="graph.task_code.invalid_registration")
        return cls(folder, checked, entrypoint, description.strip(), tools)

    def to_dict(self) -> dict:
        return {
            "folder": self.folder, "files": dict(self.files),
            "entrypoint": self.entrypoint, "description": self.description,
            "tools": self.tools,
        }

    def validate(self) -> list[dict]:
        """Check Python syntax and generate the MCP manifest from the registration."""
        for path, source in self.files.items():
            if path.endswith(".py"):
                validate_python(path, source.encode("utf-8"))
        if not self.entrypoint:
            return []
        try:
            tools = [_tool_descriptor(entry) for entry in self.tools]
            if len({tool["name"] for tool in tools}) != len(tools):
                raise ValueError("each registered tool needs a unique name")
            serialized = json.dumps(tools, allow_nan=False)
            if len(serialized) > _MAX_REGISTRATION_BYTES:
                raise ValueError("tool registration exceeds 128 KiB")
        except (ValueError, TypeError, RecursionError) as error:
            raise GraphError(f"{self.entrypoint}: invalid tool registration. {error}",
                             code="graph.task_code.invalid_registration") from error
        return json.loads(serialized)


def _tool_descriptor(value) -> dict:
    if not isinstance(value, dict) or set(value) - {"name", "description", "function", "callStyle", "inputs", "outputSchema"}:
        raise ValueError("each tool needs a registration with a function, description and inputs")
    function = value.get("function")
    if not isinstance(function, str) or not function.isidentifier() or iskeyword(function):
        raise ValueError("enter a Python function name for each registered tool")
    name = value.get("name", "")
    if not isinstance(name, str):
        raise ValueError(f"{function} needs a text tool name")
    name = name.strip() or function
    if not isinstance(name, str) or not _TOOL_NAME.fullmatch(name):
        raise ValueError(f"{function} needs a tool name of up to 48 letters, digits, underscores or hyphens")
    description = value.get("description")
    if not isinstance(description, str) or not description.strip():
        raise ValueError(f"describe what {name} does")
    call_style = value.get("callStyle", "keywords")
    if call_style not in ("keywords", "dictionary"):
        raise ValueError(f"{name} needs a keyword arguments or dictionary call style")
    schema = _input_schema(name, value.get("inputs", []))
    result = {"name": name, "description": description.strip(), "inputSchema": schema,
              "function": function, "callStyle": call_style}
    if "outputSchema" in value:
        output = value["outputSchema"]
        if not isinstance(output, dict) or output.get("type") != "object":
            raise ValueError(f"{name} must declare an object outputSchema")
        result["outputSchema"] = output
    return result


def _input_schema(tool: str, inputs) -> dict:
    if not isinstance(inputs, list):
        raise ValueError(f"{tool} inputs must be a list")
    properties, required = {}, []
    for parameter in inputs:
        if not isinstance(parameter, dict) or set(parameter) - {"name", "type", "description", "required"}:
            raise ValueError(f"{tool} has an invalid input")
        name, kind = parameter.get("name"), parameter.get("type")
        description = parameter.get("description", "")
        mandatory = parameter.get("required", True)
        if not isinstance(name, str) or not name.isidentifier() or iskeyword(name):
            raise ValueError(f"give each input to {tool} a Python parameter name")
        if name in properties:
            raise ValueError(f"{tool} names input {name} twice")
        if kind not in _INPUT_TYPES or not isinstance(description, str) or not isinstance(mandatory, bool):
            raise ValueError(f"{tool} has an invalid configuration for input {name}")
        schema = {"type": kind}
        if kind == "array":
            schema["items"] = {}
        if description.strip():
            schema["description"] = description.strip()
        properties[name] = schema
        if mandatory:
            required.append(name)
    return {"type": "object", "properties": properties, "required": required, "additionalProperties": False}
