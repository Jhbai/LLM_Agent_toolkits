#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
AI Coding Agent  (PyQt5 + OpenAI-compatible API, OpenCode Style)

一個仿照 OpenCode 體感與工作流的 AI Coding Agent 桌面工具：
  * 多對話清單 (持久化於 sessions.json)，支援建立 / 切換 / 搜尋 / 改名 / 刪除
  * Slash 指令: /new, /undo, /redo, /plan, /build, /compact, /clear, /help 與 @file 自動補完
  * 完整串流輸出: LLM 回覆 / 思考 / 工具參數進度 / 指令即時 stdout & stderr / 動態進度指示
  * OpenCode 風格 System Prompt (支援 BUILD/PLAN 模式、Git 資訊、AGENTS.md / CLAUDE.md 自動載入)
  * 檔案 Checkpoint: /undo 會同時回復該輪對話與被修改/建立/刪除的檔案
  * 所有設定集中於同目錄的 config.ini

執行方式:  E:\\dev_space\\dev\\python.exe main.py
"""

# =============================================================================
# 1. Imports & 環境保護
# =============================================================================
import sys
import os
import re
import ast
import json
import html
import uuid
import time
import base64
import shutil
import locale
import fnmatch
import difflib
import platform
import threading
import subprocess
import configparser
import traceback
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set, Tuple


def _setup_qt_environment() -> None:
    """Conda 環境下，若 PyQt5 沒有自帶 Qt plugins，就指向 Library\\plugins，避免找不到 'windows' platform plugin。"""
    if os.name != "nt":
        return
    try:
        import importlib.util
        spec = importlib.util.find_spec("PyQt5")
        own_plugins = None
        if spec and spec.submodule_search_locations:
            own_plugins = Path(list(spec.submodule_search_locations)[0]) / "Qt5" / "plugins" / "platforms"
        has_own = bool(own_plugins and own_plugins.is_dir())
        lib_plat = Path(sys.prefix) / "Library" / "plugins" / "platforms"
        if not has_own and lib_plat.is_dir() and not os.environ.get("QT_QPA_PLATFORM_PLUGIN_PATH"):
            os.environ["QT_QPA_PLATFORM_PLUGIN_PATH"] = str(lib_plat)
        lib_bin = Path(sys.prefix) / "Library" / "bin"
        if lib_bin.is_dir():
            try:
                os.add_dll_directory(str(lib_bin))
            except Exception:
                pass
    except Exception:
        pass


_setup_qt_environment()

try:
    from PyQt5 import QtCore, QtGui, QtWidgets
    from PyQt5.QtCore import Qt, QThread, QTimer, pyqtSignal
    from PyQt5.QtGui import QColor, QFont, QFontMetrics, QTextCursor
    from PyQt5.QtWidgets import (
        QApplication, QCheckBox, QComboBox, QDialog, QDoubleSpinBox, QFileDialog,
        QFormLayout, QFrame, QHBoxLayout, QInputDialog, QLabel, QLineEdit,
        QListWidget, QListWidgetItem, QMainWindow, QMenu, QMessageBox,
        QPlainTextEdit, QPushButton, QScrollArea, QSizePolicy, QSpinBox,
        QTabWidget, QTextBrowser, QVBoxLayout, QWidget,
    )
except ImportError as _e:  # pragma: no cover
    print("找不到 PyQt5，請先安裝:  pip install PyQt5\n", _e)
    raise

try:
    import openai
    from openai import OpenAI
except ImportError as _e:  # pragma: no cover
    print("找不到 openai 套件，請先安裝:  pip install openai\n", _e)
    raise

try:  # 語法高亮 (選用)
    from pygments import highlight as _pyg_highlight
    from pygments.lexers import get_lexer_by_name as _pyg_get_lexer, TextLexer as _PygTextLexer
    from pygments.formatters import HtmlFormatter as _PygHtmlFormatter
    _PYG_FORMATTER = _PygHtmlFormatter(noclasses=True, nowrap=True, style="monokai")
    HAS_PYGMENTS = True
except Exception:  # pragma: no cover
    HAS_PYGMENTS = False

APP_TITLE = "AI Coding Agent"
BASE_DIR = Path(__file__).resolve().parent
DEFAULT_CONFIG_PATH = BASE_DIR / "config.ini"
NOISY_DIRS = {".git", "__pycache__", "node_modules", ".venv", "venv", ".mypy_cache", ".pytest_cache", ".tox"}


# =============================================================================
# 2. 設定管理 (config.ini)
# =============================================================================
DEFAULT_CONFIG_TEXT = """[llm]
# OpenAI Compatible API Base URL (OpenAI / DeepSeek / Ollama / LM Studio / vLLM / OpenRouter ...)
base_url = https://api.openai.com/v1
# API Token / Key (本地模型可填 ollama 或 EMPTY)
api_key = sk-your-api-key-here
# 模型名稱 (建議使用支援 Tool Calling 的模型)
model = gpt-4o
temperature = 0.2
# 0 = 不傳送 max_tokens
max_tokens = 4096
timeout = 120
stream = true

[system]
# windows / linux / auto
os = windows
# auto / powershell / cmd / bash / sh
shell = auto
# . = 程式所在目錄
workspace = .
# 對話清單儲存檔案
sessions_file = sessions.json

[agent]
max_iterations = 25
command_timeout = 60
max_file_read_chars = 30000
max_cmd_output_chars = 15000
require_confirm_command = true
require_confirm_write = false
enable_reflection = true
system_prompt_extra =
# build / plan
default_mode = build
"""

# (section, ini key, AppConfig attribute, type)
CONFIG_FIELDS = [
    ("llm", "base_url", "base_url", str),
    ("llm", "api_key", "api_key", str),
    ("llm", "model", "model", str),
    ("llm", "temperature", "temperature", float),
    ("llm", "max_tokens", "max_tokens", int),
    ("llm", "timeout", "timeout", int),
    ("llm", "stream", "stream", bool),
    ("system", "os", "os_name", str),
    ("system", "shell", "shell", str),
    ("system", "workspace", "workspace", str),
    ("system", "sessions_file", "sessions_file", str),
    ("agent", "max_iterations", "max_iterations", int),
    ("agent", "command_timeout", "command_timeout", int),
    ("agent", "max_file_read_chars", "max_file_read_chars", int),
    ("agent", "max_cmd_output_chars", "max_cmd_output_chars", int),
    ("agent", "require_confirm_command", "require_confirm_command", bool),
    ("agent", "require_confirm_write", "require_confirm_write", bool),
    ("agent", "enable_reflection", "enable_reflection", bool),
    ("agent", "system_prompt_extra", "system_prompt_extra", str),
    ("agent", "default_mode", "default_mode", str),
]


@dataclass
class AppConfig:
    base_url: str = "https://api.openai.com/v1"
    api_key: str = ""
    model: str = "gpt-4o"
    temperature: float = 0.2
    max_tokens: int = 4096
    timeout: int = 120
    stream: bool = True
    os_name: str = "windows"
    shell: str = "auto"
    workspace: str = "."
    sessions_file: str = "sessions.json"
    max_iterations: int = 25
    command_timeout: int = 60
    max_file_read_chars: int = 30000
    max_cmd_output_chars: int = 15000
    require_confirm_command: bool = True
    require_confirm_write: bool = False
    enable_reflection: bool = True
    system_prompt_extra: str = ""
    default_mode: str = "build"
    config_path: Path = field(default_factory=lambda: DEFAULT_CONFIG_PATH)

    def effective_os(self) -> str:
        v = (self.os_name or "").strip().lower()
        if v in ("windows", "win", "win32", "nt"):
            return "windows"
        if v in ("linux", "unix", "mac", "macos", "darwin"):
            return "linux"
        return "windows" if platform.system().lower().startswith("win") else "linux"

    def normalized_mode(self) -> str:
        return "plan" if (self.default_mode or "").strip().lower() == "plan" else "build"

    def resolve_workspace(self) -> Path:
        base = self.config_path.parent
        try:
            p = Path(os.path.expanduser(self.workspace or ".")).expanduser()
            if not p.is_absolute():
                p = base / p
            p = p.resolve()
            if p.is_dir():
                return p
        except Exception:
            pass
        return base if base.is_dir() else Path.cwd()

    def resolve_sessions_file(self) -> Path:
        base = self.config_path.parent
        raw = (self.sessions_file or "sessions.json").strip()
        p = Path(os.path.expanduser(raw))
        if not p.is_absolute():
            p = base / p
        try:
            return p.resolve()
        except Exception:
            return p


def _to_bool(v: str, default: bool) -> bool:
    s = str(v).strip().lower()
    if s in ("1", "true", "yes", "y", "on"):
        return True
    if s in ("0", "false", "no", "n", "off"):
        return False
    return default


def load_config(path: Path = DEFAULT_CONFIG_PATH) -> AppConfig:
    path = Path(path)
    if not path.exists():
        try:
            path.write_text(DEFAULT_CONFIG_TEXT, encoding="utf-8")
        except Exception:
            pass
    cp = configparser.ConfigParser(interpolation=None)  # 不做 % 插值，避免 key / url 含 % 時當掉
    try:
        cp.read(path, encoding="utf-8-sig")
    except Exception:
        pass
    cfg = AppConfig(config_path=path)
    for section, key, attr, typ in CONFIG_FIELDS:
        if not cp.has_option(section, key):
            continue
        raw = cp.get(section, key, fallback="")
        default = getattr(cfg, attr)
        try:
            if typ is bool:
                val: Any = _to_bool(raw, default)
            elif typ is int:
                val = int(float(raw.strip()))
            elif typ is float:
                val = float(raw.strip())
            else:
                val = raw.strip()
                if attr == "system_prompt_extra":
                    val = val.replace("\\n", "\n")
        except Exception:
            val = default
        setattr(cfg, attr, val)
    cfg.max_iterations = max(1, cfg.max_iterations)
    cfg.command_timeout = max(1, cfg.command_timeout)
    return cfg


def _fmt_config_value(v: Any) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    s = str(v)
    return s.replace("\r\n", "\n").replace("\n", "\\n")


def save_config(cfg: AppConfig) -> None:
    """把目前設定寫回 config.ini，盡量保留原本的註解與排版。"""
    path = cfg.config_path
    text = path.read_text(encoding="utf-8-sig") if path.exists() else DEFAULT_CONFIG_TEXT
    lines = text.splitlines()
    values = {(s, k): _fmt_config_value(getattr(cfg, a)) for s, k, a, _ in CONFIG_FIELDS}
    done = set()
    out: List[str] = []
    section = ""
    for line in lines:
        st = line.strip()
        if st.startswith("[") and st.endswith("]"):
            section = st[1:-1].strip().lower()
            out.append(line)
            continue
        m = re.match(r"^([A-Za-z0-9_]+)\s*[=:]", st) if st and not st.startswith(("#", ";")) else None
        if m and (section, m.group(1)) in values:
            key = m.group(1)
            out.append(f"{key} = {values[(section, key)]}")
            done.add((section, key))
        else:
            out.append(line)
    for (s, k), v in values.items():
        if (s, k) in done:
            continue
        idx = next((i for i, l in enumerate(out) if l.strip().lower() == f"[{s}]"), None)
        if idx is None:
            out.extend(["", f"[{s}]", f"{k} = {v}"])
        else:
            out.insert(idx + 1, f"{k} = {v}")
    path.write_text("\n".join(out) + "\n", encoding="utf-8")


# =============================================================================
# 2.5 檔案變更 Checkpoint (/undo /redo) 與 對話清單持久化 (sessions.json)
# =============================================================================
MAX_UNDO_STACK = 20
MAX_BACKUP_FILE_BYTES = 1_048_576      # 單檔 1 MB
MAX_BACKUP_DIR_FILES = 40
MAX_BACKUP_DIR_TOTAL_BYTES = 2_097_152  # 目錄刪除備份總上限 2 MB


class TurnFileTracker:
    """記錄單輪對話中被 write_file / edit_file / delete_path 變更的檔案原始狀態。"""

    def __init__(self) -> None:
        self.backups: Dict[str, Dict[str, Any]] = {}
        self._lock = threading.Lock()

    def _record_file(self, p: Path) -> None:
        key = str(p)
        if key in self.backups:
            return
        if not p.exists():
            self.backups[key] = {"existed": False, "is_dir": False, "b64": None, "too_large": False}
            return
        if p.is_file() or p.is_symlink():
            try:
                sz = p.stat().st_size
                if sz > MAX_BACKUP_FILE_BYTES:
                    self.backups[key] = {"existed": True, "is_dir": False, "b64": None, "too_large": True}
                else:
                    b64 = base64.b64encode(p.read_bytes()).decode("ascii")
                    self.backups[key] = {"existed": True, "is_dir": False, "b64": b64, "too_large": False}
            except OSError:
                self.backups[key] = {"existed": True, "is_dir": False, "b64": None, "too_large": True}

    def record_before_write(self, path: Path) -> None:
        with self._lock:
            self._record_file(path)

    def record_before_delete(self, path: Path) -> None:
        with self._lock:
            if not path.exists():
                return
            if path.is_file() or path.is_symlink():
                self._record_file(path)
                return
            if path.is_dir():
                count = 0
                total = 0
                too_big = False
                pending: List[Tuple[Path, bytes]] = []
                for root, dirs, files in os.walk(path):
                    dirs[:] = [d for d in dirs if d not in NOISY_DIRS]
                    for f in files:
                        fp = Path(root) / f
                        try:
                            sz = fp.stat().st_size
                            count += 1
                            total += sz
                            if count > MAX_BACKUP_DIR_FILES or total > MAX_BACKUP_DIR_TOTAL_BYTES or sz > MAX_BACKUP_FILE_BYTES:
                                too_big = True
                                break
                            pending.append((fp, fp.read_bytes()))
                        except OSError:
                            too_big = True
                            break
                    if too_big:
                        break
                if too_big:
                    self.backups[str(path)] = {"existed": True, "is_dir": True, "b64": None, "too_large": True}
                else:
                    for fp, data in pending:
                        k = str(fp)
                        if k not in self.backups:
                            self.backups[k] = {
                                "existed": True,
                                "is_dir": False,
                                "b64": base64.b64encode(data).decode("ascii"),
                                "too_large": False,
                            }

    def snapshot(self) -> Dict[str, Dict[str, Any]]:
        with self._lock:
            return dict(self.backups)


def capture_current_file_states(paths: List[str]) -> Dict[str, Dict[str, Any]]:
    """在執行 /undo 前，先拍下目前這些檔案的狀態，好讓 /redo 可以恢復。"""
    tracker = TurnFileTracker()
    for s in paths:
        p = Path(s)
        if p.exists() and p.is_dir():
            tracker.record_before_delete(p)
        else:
            tracker.record_before_write(p)
    return tracker.snapshot()


def restore_file_backups(backups: Dict[str, Dict[str, Any]]) -> Tuple[List[str], List[str]]:
    """將 backups 還原到磁碟，回傳 (已還原路徑清單, 略過說明清單)。"""
    restored: List[str] = []
    skipped: List[str] = []
    for path_str, info in backups.items():
        p = Path(path_str)
        if info.get("too_large"):
            skipped.append(f"{p.name} (檔案過大，無法自動備份/還原)")
            continue
        try:
            if not info.get("existed"):
                if p.exists() and (p.is_file() or p.is_symlink()):
                    p.unlink()
                    restored.append(f"刪除新建 {p.name}")
            elif not info.get("is_dir") and info.get("b64") is not None:
                data = base64.b64decode(info["b64"].encode("ascii"))
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(data)
                restored.append(f"還原 {p.name}")
        except Exception as e:
            skipped.append(f"{p.name} (還原失敗: {e})")
    return restored, skipped


@dataclass
class SessionData:
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    title: str = "新對話"
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)
    workspace: str = ""
    mode: str = "build"
    messages: List[Dict[str, Any]] = field(default_factory=list)
    ui_events: List[Dict[str, Any]] = field(default_factory=list)
    todos: List[Dict[str, str]] = field(default_factory=list)
    undo_stack: List[Dict[str, Any]] = field(default_factory=list)
    redo_stack: List[Dict[str, Any]] = field(default_factory=list)
    tok_in: int = 0
    tok_out: int = 0

    def user_turns(self) -> int:
        return sum(1 for m in self.messages if m.get("role") == "user")

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "title": self.title,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "workspace": self.workspace,
            "mode": self.mode,
            "messages": self.messages,
            "ui_events": self.ui_events,
            "todos": self.todos,
            "undo_stack": self.undo_stack[-MAX_UNDO_STACK:],
            "tok_in": self.tok_in,
            "tok_out": self.tok_out,
        }

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "SessionData":
        mode = str(d.get("mode") or "build").lower()
        return cls(
            id=str(d.get("id") or uuid.uuid4().hex[:12]),
            title=str(d.get("title") or "新對話"),
            created_at=float(d.get("created_at") or time.time()),
            updated_at=float(d.get("updated_at") or time.time()),
            workspace=str(d.get("workspace") or ""),
            mode="plan" if mode == "plan" else "build",
            messages=list(d.get("messages") or []),
            ui_events=list(d.get("ui_events") or []),
            todos=list(d.get("todos") or []),
            undo_stack=list(d.get("undo_stack") or [])[-MAX_UNDO_STACK:],
            redo_stack=[],
            tok_in=int(d.get("tok_in") or 0),
            tok_out=int(d.get("tok_out") or 0),
        )


class SessionStore:
    """原子寫入 JSON 對話清單。"""

    def __init__(self, path: Path):
        self.path = Path(path)

    def load(self) -> Tuple[List[SessionData], Optional[str]]:
        if not self.path.exists():
            return [], None
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8-sig"))
            if not isinstance(raw, dict):
                return [], None
            items = [SessionData.from_dict(x) for x in (raw.get("sessions") or []) if isinstance(x, dict)]
            active_id = raw.get("active_id")
            return items, (str(active_id) if active_id else None)
        except Exception:
            return [], None

    def save(self, sessions: List[SessionData], active_id: Optional[str]) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            payload = {
                "version": 2,
                "active_id": active_id,
                "sessions": [s.to_dict() for s in sessions],
            }
            tmp = self.path.with_suffix(self.path.suffix + ".tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(str(tmp), str(self.path))
        except Exception:
            pass


# =============================================================================
# 3. Markdown -> HTML (純 Python，Qt RichText 相容) 與 Diff 上色
# =============================================================================
C_TEXT = "#e2e8f0"
C_MUTED = "#8b95a7"
C_LINK = "#38bdf8"
C_CODE_BG = "#090c12"
MONO_FAMILY = "Cascadia Code, Consolas, Courier New, monospace"


def _inline(text: str) -> str:
    codes: List[str] = []

    def stash(m: "re.Match") -> str:
        codes.append(m.group(1))
        return f"\x00{len(codes) - 1}\x00"

    text = re.sub(r"`([^`\n]+)`", stash, text)
    text = html.escape(text, quote=False)
    text = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", text)
    text = re.sub(r"(?<![\*\w])\*(?!\s)([^*\n]+?)(?<!\s)\*(?![\*\w])", r"<i>\1</i>", text)
    text = re.sub(r"~~(.+?)~~", r"<s>\1</s>", text)
    text = re.sub(
        r"\[([^\]\n]+)\]\((https?://[^\s)]+)\)",
        lambda m: f'<a href="{m.group(2)}" style="color:{C_LINK}">{m.group(1)}</a>',
        text,
    )

    def restore(m: "re.Match") -> str:
        code = html.escape(codes[int(m.group(1))], quote=False)
        return (f'<span style="font-family:{MONO_FAMILY}; background-color:#2a3142; color:#f0abfc;">'
                f'&nbsp;{code}&nbsp;</span>')

    return re.sub(r"\x00(\d+)\x00", restore, text)


def _code_block_html(lang: str, code: str, highlight_code: bool = True) -> str:
    code = code.rstrip("\n")
    body = None
    if highlight_code and HAS_PYGMENTS and len(code) < 30000:
        try:
            lexer = _pyg_get_lexer(lang) if lang else _PygTextLexer()
        except Exception:
            lexer = _PygTextLexer()
        try:
            body = _pyg_highlight(code, lexer, _PYG_FORMATTER).rstrip("\n")
        except Exception:
            body = None
    if body is None:
        body = html.escape(code, quote=False)
    label = html.escape(lang) if lang else "code"
    return (
        '<table width="100%" cellspacing="0" cellpadding="8" style="margin-top:6px; margin-bottom:6px; border:1px solid #1e2433;">'
        f'<tr><td bgcolor="{C_CODE_BG}">'
        f'<div style="color:#64748b; font-size:11px;">{label}</div>'
        f'<div style="white-space:pre-wrap; font-family:{MONO_FAMILY}; font-size:13px; color:{C_TEXT};">{body}</div>'
        "</td></tr></table>"
    )


def render_markdown_to_html(md: str, streaming: bool = False) -> str:
    lines = md.replace("\r\n", "\n").split("\n")
    n = len(lines)
    out: List[str] = []
    para: List[str] = []
    i = 0

    def flush() -> None:
        if para:
            out.append('<p style="margin-top:4px; margin-bottom:4px;">' + "<br>".join(_inline(l) for l in para) + "</p>")
            para.clear()

    while i < n:
        line = lines[i]
        fence = re.match(r"^\s*```\s*([\w+#.\-]*)", line)
        if fence:
            flush()
            lang = fence.group(1)
            i += 1
            code: List[str] = []
            closed = False
            while i < n:
                if lines[i].strip().startswith("```"):
                    closed = True
                    break
                code.append(lines[i])
                i += 1
            if closed:
                i += 1  # 跳過結尾 fence
            # 串流中尚未閉合的程式碼區塊暫時略過 Pygments 高亮，確保 25fps 流暢度
            out.append(_code_block_html(lang, "\n".join(code), highlight_code=(closed or not streaming)))
            continue
        if not line.strip():
            flush()
            i += 1
            continue
        h = re.match(r"^\s{0,3}(#{1,6})\s+(.*)$", line)
        if h:
            flush()
            level = len(h.group(1))
            size = {1: 20, 2: 18, 3: 16, 4: 15}.get(level, 14)
            out.append(f'<div style="font-size:{size}px; font-weight:bold; margin-top:10px; margin-bottom:4px;">{_inline(h.group(2).strip())}</div>')
            i += 1
            continue
        if re.match(r"^\s*([-*_])(\s*\1){2,}\s*$", line):
            flush()
            out.append('<hr style="color:#334155;">')
            i += 1
            continue
        if line.lstrip().startswith("|") and i + 1 < n and "-" in lines[i + 1] and "|" in lines[i + 1] \
                and re.match(r"^\s*\|?[\s:|\-]+\|?\s*$", lines[i + 1]):
            flush()

            def cells(row: str) -> List[str]:
                return [c.strip() for c in row.strip().strip("|").split("|")]

            head = cells(line)
            i += 2
            rows: List[List[str]] = []
            while i < n and lines[i].lstrip().startswith("|"):
                rows.append(cells(lines[i]))
                i += 1
            t = ['<table border="1" cellspacing="0" cellpadding="5" style="margin-top:6px; margin-bottom:6px; border-color:#334155;">', "<tr>"]
            t += [f'<th bgcolor="#1f2533" align="left">{_inline(c)}</th>' for c in head]
            t.append("</tr>")
            for r in rows:
                t.append("<tr>" + "".join(f"<td>{_inline(c)}</td>" for c in r) + "</tr>")
            t.append("</table>")
            out.append("".join(t))
            continue
        if line.lstrip().startswith(">"):
            flush()
            quote: List[str] = []
            while i < n and lines[i].lstrip().startswith(">"):
                quote.append(re.sub(r"^\s*>\s?", "", lines[i]))
                i += 1
            out.append(f'<blockquote style="color:{C_MUTED}; margin-left:6px;">' + "<br>".join(_inline(q) for q in quote) + "</blockquote>")
            continue
        li = re.match(r"^(\s*)([-*+]|\d+[.)])\s+(.*)$", line)
        if li:
            flush()
            while i < n:
                m = re.match(r"^(\s*)([-*+]|\d+[.)])\s+(.*)$", lines[i])
                if not m:
                    break
                depth = min(len(m.group(1).replace("\t", "    ")) // 2, 6)
                marker = "•" if m.group(2) in "-*+" else m.group(2)
                out.append(f'<div style="margin-left:{8 + depth * 16}px; margin-top:2px; margin-bottom:2px;">{marker}&nbsp;{_inline(m.group(3))}</div>')
                i += 1
            continue
        para.append(line)
        i += 1
    flush()
    cursor = '&nbsp;<span style="color:#38bdf8;">▍</span>' if streaming else ""
    return f'<div style="color:{C_TEXT}; font-size:14px;">' + "".join(out) + cursor + "</div>"


def render_diff_to_html(text: str) -> str:
    rows = []
    for l in text.split("\n"):
        e = html.escape(l, quote=False) or "&nbsp;"
        if l.startswith("+++") or l.startswith("---"):
            color = "#94a3b8"
        elif l.startswith("+"):
            color = "#4ade80"
        elif l.startswith("-"):
            color = "#f87171"
        elif l.startswith("@@"):
            color = "#60a5fa"
        else:
            color = "#cbd5e1"
        rows.append(f'<span style="color:{color};">{e}</span>')
    return (f'<div style="white-space:pre-wrap; font-family:{MONO_FAMILY}; font-size:12px;">'
            + "<br>".join(rows) + "</div>")


def render_plain_to_html(text: str, color: str = "#cbd5e1") -> str:
    return (f'<div style="white-space:pre-wrap; font-family:{MONO_FAMILY}; font-size:12px; color:{color};">'
            + html.escape(text, quote=False) + "</div>")


# =============================================================================
# 4. Agent 工具箱 (讀檔 / 寫檔 / 編輯 / 列目錄 / 搜尋 / 執行指令 / 刪除 / 任務清單)
# =============================================================================
@dataclass
class ToolResult:
    ok: bool
    text: str                 # 回傳給 LLM 的內容
    summary: str = ""         # UI 一行摘要
    ui_detail: str = ""       # UI 展開後顯示 (空 = 同 text)
    denied: bool = False

    @property
    def status(self) -> str:
        return "denied" if self.denied else ("ok" if self.ok else "error")


def _obj(properties: Dict[str, Any], required: List[str]) -> Dict[str, Any]:
    return {"type": "object", "properties": properties, "required": required}


TOOLS_SCHEMA: List[Dict[str, Any]] = [
    {"type": "function", "function": {
        "name": "read_file",
        "description": "讀取文字檔內容 (附行號)。大型檔案請用 start_line / end_line 分段讀取。路徑可為工作目錄相對路徑或絕對路徑。",
        "parameters": _obj({
            "path": {"type": "string", "description": "檔案路徑"},
            "start_line": {"type": "integer", "description": "起始行 (1-based，可省略)"},
            "end_line": {"type": "integer", "description": "結束行 (含，可省略)"},
        }, ["path"])}},
    {"type": "function", "function": {
        "name": "write_file",
        "description": "建立新檔或『完整覆寫』檔案 (會自動建立上層資料夾)。若只是修改既有檔案的一小部分，請改用 edit_file。",
        "parameters": _obj({
            "path": {"type": "string", "description": "檔案路徑"},
            "content": {"type": "string", "description": "完整檔案內容"},
        }, ["path", "content"])}},
    {"type": "function", "function": {
        "name": "edit_file",
        "description": "精準取代檔案中的一段文字 (old_text 必須與檔案內容完全一致，且需唯一，否則請提供更多上下文或使用 replace_all)。",
        "parameters": _obj({
            "path": {"type": "string", "description": "檔案路徑"},
            "old_text": {"type": "string", "description": "要被取代的原始文字 (需完全一致，含縮排)"},
            "new_text": {"type": "string", "description": "取代後的新文字"},
            "replace_all": {"type": "boolean", "description": "是否取代所有出現處 (預設 false)"},
        }, ["path", "old_text", "new_text"])}},
    {"type": "function", "function": {
        "name": "list_directory",
        "description": "以樹狀方式列出資料夾內容。",
        "parameters": _obj({
            "path": {"type": "string", "description": "資料夾路徑 (預設 .)"},
            "max_depth": {"type": "integer", "description": "遞迴深度 1~4 (預設 2)"},
        }, [])}},
    {"type": "function", "function": {
        "name": "find_files",
        "description": "以檔名樣式 (萬用字元，如 *.py 或 test_*) 搜尋檔案，不分大小寫。",
        "parameters": _obj({
            "pattern": {"type": "string", "description": "檔名樣式，例如 *.py"},
            "path": {"type": "string", "description": "搜尋起點資料夾 (預設 .)"},
        }, ["pattern"])}},
    {"type": "function", "function": {
        "name": "search_text",
        "description": "在檔案內容中搜尋文字或正規表示式 (類似 grep)，回傳 檔案:行號: 內容。",
        "parameters": _obj({
            "query": {"type": "string", "description": "搜尋字串或正規表示式"},
            "path": {"type": "string", "description": "搜尋起點 (檔案或資料夾，預設 .)"},
            "file_pattern": {"type": "string", "description": "限制檔名樣式，例如 *.py (預設 *)"},
            "is_regex": {"type": "boolean", "description": "query 是否為正規表示式 (預設 false)"},
        }, ["query"])}},
    {"type": "function", "function": {
        "name": "run_command",
        "description": "在系統 Shell 執行指令並取得 stdout / stderr / exit code。用於執行程式、測試、安裝套件、git 等。不可執行需要互動輸入的指令。",
        "parameters": _obj({
            "command": {"type": "string", "description": "要執行的指令"},
            "cwd": {"type": "string", "description": "工作目錄 (預設為工作區根目錄)"},
            "timeout": {"type": "integer", "description": "逾時秒數 (預設依設定檔)"},
        }, ["command"])}},
    {"type": "function", "function": {
        "name": "delete_path",
        "description": "刪除檔案或資料夾 (一律需要使用者確認)。",
        "parameters": _obj({"path": {"type": "string", "description": "要刪除的路徑"}}, ["path"])}},
    {"type": "function", "function": {
        "name": "manage_todos",
        "description": "建立 / 更新任務清單以追蹤多步驟工作進度。每次呼叫需傳入『完整』清單。",
        "parameters": _obj({
            "todos": {"type": "array", "description": "完整任務清單", "items": _obj({
                "id": {"type": "string"},
                "content": {"type": "string", "description": "任務描述"},
                "status": {"type": "string", "enum": ["pending", "in_progress", "completed", "failed"]},
            }, ["content", "status"])},
        }, ["todos"])}},
]


PLAN_TOOL_NAMES: Set[str] = {"read_file", "list_directory", "find_files", "search_text", "manage_todos"}
PLAN_TOOLS_SCHEMA: List[Dict[str, Any]] = [
    t for t in TOOLS_SCHEMA if t["function"]["name"] in PLAN_TOOL_NAMES
]


def _count_diff_stats(diff_text: str) -> Tuple[int, int]:
    added = 0
    removed = 0
    for line in diff_text.splitlines():
        if line.startswith("+++") or line.startswith("---"):
            continue
        if line.startswith("+"):
            added += 1
        elif line.startswith("-"):
            removed += 1
    return added, removed


def _decode_bytes(data: bytes) -> Tuple[str, str]:
    for enc in ("utf-8", "utf-8-sig", "cp950", "gbk", "latin-1"):
        try:
            text = data.decode(enc)
            if enc == "utf-8" and data.startswith(b"\xef\xbb\xbf"):
                return text.lstrip("\ufeff"), "utf-8-sig"
            return text, enc
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", "replace"), "utf-8"


def _decode_output(data: bytes) -> str:
    if not data:
        return ""
    for enc in ("utf-8-sig", locale.getpreferredencoding(False), "cp950", "gbk"):
        try:
            return data.decode(enc)
        except Exception:
            continue
    return data.decode("utf-8", "replace")


def _truncate_middle(text: str, limit: int) -> str:
    if limit <= 0 or len(text) <= limit:
        return text
    head = int(limit * 0.4)
    tail = limit - head
    return text[:head] + f"\n... [已截斷 {len(text) - limit} 字元] ...\n" + text[-tail:]


def _is_binary(data: bytes) -> bool:
    return b"\x00" in data[:4096]


class AgentToolbox:
    """所有工具的實作。confirm_cb(title, detail, allow_session) -> (decision, reason)"""

    def __init__(self, cfg: AppConfig, workspace: Path,
                 confirm_cb: Callable[[str, str, bool], Tuple[str, str]],
                 todos_cb: Callable[[List[Dict[str, str]]], None],
                 output_cb: Optional[Callable[[str, str], None]] = None,
                 file_tracker: Optional[TurnFileTracker] = None,
                 allowed_tools: Optional[Set[str]] = None):
        self.cfg = cfg
        self.workspace = Path(workspace).resolve()
        self.confirm_cb = confirm_cb
        self.todos_cb = todos_cb
        self.output_cb = output_cb
        self.file_tracker = file_tracker
        self.allowed_tools = allowed_tools
        self.session_auto = False
        self._proc: Optional[subprocess.Popen] = None
        self._proc_lock = threading.Lock()
        self._aborted = False
        self._current_call_id = ""

    # ---------- 共用 ----------
    def _resolve(self, p: Any) -> Path:
        s = str(p).strip() if p not in (None, "") else "."
        pp = Path(os.path.expanduser(s))
        if not pp.is_absolute():
            pp = self.workspace / pp
        try:
            return pp.resolve()
        except Exception:
            return Path(os.path.abspath(pp))

    def _inside(self, p: Path) -> bool:
        try:
            p.relative_to(self.workspace)
            return True
        except ValueError:
            return False

    def _rel(self, p: Path) -> str:
        try:
            return p.relative_to(self.workspace).as_posix() or "."
        except ValueError:
            return str(p)

    def _confirm(self, title: str, detail: str, allow_session: bool) -> Tuple[bool, str]:
        decision, reason = self.confirm_cb(title, detail, allow_session)
        if decision == "allow_session":
            self.session_auto = True
            return True, reason
        return decision == "allow_once", reason

    def _denied(self, what: str, reason: str) -> ToolResult:
        msg = f"使用者拒絕了此操作 ({what})。" + (f"理由: {reason}。" if reason else "") + \
              "請不要重試相同操作；改用其他方法，或向使用者詢問該如何進行。"
        return ToolResult(False, msg, "使用者已拒絕", denied=True)

    def abort(self) -> None:
        self._aborted = True
        self.kill_active()

    # ---------- 分派 ----------
    def execute(self, name: str, args: Dict[str, Any], call_id: str = "") -> ToolResult:
        if self.allowed_tools is not None and name not in self.allowed_tools:
            return ToolResult(
                False,
                f"目前處於 PLAN (唯讀規劃) 模式，禁止執行工具 `{name}`。"
                "請改用唯讀工具 (read_file / list_directory / find_files / search_text / manage_todos) 完成分析與規劃，"
                "或提示使用者輸入 `/build` 切換到 BUILD 模式。",
                "PLAN 模式已禁止",
            )
        fn = getattr(self, "tool_" + name, None)
        if fn is None or name.startswith("_"):
            return ToolResult(False, f"未知的工具: {name}。可用工具: " + ", ".join(
                t["function"]["name"] for t in TOOLS_SCHEMA), "未知工具")
        self._current_call_id = call_id
        try:
            return fn(**args)
        except TypeError as e:
            return ToolResult(False, f"工具 {name} 的參數錯誤: {e}", "參數錯誤")
        except Exception as e:
            return ToolResult(False, f"工具 {name} 執行時發生例外: {type(e).__name__}: {e}", f"例外: {type(e).__name__}")
        finally:
            self._current_call_id = ""

    # ---------- read_file ----------
    def tool_read_file(self, path: str, start_line: Optional[int] = None, end_line: Optional[int] = None) -> ToolResult:
        p = self._resolve(path)
        if not p.exists():
            return ToolResult(False, f"檔案不存在: {p}。可先用 list_directory / find_files 確認路徑。", "檔案不存在")
        if p.is_dir():
            return ToolResult(False, f"{p} 是資料夾，請改用 list_directory。", "是資料夾")
        data = p.read_bytes()
        if _is_binary(data):
            return ToolResult(False, f"{p} 看起來是二進位檔 ({len(data)} bytes)，無法以文字讀取。", "二進位檔")
        text, enc = _decode_bytes(data)
        lines = text.splitlines()
        total = len(lines)
        if total == 0:
            return ToolResult(True, f"{self._rel(p)} 是空檔案。", "空檔案")
        try:
            s = max(1, int(start_line)) if start_line not in (None, "") else 1
            e = min(total, int(end_line)) if end_line not in (None, "") else total
        except (TypeError, ValueError):
            return ToolResult(False, "start_line / end_line 必須是整數。", "參數錯誤")
        if s > total:
            return ToolResult(False, f"start_line={s} 超過檔案總行數 {total}。", "行號超出範圍")
        out: List[str] = []
        used = 0
        last = s - 1
        limit = max(1000, self.cfg.max_file_read_chars)
        for idx in range(s, e + 1):
            row = f"{idx:>6} | {lines[idx - 1]}"
            if used + len(row) > limit and out:
                break
            out.append(row)
            used += len(row) + 1
            last = idx
        header = f"[{self._rel(p)}] 共 {total} 行，編碼 {enc}，顯示第 {s}-{last} 行"
        body = "\n".join(out)
        if last < e:
            body += f"\n... [輸出已截斷。尚有第 {last + 1}-{e} 行，請用 start_line={last + 1} 繼續讀取]"
        return ToolResult(True, header + "\n" + body, f"讀取 {last - s + 1}/{total} 行", ui_detail=header + "\n" + body)

    # ---------- 寫入 / 編輯 共用 ----------
    def _check_syntax(self, p: Path, text: str) -> str:
        suffix = p.suffix.lower()
        try:
            if suffix == ".py":
                ast.parse(text, filename=str(p))
            elif suffix == ".json":
                json.loads(text)
        except SyntaxError as e:
            return f"\n⚠ 語法檢查失敗: 第 {e.lineno} 行: {e.msg}。請修正後再繼續。"
        except json.JSONDecodeError as e:
            return f"\n⚠ JSON 格式錯誤: 第 {e.lineno} 行: {e.msg}。請修正後再繼續。"
        except Exception:
            return ""
        if suffix in (".py", ".json"):
            return "\n✔ 語法檢查通過。"
        return ""

    def _make_diff(self, old: str, new: str, rel: str, max_lines: int = 120) -> str:
        diff = list(difflib.unified_diff(old.splitlines(), new.splitlines(),
                                         fromfile=f"a/{rel}", tofile=f"b/{rel}", lineterm="", n=2))
        if len(diff) > max_lines:
            diff = diff[:max_lines] + [f"... [diff 過長，已省略 {len(diff) - max_lines} 行]"]
        return "\n".join(diff)

    def _write_confirm(self, p: Path, action: str, preview: str) -> Optional[ToolResult]:
        outside = not self._inside(p)
        need = outside or (self.cfg.require_confirm_write and not self.session_auto)
        if not need:
            return None
        title = f"{action} 工作目錄以外的檔案" if outside else f"{action}檔案"
        ok, reason = self._confirm(title, f"{p}\n\n{preview}", allow_session=not outside)
        return None if ok else self._denied(f"{action} {p}", reason)

    @staticmethod
    def _write_text(p: Path, text: str, enc: str, crlf: bool) -> None:
        if crlf:
            text = text.replace("\r\n", "\n").replace("\n", "\r\n")
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(text.encode(enc if enc != "latin-1" else "utf-8"))

    # ---------- write_file ----------
    def tool_write_file(self, path: str, content: str) -> ToolResult:
        p = self._resolve(path)
        if p.is_dir():
            return ToolResult(False, f"{p} 是資料夾，無法當成檔案寫入。", "是資料夾")
        existed = p.exists()
        old, enc, crlf = "", "utf-8", False
        if existed:
            data = p.read_bytes()
            if _is_binary(data):
                return ToolResult(False, f"{p} 是二進位檔，拒絕以文字覆寫。", "二進位檔")
            old, enc = _decode_bytes(data)
            crlf = "\r\n" in old
        preview = (self._make_diff(old, content, self._rel(p)) if existed
                   else "新檔案內容預覽:\n" + "\n".join(content.splitlines()[:40]))
        denied = self._write_confirm(p, "覆寫" if existed else "建立", preview)
        if denied:
            return denied
        if self.file_tracker is not None:
            self.file_tracker.record_before_write(p)
        self._write_text(p, content, enc, crlf)
        n = len(content.splitlines())
        check = self._check_syntax(p, content)
        if existed:
            diff = self._make_diff(old, content, self._rel(p))
            added, removed = _count_diff_stats(diff)
            text = f"已覆寫 {self._rel(p)} ({n} 行)。變更如下:\n{diff or '(內容無變化)'}{check}"
            return ToolResult(True, text, f"+{added} -{removed}", ui_detail=text)
        text = f"已建立 {self._rel(p)} ({n} 行, {len(content)} 字元)。{check}"
        ui = text + "\n\n" + "\n".join(content.splitlines()[:60])
        return ToolResult(True, text, f"新建 +{n} 行", ui_detail=ui)

    # ---------- edit_file ----------
    def tool_edit_file(self, path: str, old_text: str, new_text: str, replace_all: bool = False) -> ToolResult:
        p = self._resolve(path)
        if not p.exists() or p.is_dir():
            return ToolResult(False, f"檔案不存在: {p}。若要建立新檔請用 write_file。", "檔案不存在")
        if old_text == "":
            return ToolResult(False, "old_text 不可為空。若要建立新檔請用 write_file。", "old_text 為空")
        if old_text == new_text:
            return ToolResult(False, "old_text 與 new_text 相同，沒有任何變更。", "無變更")
        data = p.read_bytes()
        if _is_binary(data):
            return ToolResult(False, f"{p} 是二進位檔，無法編輯。", "二進位檔")
        text, enc = _decode_bytes(data)
        crlf = "\r\n" in text
        norm = text.replace("\r\n", "\n")
        old_n = old_text.replace("\r\n", "\n")
        new_n = new_text.replace("\r\n", "\n")
        count = norm.count(old_n)
        if count == 0:
            hint = ""
            first = next((l for l in old_n.split("\n") if l.strip()), "")
            if first:
                file_lines = norm.split("\n")
                best = difflib.get_close_matches(first, file_lines, n=1, cutoff=0.6)
                if best:
                    hint = f" 最接近的一行在第 {file_lines.index(best[0]) + 1} 行: {best[0].strip()[:120]!r}。"
            return ToolResult(False, "在檔案中找不到 old_text (需與檔案內容完全一致，包含空白與縮排)。"
                                     "請先用 read_file 確認最新內容再重試。" + hint, "找不到 old_text")
        if count > 1 and not replace_all:
            return ToolResult(False, f"old_text 在檔案中出現 {count} 次，無法確定要改哪一處。"
                                     "請提供更多上下文使其唯一，或設定 replace_all=true。", f"old_text 重複 {count} 次")
        new_full = norm.replace(old_n, new_n) if replace_all else norm.replace(old_n, new_n, 1)
        diff = self._make_diff(norm, new_full, self._rel(p))
        denied = self._write_confirm(p, "編輯", diff)
        if denied:
            return denied
        if self.file_tracker is not None:
            self.file_tracker.record_before_write(p)
        self._write_text(p, new_full, enc, crlf)
        check = self._check_syntax(p, new_full)
        added, removed = _count_diff_stats(diff)
        text_out = f"已編輯 {self._rel(p)} (取代 {count if replace_all else 1} 處)。變更如下:\n{diff}{check}"
        return ToolResult(True, text_out, f"+{added} -{removed}", ui_detail=text_out)

    # ---------- list_directory ----------
    def tool_list_directory(self, path: str = ".", max_depth: int = 2) -> ToolResult:
        p = self._resolve(path)
        if not p.exists():
            return ToolResult(False, f"路徑不存在: {p}", "路徑不存在")
        if not p.is_dir():
            return ToolResult(False, f"{p} 不是資料夾。", "不是資料夾")
        try:
            depth = min(4, max(1, int(max_depth)))
        except (TypeError, ValueError):
            depth = 2
        lines: List[str] = [f"{p}{os.sep}"]
        count = 0
        limit = 250
        truncated = False

        def walk(d: Path, level: int, prefix: str) -> None:
            nonlocal count, truncated
            try:
                entries = sorted(os.scandir(d), key=lambda e: (not e.is_dir(follow_symlinks=False), e.name.lower()))
            except (PermissionError, OSError) as ex:
                lines.append(f"{prefix}[無法存取: {ex}]")
                return
            for e in entries:
                if count >= limit:
                    truncated = True
                    return
                is_dir = e.is_dir(follow_symlinks=False)
                if is_dir and e.name in NOISY_DIRS:
                    lines.append(f"{prefix}{e.name}/  (略過)")
                    count += 1
                    continue
                lines.append(f"{prefix}{e.name}{'/' if is_dir else ''}")
                count += 1
                if is_dir and level < depth:
                    walk(Path(e.path), level + 1, prefix + "  ")

        walk(p, 1, "  ")
        if truncated:
            lines.append(f"... [已達 {limit} 筆上限，請指定更深的子資料夾或較小的 max_depth]")
        text = "\n".join(lines)
        return ToolResult(True, text, f"{count} 個項目", ui_detail=text)

    # ---------- find_files ----------
    def tool_find_files(self, pattern: str, path: str = ".") -> ToolResult:
        base = self._resolve(path)
        if not base.is_dir():
            return ToolResult(False, f"資料夾不存在: {base}", "資料夾不存在")
        pat = pattern.strip().lower()
        if not any(c in pat for c in "*?["):
            pat = f"*{pat}*"
        results: List[str] = []
        limit = 150
        for root, dirs, files in os.walk(base):
            dirs[:] = [d for d in dirs if d not in NOISY_DIRS]
            for f in files:
                full = Path(root) / f
                rel = full.relative_to(base).as_posix().lower()
                if fnmatch.fnmatch(f.lower(), pat) or ("/" in pat and fnmatch.fnmatch(rel, pat)):
                    results.append(self._rel(full))
                    if len(results) >= limit:
                        break
            if len(results) >= limit:
                break
        if not results:
            return ToolResult(True, f"找不到符合 '{pattern}' 的檔案。", "0 個結果")
        text = "\n".join(results) + (f"\n... [已達 {limit} 筆上限]" if len(results) >= limit else "")
        return ToolResult(True, text, f"{len(results)} 個結果", ui_detail=text)

    # ---------- search_text ----------
    def tool_search_text(self, query: str, path: str = ".", file_pattern: str = "*", is_regex: bool = False) -> ToolResult:
        base = self._resolve(path)
        if not base.exists():
            return ToolResult(False, f"路徑不存在: {base}", "路徑不存在")
        try:
            rx = re.compile(query if is_regex else re.escape(query), re.IGNORECASE)
        except re.error as e:
            return ToolResult(False, f"正規表示式錯誤: {e}", "正規表示式錯誤")
        fpat = (file_pattern or "*").lower()
        matches: List[str] = []
        limit = 100

        def scan(fp: Path) -> bool:
            try:
                if fp.stat().st_size > 2 * 1024 * 1024:
                    return False
                data = fp.read_bytes()
            except OSError:
                return False
            if _is_binary(data):
                return False
            text, _ = _decode_bytes(data)
            for no, line in enumerate(text.splitlines(), 1):
                if rx.search(line):
                    matches.append(f"{self._rel(fp)}:{no}: {line.strip()[:200]}")
                    if len(matches) >= limit:
                        return True
            return False

        if base.is_file():
            scan(base)
        else:
            done = False
            for root, dirs, files in os.walk(base):
                dirs[:] = [d for d in dirs if d not in NOISY_DIRS]
                for f in files:
                    if fnmatch.fnmatch(f.lower(), fpat) and scan(Path(root) / f):
                        done = True
                        break
                if done:
                    break
        if not matches:
            return ToolResult(True, f"找不到符合 '{query}' 的內容。", "0 個符合")
        text = "\n".join(matches) + (f"\n... [已達 {limit} 筆上限]" if len(matches) >= limit else "")
        return ToolResult(True, text, f"{len(matches)} 個符合", ui_detail=text)

    # ---------- run_command ----------
    def _shell_argv(self, command: str) -> Tuple[List[str], str]:
        host_win = os.name == "nt"
        want = (self.cfg.shell or "auto").strip().lower()
        if want == "auto":
            want = "powershell" if self.cfg.effective_os() == "windows" else "bash"
        if host_win:
            if want in ("bash", "sh"):
                b = shutil.which("bash") or shutil.which("sh")
                if b:
                    return [b, "-c", command], "bash"
                want = "powershell"
            if want == "cmd":
                return [os.environ.get("COMSPEC", "cmd.exe"), "/c", command], "cmd"
            exe = shutil.which("powershell") or shutil.which("pwsh") or "powershell.exe"
            prefix = "$OutputEncoding=[Console]::OutputEncoding=[Text.Encoding]::UTF8;$ProgressPreference='SilentlyContinue';"
            return [exe, "-NoProfile", "-NonInteractive", "-Command", prefix + command], "powershell"
        if want == "powershell" and shutil.which("pwsh"):
            return [shutil.which("pwsh"), "-NoProfile", "-NonInteractive", "-Command", command], "powershell"
        if want == "sh" and os.path.exists("/bin/sh"):
            return ["/bin/sh", "-c", command], "sh"
        if os.path.exists("/bin/bash"):
            return ["/bin/bash", "-lc", command], "bash"
        return ["/bin/sh", "-c", command], "sh"

    def kill_active(self) -> None:
        with self._proc_lock:
            proc = self._proc
        if proc is None or proc.poll() is not None:
            return
        try:
            if os.name == "nt":
                subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), timeout=10)
            else:
                import signal
                os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass

    def tool_run_command(self, command: str, cwd: Optional[str] = None, timeout: Optional[int] = None) -> ToolResult:
        if not str(command).strip():
            return ToolResult(False, "command 不可為空。", "指令為空")
        workdir = self._resolve(cwd) if cwd else self.workspace
        if not workdir.is_dir():
            return ToolResult(False, f"cwd 不存在或不是資料夾: {workdir}", "cwd 無效")
        if self.cfg.require_confirm_command and not self.session_auto:
            ok, reason = self._confirm("執行指令", f"工作目錄: {workdir}\n\n{command}", allow_session=True)
            if not ok:
                return self._denied("執行指令", reason)
        try:
            tmo = int(timeout) if timeout not in (None, "") else self.cfg.command_timeout
        except (TypeError, ValueError):
            tmo = self.cfg.command_timeout
        tmo = max(1, tmo)
        argv, shell_name = self._shell_argv(command)
        env = dict(os.environ)
        env.setdefault("PYTHONIOENCODING", "utf-8")
        env.setdefault("PYTHONUTF8", "1")
        kwargs: Dict[str, Any] = dict(stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                      cwd=str(workdir), env=env)
        if os.name == "nt":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        else:
            kwargs["start_new_session"] = True
        start = time.time()
        deadline = time.monotonic() + tmo
        call_id = self._current_call_id
        try:
            proc = subprocess.Popen(argv, **kwargs)
        except Exception as e:
            return ToolResult(False, f"無法啟動 {shell_name}: {e}", "無法啟動 Shell")
        with self._proc_lock:
            self._proc = proc
        out_chunks: List[bytes] = []
        err_chunks: List[bytes] = []
        cb_lock = threading.Lock()
        pending_text: List[str] = []
        last_emit = [0.0]

        def flush_cb(force: bool = False) -> None:
            if not self.output_cb or not pending_text:
                return
            now = time.monotonic()
            if force or (now - last_emit[0]) >= 0.06:
                merged = "".join(pending_text)
                pending_text.clear()
                last_emit[0] = now
                try:
                    self.output_cb(call_id, merged)
                except Exception:
                    pass

        def reader(stream: Any, target: List[bytes]) -> None:
            try:
                while True:
                    chunk = stream.readline()
                    if not chunk:
                        break
                    target.append(chunk)
                    if self.output_cb:
                        decoded = _decode_output(chunk)
                        if decoded:
                            with cb_lock:
                                pending_text.append(decoded)
                                flush_cb(force=False)
            except Exception:
                pass
            finally:
                try:
                    stream.close()
                except Exception:
                    pass

        t_out = threading.Thread(target=reader, args=(proc.stdout, out_chunks), daemon=True)
        t_err = threading.Thread(target=reader, args=(proc.stderr, err_chunks), daemon=True)
        t_out.start()
        t_err.start()
        timed_out = False
        try:
            while proc.poll() is None:
                if self._aborted:
                    self.kill_active()
                    break
                if time.monotonic() >= deadline:
                    timed_out = True
                    self.kill_active()
                    break
                with cb_lock:
                    flush_cb(force=False)
                time.sleep(0.05)
            t_out.join(timeout=2.0)
            t_err.join(timeout=2.0)
            with cb_lock:
                flush_cb(force=True)
        finally:
            with self._proc_lock:
                self._proc = None
        elapsed = time.time() - start
        out, err = _decode_output(b"".join(out_chunks)), _decode_output(b"".join(err_chunks))
        limit = self.cfg.max_cmd_output_chars
        code = proc.returncode
        parts = [f"[shell={shell_name}] [cwd={workdir}] [耗時 {elapsed:.1f}s]"]
        if self._aborted:
            parts.append("指令已被使用者中止。")
        elif timed_out:
            parts.append(f"⏱ 指令超過 {tmo} 秒逾時，已強制終止 (可能在等待輸入或是長時間運行；伺服器類程式請改用背景方式或加上逾時)。")
        else:
            parts.append(f"exit_code: {code}")
        if out.strip():
            parts.append("--- stdout ---\n" + _truncate_middle(out.rstrip(), limit))
        if err.strip():
            parts.append("--- stderr ---\n" + _truncate_middle(err.rstrip(), limit))
        if not out.strip() and not err.strip():
            parts.append("(無輸出)")
        text = "\n".join(parts)
        ok = (code == 0) and not timed_out and not self._aborted
        summary = "逾時" if timed_out else f"exit {code}"
        return ToolResult(ok, text, summary, ui_detail=f"$ {command}\n\n{text}")

    # ---------- delete_path ----------
    def tool_delete_path(self, path: str) -> ToolResult:
        p = self._resolve(path)
        if not p.exists():
            return ToolResult(False, f"路徑不存在: {p}", "路徑不存在")
        if p == self.workspace or p in self.workspace.parents or p == Path(p.anchor):
            return ToolResult(False, f"拒絕刪除受保護的路徑 (工作區根目錄、其上層或磁碟根目錄): {p}", "受保護路徑")
        kind = "資料夾 (含所有內容)" if p.is_dir() else "檔案"
        ok, reason = self._confirm("刪除" + ("資料夾" if p.is_dir() else "檔案"), f"{p}\n\n即將刪除{kind}，此動作無法復原。", allow_session=False)
        if not ok:
            return self._denied(f"刪除 {p}", reason)
        if self.file_tracker is not None:
            self.file_tracker.record_before_delete(p)
        if p.is_dir() and not p.is_symlink():
            shutil.rmtree(p)
        else:
            p.unlink()
        return ToolResult(True, f"已刪除 {self._rel(p)}", "已刪除")

    # ---------- manage_todos ----------
    def tool_manage_todos(self, todos: List[Dict[str, Any]]) -> ToolResult:
        if not isinstance(todos, list):
            return ToolResult(False, "todos 必須是陣列。", "參數錯誤")
        valid = {"pending", "in_progress", "completed", "failed"}
        items: List[Dict[str, str]] = []
        for idx, t in enumerate(todos, 1):
            if not isinstance(t, dict) or not str(t.get("content", "")).strip():
                continue
            status = str(t.get("status", "pending")).lower()
            items.append({"id": str(t.get("id", idx)), "content": str(t["content"]).strip(),
                          "status": status if status in valid else "pending"})
        self.todos_cb(items)
        icon = {"pending": "[ ]", "in_progress": "[~]", "completed": "[x]", "failed": "[!]"}
        done = sum(1 for t in items if t["status"] == "completed")
        text = f"任務清單已更新 ({done}/{len(items)} 完成):\n" + "\n".join(
            f"{icon[t['status']]} {t['content']}" for t in items)
        return ToolResult(True, text, f"{done}/{len(items)} 完成", ui_detail=text)


# =============================================================================
# 5. OpenCode 風格 System Prompt 與 Agent 工作執行緒
# =============================================================================
def _detect_git_info(workspace: Path) -> Tuple[bool, str]:
    """零子行程開銷偵測是否為 Git repo 與目前分支。"""
    cur = workspace
    for _ in range(6):
        git_entry = cur / ".git"
        if git_entry.exists():
            branch = ""
            try:
                head_file = git_entry / "HEAD" if git_entry.is_dir() else None
                if git_entry.is_file():
                    raw = git_entry.read_text(encoding="utf-8", errors="ignore").strip()
                    if raw.lower().startswith("gitdir:"):
                        gd = Path(raw.split(":", 1)[1].strip())
                        if not gd.is_absolute():
                            gd = (cur / gd).resolve()
                        head_file = gd / "HEAD"
                if head_file and head_file.is_file():
                    head = head_file.read_text(encoding="utf-8", errors="ignore").strip()
                    if head.startswith("ref: refs/heads/"):
                        branch = head[len("ref: refs/heads/"):]
                    elif head:
                        branch = f"detached@{head[:7]}"
            except Exception:
                pass
            return True, branch
        if cur.parent == cur:
            break
        cur = cur.parent
    return False, ""


def _read_workspace_overview(workspace: Path, limit: int = 30) -> str:
    try:
        entries = sorted(os.scandir(workspace), key=lambda e: (not e.is_dir(follow_symlinks=False), e.name.lower()))
        items = []
        for e in entries:
            if e.name in NOISY_DIRS:
                continue
            items.append(f"{e.name}/" if e.is_dir(follow_symlinks=False) else e.name)
            if len(items) >= limit:
                items.append("...")
                break
        return ", ".join(items) if items else "(空目錄)"
    except Exception:
        return "(無法讀取目錄)"


def _load_project_instructions(workspace: Path) -> str:
    """仿照 OpenCode / Claude Code，自動載入工作目錄的 AGENTS.md 或 CLAUDE.md。"""
    for fname in ("AGENTS.md", "CLAUDE.md", "OPENCODE.md"):
        p = workspace / fname
        if p.is_file():
            try:
                text = p.read_text(encoding="utf-8-sig", errors="replace").strip()
                if text:
                    return f"<project_instructions source=\"{fname}\">\n{_truncate_middle(text, 8000)}\n</project_instructions>"
            except Exception:
                pass
    return ""


def build_system_prompt(cfg: AppConfig, workspace: Path, mode: str = "build") -> str:
    mode_norm = "plan" if (mode or "").lower() == "plan" else "build"
    tgt = cfg.effective_os()
    host = platform.system() or "Unknown"
    is_git, git_branch = _detect_git_info(workspace)
    overview = _read_workspace_overview(workspace)
    shell_choice = (cfg.shell or "auto").strip().lower()
    if shell_choice == "auto":
        shell_choice = "powershell" if tgt == "windows" else "bash"

    if tgt == "windows":
        shell_rules = (
            "Shell environment is Windows (PowerShell 5.1 compatible unless configured otherwise):\n"
            "- Use PowerShell syntax (`Get-ChildItem`, `Get-Content`, `Select-String`, `Remove-Item`, `New-Item`).\n"
            "- Chain commands with `;` (NOT `&&` or `||`, which fail in PowerShell 5.1).\n"
            "- Quote paths containing spaces; reference env vars with `$env:NAME`.\n"
            f"- Run Python using: `& \"{sys.executable}\" script.py`"
        )
    else:
        shell_rules = (
            "Shell environment is Linux / POSIX (`bash`):\n"
            "- Standard POSIX commands (`ls`, `find`, `grep`, `cat`, `chmod`) and `&&` chaining are available.\n"
            f"- Run Python using: `{sys.executable} script.py`"
        )

    if mode_norm == "plan":
        mode_section = """# Current Mode: PLAN (Read-Only)
You are currently in **PLAN mode**.
- Your job is to explore the codebase, answer questions, analyze root causes, and produce a clear, concrete, step-by-step implementation plan.
- You MUST NOT modify files, create files, delete files, or run shell commands. Only read-only tools (`read_file`, `list_directory`, `find_files`, `search_text`, `manage_todos`) are available.
- When your plan is ready, present the exact files to edit, key changes, and verification steps, then let the user know they can switch to BUILD mode (`/build`) to execute it."""
    else:
        mode_section = """# Current Mode: BUILD (Full Access)
You are currently in **BUILD mode**.
- You have full access to inspect, create, edit, delete files, and execute shell commands to complete the user's request end-to-end.
- Work autonomously until the task is genuinely complete and verified, pausing only when a change is ambiguous, destructive without clear user intent, or requires user confirmation via the tool prompt."""

    prompt = f"""You are OpenCode-style AI Coding Agent — an interactive, careful, self-verifying software engineering agent running locally inside the user's workspace.

Use the instructions and tools below to assist the user with software engineering, debugging, refactoring, file reading, and documentation tasks.

# Tone and Style
- Be concise, direct, and grounded in tool output. Avoid filler, flattery, or unnecessary preamble.
- Default to the user's language (Traditional Chinese unless the user writes in another language).
- Format responses in clean Markdown. Reference specific code locations using `relative/path.py:line_number`.
- Never fabricate file contents, command outputs, or test results. Only claim what you actually verified.

{mode_section}

# Proactiveness & Task Management
- Understand before acting: always explore the workspace with `list_directory`, `find_files`, `search_text`, and `read_file` before making edits.
- For multi-step tasks (3+ distinct steps), call `manage_todos` upfront to plan, keep exactly ONE item `in_progress` at a time, and update the full list as soon as each step completes.
- Follow existing repository conventions, naming, imports, and formatting. Never assume a third-party library is installed — check first.
- Keep edits minimal and focused on the user's request; do not refactor unrelated code unless asked.

# Tool Usage Policy
You have the following exact tools:
- `read_file(path, start_line?, end_line?)`: Read file contents with line numbers. Always read a file before calling `edit_file` on it.
- `edit_file(path, old_text, new_text, replace_all?)`: Preferred tool for modifying existing files. `old_text` must match verbatim (including indentation and whitespace) and be unique unless `replace_all=true`.
- `write_file(path, content)`: Create a new file or completely overwrite an existing file (creates parent directories automatically).
- `list_directory(path?, max_depth?)`: View directory structure as a tree.
- `find_files(pattern, path?)`: Find files by wildcard/glob pattern (case-insensitive).
- `search_text(query, path?, file_pattern?, is_regex?)`: Search inside files (`path:line: content`).
- `run_command(command, cwd?, timeout?)`: Execute non-interactive shell commands for running code, tests, builds, linters, and git. `stdin` is closed — never run interactive prompts.
- `delete_path(path)`: Delete a file or directory (always prompts the user for confirmation).
- `manage_todos(todos)`: Track multi-step progress (always pass the full list; valid statuses: `pending`, `in_progress`, `completed`, `failed`).

Important rules:
1. Prefer specialized tools (`read_file`, `edit_file`, `write_file`, `list_directory`, `find_files`, `search_text`) over shell equivalents (`cat`, `grep`, `find`, `sed`, `echo >`).
2. When gathering independent information, you may call multiple read-only tools in a single turn.
3. For Windows/Linux commands, strictly obey the shell rules inside `<env>`.

# Engineering Loop (Explore -> Plan -> Edit -> Verify -> Reflect)
1. **Explore**: Inspect relevant files, structure, and existing patterns.
2. **Plan**: Outline the minimal change (use `manage_todos` for multi-step work).
3. **Edit**: Make surgical edits via `edit_file` (or create new files via `write_file`). Notice automatic `.py`/`.json` syntax feedback returned by write/edit tools.
4. **Verify**: In BUILD mode, run real checks via `run_command` (syntax check, unit tests, or running the script) to prove the solution works.
5. **Reflect & Fix**: If ANY tool or command fails:
   - Read the full error message carefully.
   - Diagnose the root cause (path, indentation, missing import, encoding, shell syntax, logic bug).
   - Never blindly repeat the identical failing call; adjust your approach, fix, and re-verify.
6. **Summarize**: Finish with a crisp report of what changed, which files were modified, what verification ran, and the actual result (plus any remaining caveats).

<env>
Working directory: {workspace}
Top-level entries: {overview}
Is directory a git repo: {"yes" if is_git else "no"}{f" (branch: {git_branch})" if git_branch else ""}
Target OS: {tgt}
Host OS: {host}
Shell: {shell_choice}
Python executable: {sys.executable}
Current mode: {mode_norm.upper()}
Today's date: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}
{shell_rules}
</env>
"""
    proj_inst = _load_project_instructions(workspace)
    if proj_inst:
        prompt += "\n" + proj_inst + "\n"
    extra = (cfg.system_prompt_extra or "").strip()
    if extra:
        prompt += "\n<user_instructions>\n" + extra + "\n</user_instructions>\n"
    if cfg.enable_reflection:
        prompt += "\n(Self-reflection enabled: after any failure or key milestone, explicitly verify output against expectations before proceeding.)\n"
    return prompt


class ThinkSplitter:
    """把串流文字中的 <think>...</think> 分離成 ('think', text) / ('content', text)。"""
    OPEN, CLOSE = "<think>", "</think>"

    def __init__(self) -> None:
        self.buf = ""
        self.in_think = False

    @staticmethod
    def _partial(buf: str, tag: str) -> int:
        for k in range(min(len(tag) - 1, len(buf)), 0, -1):
            if buf.endswith(tag[:k]):
                return k
        return 0

    def feed(self, text: str) -> List[Tuple[str, str]]:
        self.buf += text
        out: List[Tuple[str, str]] = []
        while True:
            tag = self.CLOSE if self.in_think else self.OPEN
            kind = "think" if self.in_think else "content"
            idx = self.buf.find(tag)
            if idx >= 0:
                if idx:
                    out.append((kind, self.buf[:idx]))
                self.buf = self.buf[idx + len(tag):]
                self.in_think = not self.in_think
                if not self.in_think:
                    self.buf = self.buf.lstrip("\n")
                continue
            keep = self._partial(self.buf, tag)
            emit = self.buf[:len(self.buf) - keep]
            if emit:
                out.append((kind, emit))
            self.buf = self.buf[len(self.buf) - keep:]
            break
        return out

    def flush(self) -> List[Tuple[str, str]]:
        out = [("think" if self.in_think else "content", self.buf)] if self.buf else []
        self.buf = ""
        return out


class StopRequested(Exception):
    pass


class AgentWorker(QThread):
    assistant_turn_started = pyqtSignal()
    reasoning_delta = pyqtSignal(str)
    content_delta = pyqtSignal(str)
    assistant_turn_finished = pyqtSignal()
    tool_started = pyqtSignal(str, str, dict)              # call_id, name, args
    tool_output_delta = pyqtSignal(str, str)               # call_id, live stdout/stderr chunk
    tool_finished = pyqtSignal(str, str, str, str, str)    # call_id, name, status(ok/error/denied), summary, detail
    todos_updated = pyqtSignal(list)
    status_changed = pyqtSignal(str, str)                  # state_key, text
    activity_changed = pyqtSignal(str)                     # OpenCode 動態狀態文字
    iteration_changed = pyqtSignal(int, int)
    usage_updated = pyqtSignal(int, int, int)
    confirm_requested = pyqtSignal(str, str, str, bool)    # req_id, title, detail, allow_session
    turn_checkpoint_ready = pyqtSignal(dict)               # file_backups dict for /undo
    error_occurred = pyqtSignal(str)
    run_finished = pyqtSignal(list, str)                   # history, reason(done/stopped/error/limit)

    def __init__(self, cfg: AppConfig, workspace: Path, history: List[Dict[str, Any]],
                 user_text: str, auto_approve: bool, mode: str = "build",
                 parent: Optional[QtCore.QObject] = None):
        super().__init__(parent)
        self.cfg = cfg
        self.workspace = Path(workspace)
        self.history: List[Dict[str, Any]] = list(history)
        self.user_text = user_text
        self.mode = "plan" if (mode or "").lower() == "plan" else "build"
        self._stop = threading.Event()
        self._confirm_event = threading.Event()
        self._confirm_result: Tuple[str, str] = ("deny", "")
        self._active_stream: Any = None
        self._client: Any = None
        self.file_tracker = TurnFileTracker()
        allowed = PLAN_TOOL_NAMES if self.mode == "plan" else None
        self.toolbox = AgentToolbox(
            cfg,
            self.workspace,
            self._request_confirm,
            self.todos_updated.emit,
            output_cb=self.tool_output_delta.emit,
            file_tracker=self.file_tracker,
            allowed_tools=allowed,
        )
        self.toolbox.session_auto = auto_approve
        self._last_sig: Optional[Tuple[str, str]] = None
        self._repeat = 0
        self._fail_streak = 0

    # ---------- 外部控制 ----------
    def set_auto_approve(self, v: bool) -> None:
        self.toolbox.session_auto = v

    def stop(self) -> None:
        self._stop.set()
        self._confirm_result = ("deny", "使用者按下停止")
        self._confirm_event.set()
        self.toolbox.abort()
        s = self._active_stream
        if s is not None:
            try:
                s.close()
            except Exception:
                pass
        c = self._client
        if c is not None:
            try:
                c.close()
            except Exception:
                pass

    def provide_confirm(self, decision: str, reason: str = "") -> None:
        self._confirm_result = (decision, reason)
        self._confirm_event.set()

    def _request_confirm(self, title: str, detail: str, allow_session: bool) -> Tuple[str, str]:
        if self._stop.is_set():
            return "deny", "已停止"
        self._confirm_event.clear()
        self._confirm_result = ("deny", "")
        self.status_changed.emit("waiting", "等待使用者確認…")
        self.confirm_requested.emit(uuid.uuid4().hex[:8], title, detail, allow_session)
        while not self._stop.is_set():
            if self._confirm_event.wait(0.2):
                break
        self.status_changed.emit("tool", "執行工具中…")
        if self._stop.is_set():
            return "deny", "已停止"
        return self._confirm_result

    # ---------- LLM 呼叫 ----------
    def _make_client(self) -> "OpenAI":
        return OpenAI(api_key=self.cfg.api_key or "EMPTY", base_url=(self.cfg.base_url or None),
                      timeout=float(self.cfg.timeout), max_retries=1)

    def _create(self, client: "OpenAI", kwargs: Dict[str, Any]) -> Tuple[Any, bool]:
        """呼叫 API；遇到部分相容伺服器不支援的參數時，自動移除後重試。回傳 (response_or_stream, used_stream)。"""
        for _ in range(5):
            try:
                return client.chat.completions.create(**kwargs), bool(kwargs.get("stream"))
            except openai.BadRequestError as e:
                msg = str(e).lower()
                if "stream_options" in msg and "stream_options" in kwargs:
                    kwargs.pop("stream_options")
                elif "stream" in msg and kwargs.get("stream"):
                    kwargs.pop("stream", None)
                    kwargs.pop("stream_options", None)
                elif "temperature" in msg and "temperature" in kwargs:
                    kwargs.pop("temperature")
                elif "max_tokens" in msg and "max_tokens" in kwargs:
                    kwargs["max_completion_tokens"] = kwargs.pop("max_tokens")
                elif "max_completion_tokens" in msg and "max_completion_tokens" in kwargs:
                    kwargs["max_tokens"] = kwargs.pop("max_completion_tokens")
                else:
                    raise
        return client.chat.completions.create(**kwargs), bool(kwargs.get("stream"))

    def _compact_history(self, messages: List[Dict[str, Any]]) -> None:
        """Context 過大時，壓縮較舊的工具輸出。"""
        total = sum(len(str(m.get("content") or "")) for m in messages)
        if total < 240_000:
            return
        for m in messages[:-8]:
            if m.get("role") == "tool" and len(m.get("content") or "") > 1000:
                m["content"] = m["content"][:700] + "\n...[舊的工具輸出已為節省 context 而截斷]..."

    def _call_llm(self, client: "OpenAI", messages: List[Dict[str, Any]]) -> Dict[str, Any]:
        active_tools = PLAN_TOOLS_SCHEMA if self.mode == "plan" else TOOLS_SCHEMA
        kwargs: Dict[str, Any] = dict(
            model=self.cfg.model,
            messages=messages,
            tools=active_tools,
            temperature=self.cfg.temperature,
        )
        if self.cfg.max_tokens and self.cfg.max_tokens > 0:
            kwargs["max_tokens"] = self.cfg.max_tokens
        content_parts: List[str] = []
        reasoning_parts: List[str] = []
        tool_acc: Dict[int, Dict[str, str]] = {}
        usage: Optional[Tuple[int, int, int]] = None
        splitter = ThinkSplitter()
        last_activity_phase = [""]
        last_arg_emit = [0.0]

        def set_phase(phase: str, force: bool = False) -> None:
            if force or phase != last_activity_phase[0]:
                last_activity_phase[0] = phase
                self.activity_changed.emit(phase)

        def emit_pieces(pieces: List[Tuple[str, str]]) -> None:
            for kind, txt in pieces:
                if not txt:
                    continue
                if kind == "think":
                    set_phase("思考中…")
                    reasoning_parts.append(txt)
                    self.reasoning_delta.emit(txt)
                else:
                    set_phase("串流回覆中…")
                    content_parts.append(txt)
                    self.content_delta.emit(txt)

        if self.cfg.stream:
            kwargs["stream"] = True
            kwargs["stream_options"] = {"include_usage": True}
        set_phase("等待模型回應…", force=True)
        resp_obj, used_stream = self._create(client, kwargs)
        if used_stream:
            stream = resp_obj
            self._active_stream = stream
            try:
                for chunk in stream:
                    if self._stop.is_set():
                        raise StopRequested()
                    u = getattr(chunk, "usage", None)
                    if u:
                        usage = (u.prompt_tokens or 0, u.completion_tokens or 0, u.total_tokens or 0)
                    if not chunk.choices:
                        continue
                    delta = chunk.choices[0].delta
                    if delta is None:
                        continue
                    r = getattr(delta, "reasoning_content", None) or getattr(delta, "reasoning", None)
                    if isinstance(r, str) and r:
                        set_phase("思考中…")
                        reasoning_parts.append(r)
                        self.reasoning_delta.emit(r)
                    if delta.content:
                        emit_pieces(splitter.feed(delta.content))
                    for tc in (delta.tool_calls or []):
                        idx = tc.index if tc.index is not None else len(tool_acc)
                        ent = tool_acc.setdefault(idx, {"id": "", "name": "", "args": ""})
                        name_just_arrived = False
                        if tc.id:
                            ent["id"] = tc.id
                        if tc.function:
                            if tc.function.name and not ent["name"]:
                                ent["name"] = tc.function.name
                                name_just_arrived = True
                            if tc.function.arguments:
                                ent["args"] += tc.function.arguments
                        now = time.monotonic()
                        if name_just_arrived or (now - last_arg_emit[0]) >= 0.12:
                            last_arg_emit[0] = now
                            tname = ent["name"] or "tool"
                            n_chars = len(ent["args"])
                            set_phase(f"正在準備工具 {tname} ({n_chars:,} 字元)…", force=True)
            except StopRequested:
                raise
            except Exception:
                if self._stop.is_set():
                    raise StopRequested()
                raise
            finally:
                self._active_stream = None
                try:
                    stream.close()
                except Exception:
                    pass
        else:
            resp = resp_obj
            if self._stop.is_set():
                raise StopRequested()
            msg = resp.choices[0].message
            r = getattr(msg, "reasoning_content", None) or getattr(msg, "reasoning", None)
            if isinstance(r, str) and r:
                set_phase("思考中…")
                reasoning_parts.append(r)
                self.reasoning_delta.emit(r)
            if msg.content:
                emit_pieces(splitter.feed(msg.content))
            for i, tc in enumerate(msg.tool_calls or []):
                tool_acc[i] = {"id": tc.id or "", "name": tc.function.name or "", "args": tc.function.arguments or ""}
            if resp.usage:
                usage = (resp.usage.prompt_tokens or 0, resp.usage.completion_tokens or 0, resp.usage.total_tokens or 0)
        emit_pieces(splitter.flush())
        calls = []
        for idx in sorted(tool_acc):
            ent = tool_acc[idx]
            if not ent["name"]:
                continue
            calls.append({"id": ent["id"] or f"call_{uuid.uuid4().hex[:10]}", "name": ent["name"], "args": ent["args"] or "{}"})
        return {"content": "".join(content_parts), "reasoning": "".join(reasoning_parts), "calls": calls, "usage": usage}

    # ---------- 反省提示 ----------
    def _reflection_hint(self, name: str, args_json: str, res: ToolResult) -> str:
        sig = (name, args_json)
        self._repeat = self._repeat + 1 if sig == self._last_sig else 1
        self._last_sig = sig
        self._fail_streak = 0 if res.ok else self._fail_streak + 1
        if not self.cfg.enable_reflection or res.denied:
            return ""
        hints = []
        if not res.ok:
            hints.append("[自我反省提示] 這次操作失敗了。請先仔細閱讀上方錯誤訊息，判斷根本原因 "
                         "(路徑? 參數? 語法? 缺少套件? 編碼?)；必要時先用 read_file / list_directory 確認實際狀況，"
                         "然後調整做法再繼續，不要原樣重試。")
        if self._fail_streak >= 3:
            hints.append(f"[自我反省提示] 已連續失敗 {self._fail_streak} 次，目前的方向很可能不對。"
                         "請停下來重新檢視假設，換一種完全不同的方法；若無法排除障礙，請向使用者說明並請求協助。")
        if self._repeat >= 2:
            hints.append("[自我反省提示] 你剛剛重複了完全相同的工具呼叫。請確認是否真的需要，避免陷入無效迴圈。")
        return ("\n\n" + "\n".join(hints)) if hints else ""

    # ---------- 主迴圈 ----------
    def run(self) -> None:
        history = self.history
        reason = "done"
        safe_len = len(history)
        try:
            history.append({"role": "user", "content": self.user_text})
            safe_len = len(history)
            client = self._make_client()
            self._client = client
            system_msg = {"role": "system", "content": build_system_prompt(self.cfg, self.workspace, mode=self.mode)}
            limit = max(1, self.cfg.max_iterations)
            reason = "limit"
            for it in range(1, limit + 1):
                if self._stop.is_set():
                    raise StopRequested()
                self.iteration_changed.emit(it, limit)
                self.status_changed.emit("thinking", "思考中…")
                self.activity_changed.emit(f"步驟 {it}/{limit} · 正在連線至 {self.cfg.model}…")
                messages = [system_msg] + history
                self._compact_history(messages)
                self.assistant_turn_started.emit()
                try:
                    result = self._call_llm(client, messages)
                finally:
                    self.assistant_turn_finished.emit()
                if result["usage"]:
                    self.usage_updated.emit(*result["usage"])
                msg: Dict[str, Any] = {"role": "assistant", "content": result["content"]}
                if result["calls"]:
                    msg["tool_calls"] = [{"id": c["id"], "type": "function",
                                          "function": {"name": c["name"], "arguments": c["args"]}} for c in result["calls"]]
                history.append(msg)
                if not result["calls"]:
                    safe_len = len(history)
                    reason = "done"
                    break
                for c in result["calls"]:
                    if self._stop.is_set():
                        raise StopRequested()
                    try:
                        args = json.loads(c["args"]) if c["args"].strip() else {}
                        if not isinstance(args, dict):
                            raise ValueError("arguments 必須是 JSON 物件")
                        parse_err = None
                    except Exception as e:
                        args, parse_err = {}, str(e)
                    self.tool_started.emit(c["id"], c["name"], args)
                    self.status_changed.emit("tool", f"執行工具: {c['name']}")
                    self.activity_changed.emit(f"執行工具: {c['name']}…")
                    if parse_err:
                        res = ToolResult(False, f"無法解析工具參數 (需為合法 JSON): {parse_err}。原始內容: {c['args'][:300]}", "參數 JSON 錯誤")
                    else:
                        res = self.toolbox.execute(c["name"], args, call_id=c["id"])
                    if self._stop.is_set():
                        raise StopRequested()
                    hint = self._reflection_hint(c["name"], c["args"], res)
                    self.tool_finished.emit(c["id"], c["name"], res.status, res.summary, res.ui_detail or res.text)
                    history.append({"role": "tool", "tool_call_id": c["id"], "content": res.text + hint})
                safe_len = len(history)
            if reason == "limit":
                self.error_occurred.emit(f"已達到最大步驟數 ({limit})，任務可能尚未完成。可輸入「繼續」讓 Agent 接著做，或在設定中調高 max_iterations。")
        except StopRequested:
            reason = "stopped"
        except Exception as e:
            reason = "error"
            self.error_occurred.emit(self._friendly_error(e))
        finally:
            self._client = None
            del history[safe_len:]
            self.turn_checkpoint_ready.emit(self.file_tracker.snapshot())
            self.status_changed.emit("idle", "就緒" if reason in ("done", "limit") else ("已停止" if reason == "stopped" else "發生錯誤"))
            self.run_finished.emit(history, reason)

    @staticmethod
    def _friendly_error(e: Exception) -> str:
        if isinstance(e, openai.AuthenticationError):
            return f"認證失敗 (API Key 無效或權限不足)，請在「設定」確認 api_key。\n{e}"
        if isinstance(e, openai.NotFoundError):
            return f"找不到模型或 API 路徑 (請確認 base_url 結尾是否為 /v1 以及 model 名稱)。\n{e}"
        if isinstance(e, openai.APIConnectionError):
            return f"無法連線到 LLM 伺服器，請確認 base_url 與網路。\n{e}"
        if isinstance(e, openai.RateLimitError):
            return f"請求過於頻繁或額度不足 (Rate limit / quota)。\n{e}"
        if isinstance(e, openai.BadRequestError):
            return f"伺服器拒絕了請求 (模型可能不支援 tools / function calling，或參數不相容)。\n{e}"
        if isinstance(e, openai.APIError):
            return f"LLM API 錯誤: {e}"
        return f"{type(e).__name__}: {e}\n{traceback.format_exc(limit=4)}"


# =============================================================================
# 6. PyQt5 介面 (OpenCode 風格)
# =============================================================================
UI_FONT_FAMILIES = ["Microsoft JhengHei UI", "Segoe UI", "Noto Sans CJK TC", "PingFang TC", "Arial", "sans-serif"]

SLASH_COMMANDS: List[Tuple[str, str]] = [
    ("/new", "建立新對話並儲存目前對話 (可加標題: /new 標題)"),
    ("/undo", "復原上一輪對話與該輪修改的檔案 (可加次數: /undo 2)"),
    ("/redo", "重做剛剛復原的對話與檔案變更"),
    ("/plan", "切換為 PLAN 唯讀規劃模式"),
    ("/build", "切換為 BUILD 完整執行模式"),
    ("/compact", "壓縮舊的工具輸出以節省 Context"),
    ("/clear", "清空目前對話中的訊息"),
    ("/help", "顯示所有可用指令與快捷鍵"),
]

APP_QSS = """
QMainWindow, QWidget#root { background: #0c0e14; }
QDialog { background: #131620; }
QWidget { color: #e2e8f0; }
QLabel { background: transparent; }
QToolTip { background: #1a2030; color: #e2e8f0; border: 1px solid #334155; padding: 4px; }

QFrame#header, QFrame#composer, QFrame#statusbar { background: #131620; border: none; }
QFrame#header { border-bottom: 1px solid #1f2636; }
QFrame#statusbar { border-top: 1px solid #1f2636; }
QFrame#composer { border-top: 1px solid #1f2636; }
QFrame#sidebar { background: #11141d; border-right: 1px solid #1f2636; }
QLabel#title { font-size: 15px; font-weight: bold; color: #f1f5f9; }
QLabel#pill { background: #1a2030; border: 1px solid #283145; border-radius: 6px; padding: 2px 9px; color: #cbd5e1; font-size: 12px; }
QLabel#statusText, QLabel#statusInfo { color: #8b95a7; font-size: 12px; }

QFrame#assistantCard { background: #171b26; border: 1px solid #232a3b; border-radius: 8px; }
QFrame#userCard { background: #141b2d; border: 1px solid #22304d; border-left: 3px solid #38bdf8; border-radius: 6px; }
QFrame#toolCard { background: #11151f; border: 1px solid #22293a; border-radius: 6px; }
QFrame#toolCard[state="error"] { border-color: #5c2228; }
QFrame#noticeCard { background: #221a10; border: 1px solid #6b4518; border-left: 3px solid #f59e0b; border-radius: 6px; }
QFrame#noticeCard[level="error"] { background: #241316; border: 1px solid #6f1d24; border-left: 3px solid #ef4444; }
QFrame#noticeCard[level="info"] { background: #111c29; border: 1px solid #1e3a5f; border-left: 3px solid #38bdf8; }
QFrame#todoBar { background: #131620; border: 1px solid #22293a; border-radius: 8px; }
QFrame#activityBar { background: #111724; border: 1px solid #1f2b42; border-radius: 8px; }
QFrame#welcome { background: #131620; border: 1px solid #22293a; border-radius: 10px; }

QTextBrowser { background: transparent; border: none; selection-background-color: #0284c7; }
QScrollArea { border: none; background: transparent; }
QScrollArea > QWidget > QWidget { background: transparent; }
QScrollBar:vertical { background: transparent; width: 9px; margin: 0; }
QScrollBar::handle:vertical { background: #273044; border-radius: 4px; min-height: 30px; }
QScrollBar::handle:vertical:hover { background: #3b4761; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: transparent; }

QListWidget#sessionList { background: transparent; border: none; outline: none; }
QListWidget#sessionList::item { border-radius: 6px; padding: 2px; margin: 2px 4px; border-left: 3px solid transparent; }
QListWidget#sessionList::item:hover { background: #1a2030; }
QListWidget#sessionList::item:selected { background: #1b2438; border-left: 3px solid #38bdf8; color: #f8fafc; }

QListWidget#cmdPopup { background: #131826; border: 1px solid #2d3a54; border-radius: 8px; padding: 4px; outline: none; }
QListWidget#cmdPopup::item { padding: 6px 10px; border-radius: 5px; color: #cbd5e1; font-size: 13px; }
QListWidget#cmdPopup::item:selected { background: #1e3a5f; color: #ffffff; }

QPushButton { background: #1a2030; border: 1px solid #2a3347; border-radius: 6px; padding: 5px 11px; color: #e2e8f0; }
QPushButton:hover { background: #232b40; border-color: #3b4761; }
QPushButton:disabled { color: #64748b; background: #141822; border-color: #1f2636; }
QPushButton#primary { background: #0284c7; border: none; color: white; font-weight: bold; }
QPushButton#primary:hover { background: #0369a1; }
QPushButton#primary:disabled { background: #163a53; color: #94a3b8; }
QPushButton#danger { background: #dc2626; border: none; color: white; font-weight: bold; }
QPushButton#danger:hover { background: #b91c1c; }
QPushButton#modeBuild { background: #0f2537; border: 1px solid #0284c7; color: #38bdf8; font-weight: bold; padding: 3px 10px; }
QPushButton#modeBuild:hover { background: #14324a; }
QPushButton#modePlan { background: #221936; border: 1px solid #7c3aed; color: #c4b5fd; font-weight: bold; padding: 3px 10px; }
QPushButton#modePlan:hover { background: #2d2049; }
QPushButton#flat { background: transparent; border: none; color: #8b95a7; padding: 2px 6px; }
QPushButton#flat:hover { color: #e2e8f0; background: #1f2636; }
QPushButton#chip { background: #171b26; border: 1px solid #262e42; border-radius: 8px; padding: 7px 14px; color: #cbd5e1; text-align: left; }
QPushButton#chip:hover { border-color: #38bdf8; color: white; background: #1b2232; }

QPlainTextEdit#chatInput { background: #0c0e14; border: 1px solid #283145; border-radius: 8px; padding: 8px 10px; font-size: 14px; selection-background-color: #0284c7; }
QPlainTextEdit#chatInput:focus { border: 1px solid #38bdf8; }
QLineEdit, QPlainTextEdit, QSpinBox, QDoubleSpinBox, QComboBox { background: #0c0e14; border: 1px solid #283145; border-radius: 6px; padding: 4px 6px; selection-background-color: #0284c7; }
QLineEdit:focus, QPlainTextEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus, QComboBox:focus { border: 1px solid #38bdf8; }
QComboBox QAbstractItemView { background: #131620; border: 1px solid #283145; selection-background-color: #0284c7; }
QMenu { background: #151a27; border: 1px solid #2b354b; padding: 4px; }
QMenu::item { padding: 6px 20px; border-radius: 4px; }
QMenu::item:selected { background: #1e3a5f; color: white; }
QCheckBox { spacing: 6px; }
QTabWidget::pane { border: 1px solid #22293a; border-radius: 6px; top: -1px; }
QTabBar::tab { background: #131620; border: 1px solid #22293a; padding: 6px 16px; margin-right: 2px; border-top-left-radius: 6px; border-top-right-radius: 6px; color: #8b95a7; }
QTabBar::tab:selected { background: #1a2030; color: white; }
"""


class AutoResizeTextBrowser(QTextBrowser):
    """高度自動隨內容變化的 QTextBrowser (用於聊天泡泡)。"""

    def __init__(self, parent: Optional[QWidget] = None, max_height: Optional[int] = None):
        super().__init__(parent)
        self._max_height = max_height
        self._fitting = False
        self.setFrameShape(QFrame.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded if max_height else Qt.ScrollBarAlwaysOff)
        self.setOpenExternalLinks(True)
        self.setTextInteractionFlags(Qt.TextSelectableByMouse | Qt.LinksAccessibleByMouse)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.document().setDocumentMargin(2)
        self.document().contentsChanged.connect(self._fit)

    def _fit(self) -> None:
        if self._fitting:
            return
        self._fitting = True
        try:
            w = self.viewport().width()
            if w <= 20:
                w = max(self.width(), 300)
            doc = self.document()
            doc.setTextWidth(w)
            h = int(doc.size().height()) + 6
            if self._max_height:
                h = min(h, self._max_height)
            if self.height() != h:
                self.setFixedHeight(h)
        finally:
            self._fitting = False

    def resizeEvent(self, e: QtGui.QResizeEvent) -> None:
        super().resizeEvent(e)
        self._fit()

    def showEvent(self, e: QtGui.QShowEvent) -> None:
        super().showEvent(e)
        self._fit()

    def wheelEvent(self, e: QtGui.QWheelEvent) -> None:
        bar = self.verticalScrollBar()
        if self._max_height and bar.maximum() > 0:
            at_top = bar.value() <= bar.minimum() and e.angleDelta().y() > 0
            at_bottom = bar.value() >= bar.maximum() and e.angleDelta().y() < 0
            if not (at_top or at_bottom):
                super().wheelEvent(e)
                return
        e.ignore()  # 交給外層捲動區


class UserMessageWidget(QFrame):
    """OpenCode 風格左側強調線的使用者提示區塊。"""

    def __init__(self, text: str):
        super().__init__()
        self.setObjectName("userCard")
        v = QVBoxLayout(self)
        v.setContentsMargins(12, 8, 12, 8)
        v.setSpacing(3)
        head = QLabel("❯  You")
        head.setStyleSheet("color:#38bdf8; font-size:11px; font-weight:bold;")
        v.addWidget(head)
        body = QLabel(text)
        body.setTextFormat(Qt.PlainText)
        body.setWordWrap(True)
        body.setStyleSheet("color:#f1f5f9; font-size:14px;")
        body.setTextInteractionFlags(Qt.TextSelectableByMouse)
        v.addWidget(body)


class AssistantMessageWidget(QFrame):
    def __init__(self):
        super().__init__()
        self.setObjectName("assistantCard")
        self.content = ""
        self.reasoning = ""
        self._think_open = True
        self._think_auto_closed = False
        self._streaming = True
        self._first_think_done = False
        self._first_content_done = False
        v = QVBoxLayout(self)
        v.setContentsMargins(14, 10, 14, 12)
        v.setSpacing(6)
        head = QHBoxLayout()
        title = QLabel("◈  OpenCode Agent")
        title.setStyleSheet("color:#8b95a7; font-size:12px; font-weight:bold;")
        head.addWidget(title)
        head.addStretch(1)
        self.copy_btn = QPushButton("複製")
        self.copy_btn.setObjectName("flat")
        self.copy_btn.setCursor(Qt.PointingHandCursor)
        self.copy_btn.clicked.connect(self._copy)
        head.addWidget(self.copy_btn)
        v.addLayout(head)
        self.think_btn = QPushButton("💭 思考中…  ▾")
        self.think_btn.setObjectName("flat")
        self.think_btn.setCursor(Qt.PointingHandCursor)
        self.think_btn.setStyleSheet("text-align:left; color:#94a3b8;")
        self.think_btn.clicked.connect(self._toggle_think)
        self.think_btn.hide()
        v.addWidget(self.think_btn, 0, Qt.AlignLeft)
        self.think_view = AutoResizeTextBrowser(max_height=220)
        self.think_view.setStyleSheet("background:#10141e; border-left:2px solid #334155; border-radius:4px; padding-left:6px;")
        self.think_view.hide()
        v.addWidget(self.think_view)
        self.content_view = AutoResizeTextBrowser()
        self.content_view.hide()
        v.addWidget(self.content_view)
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(40)  # 25fps 串流更新，流暢不卡頓
        self._timer.timeout.connect(self._render)
        self._dirty_think = False
        self._dirty_content = False
        self.hide()

    def is_empty(self) -> bool:
        return not self.content.strip() and not self.reasoning.strip()

    def _copy(self) -> None:
        QApplication.clipboard().setText(self.content or self.reasoning)
        self.copy_btn.setText("已複製 ✓")
        QTimer.singleShot(1200, lambda: self.copy_btn.setText("複製"))

    def _toggle_think(self) -> None:
        self._think_open = not self._think_open
        self.think_view.setVisible(self._think_open)
        self._update_think_title(streaming=self._streaming and not self._think_auto_closed and not self.content)

    def _update_think_title(self, streaming: bool) -> None:
        arrow = "▾" if self._think_open else "▸"
        self.think_btn.setText(f"💭 {'思考中…' if streaming else '思考與反省'}  {arrow}")

    def append_reasoning(self, text: str) -> None:
        self.reasoning += text
        if not self.isVisible():
            self.show()
        self.think_btn.show()
        if self._think_open:
            self.think_view.show()
        self._update_think_title(streaming=True)
        self._dirty_think = True
        if not self._first_think_done:
            self._first_think_done = True
            self._render()  # 首個思考 token 立即渲染
        elif not self._timer.isActive():
            self._timer.start()

    def append_content(self, text: str) -> None:
        self.content += text
        if not self.content.strip():
            return
        if not self.isVisible():
            self.show()
        self.content_view.show()
        if self.reasoning and not self._think_auto_closed:  # 開始輸出正文後，自動收合思考區
            self._think_auto_closed = True
            self._think_open = False
            self.think_view.hide()
            self._update_think_title(streaming=False)
        self._dirty_content = True
        if not self._first_content_done:
            self._first_content_done = True
            self._render()  # 首個內容 token 立即渲染
        elif not self._timer.isActive():
            self._timer.start()

    def _render(self) -> None:
        if self._dirty_think:
            self._dirty_think = False
            cur = '&nbsp;<span style="color:#38bdf8;">▍</span>' if (self._streaming and not self.content) else ""
            self.think_view.setHtml('<div style="color:#94a3b8; font-size:13px; white-space:pre-wrap;">'
                                    + html.escape(self.reasoning.strip(), quote=False) + cur + "</div>")
            bar = self.think_view.verticalScrollBar()
            bar.setValue(bar.maximum())
        if self._dirty_content:
            self._dirty_content = False
            self.content_view.setHtml(render_markdown_to_html(self.content, streaming=self._streaming))

    def finish(self) -> None:
        self._streaming = False
        self._timer.stop()
        self._dirty_think = bool(self.reasoning)
        self._dirty_content = bool(self.content.strip())
        self._render()
        if self.reasoning:
            self._update_think_title(streaming=False)


class ToolCallWidget(QFrame):
    ICONS = {"read_file": "📖", "write_file": "📝", "edit_file": "🔧", "list_directory": "📂", "find_files": "🔍",
             "search_text": "🔎", "run_command": "⚡", "delete_path": "🗑️", "manage_todos": "📋"}
    BADGES = {
        "running": ("⏳ 執行中", "#f59e0b"), "ok": ("✓ 完成", "#22c55e"),
        "error": ("✗ 失敗", "#ef4444"), "denied": ("⊘ 已拒絕", "#9ca3af"), "aborted": ("■ 已中止", "#9ca3af"),
    }

    def __init__(self, name: str, args: Dict[str, Any]):
        super().__init__()
        self.setObjectName("toolCard")
        self.setProperty("state", "running")
        self.name = name
        self.args = args
        self.state = "running"
        self._open = False
        self._live_buf = ""
        self._live_dirty = False
        v = QVBoxLayout(self)
        v.setContentsMargins(10, 6, 10, 6)
        v.setSpacing(4)
        head_w = QWidget()
        head_w.setCursor(Qt.PointingHandCursor)
        head_w.mousePressEvent = lambda _e: self._toggle()
        row = QHBoxLayout(head_w)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(8)
        icon = QLabel(f"{self.ICONS.get(name, '🛠️')}")
        row.addWidget(icon)
        nm = QLabel(name)
        nm.setStyleSheet(f"font-weight:bold; color:#cbd5e1; font-family:{MONO_FAMILY}; font-size:12px;")
        row.addWidget(nm)
        self.preview = QLabel(self._preview(name, args))
        self.preview.setStyleSheet(f"color:#7c8aa5; font-family:{MONO_FAMILY}; font-size:12px;")
        self.preview.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        row.addWidget(self.preview, 1)
        self.badge = QLabel()
        row.addWidget(self.badge)
        self.toggle = QPushButton("▸")
        self.toggle.setObjectName("flat")
        self.toggle.setFixedWidth(24)
        self.toggle.setCursor(Qt.PointingHandCursor)
        self.toggle.clicked.connect(self._toggle)
        row.addWidget(self.toggle)
        v.addWidget(head_w)
        self.body = AutoResizeTextBrowser(max_height=340)
        self.body.setStyleSheet("background:#090c12; border-radius:5px; padding:4px;")
        self.body.hide()
        v.addWidget(self.body)
        self._live_timer = QTimer(self)
        self._live_timer.setSingleShot(True)
        self._live_timer.setInterval(80)
        self._live_timer.timeout.connect(self._flush_live)
        self._set_badge("running", "")
        self._detail = ""
        self._refresh_body()

    @staticmethod
    def _preview(name: str, a: Dict[str, Any]) -> str:
        def g(k: str) -> str:
            return str(a.get(k, ""))
        if name == "read_file":
            rng = f"  [{g('start_line') or 1}-{g('end_line') or '…'}]" if a.get("start_line") or a.get("end_line") else ""
            s = g("path") + rng
        elif name == "write_file":
            s = f"{g('path')}  ({len(g('content'))} 字元)"
        elif name in ("edit_file", "delete_path"):
            s = g("path")
        elif name == "list_directory":
            s = g("path") or "."
        elif name == "find_files":
            s = g("pattern")
        elif name == "search_text":
            s = g("query") + (f"  in {g('path')}" if a.get("path") else "")
        elif name == "run_command":
            s = g("command").replace("\n", " ⏎ ")
        elif name == "manage_todos":
            s = f"{len(a.get('todos') or [])} 項任務"
        else:
            s = json.dumps(a, ensure_ascii=False)
        return s[:160]

    def _set_badge(self, state: str, summary: str) -> None:
        text, color = self.BADGES.get(state, self.BADGES["ok"])
        if summary and state != "running":
            text = f"{text} · {summary}"
        self.badge.setText(text)
        self.badge.setStyleSheet(f"color:{color}; font-size:12px; font-weight:bold;")

    def _toggle(self) -> None:
        self._open = not self._open
        self.toggle.setText("▾" if self._open else "▸")
        self.body.setVisible(self._open)
        self._refresh_body()

    def append_live_output(self, chunk: str) -> None:
        """接收 run_command 即時 stdout/stderr，自動展開並捲動到最新輸出。"""
        if not chunk:
            return
        self._live_buf += chunk
        if len(self._live_buf) > 12000:
            self._live_buf = "...[已略過較早輸出]...\n" + self._live_buf[-10000:]
        if not self._open:
            self._open = True
            self.toggle.setText("▾")
            self.body.setVisible(True)
        self._live_dirty = True
        if not self._live_timer.isActive():
            self._live_timer.start()

    def _flush_live(self) -> None:
        if not self._live_dirty or self.state != "running":
            return
        self._live_dirty = False
        cmd_line = "$ " + str(self.args.get("command", "")) + "\n\n"
        self.body.setHtml(render_plain_to_html(cmd_line + self._live_buf, "#cbd5e1"))
        bar = self.body.verticalScrollBar()
        bar.setValue(bar.maximum())

    def _refresh_body(self) -> None:
        if not self._open:
            return
        if self.state == "running" and self._live_buf:
            cmd_line = "$ " + str(self.args.get("command", "")) + "\n\n"
            self.body.setHtml(render_plain_to_html(cmd_line + self._live_buf, "#cbd5e1"))
            return
        shown = {k: v for k, v in self.args.items() if k not in ("content", "old_text", "new_text", "todos")}
        head = ""
        if shown and self.name != "run_command":
            head = ('<div style="color:#64748b; font-size:12px; white-space:pre-wrap;">參數: '
                    + html.escape(json.dumps(shown, ensure_ascii=False)[:600], quote=False) + "</div><br>")
        if self._detail and re.search(r"^(\+\+\+ |@@ )", self._detail, re.M):
            body = render_diff_to_html(self._detail)
        elif self._detail:
            body = render_plain_to_html(self._detail)
        else:
            body = '<span style="color:#64748b;">(執行中…)</span>' if self.state == "running" else '<span style="color:#64748b;">(無輸出)</span>'
        if self.name == "run_command" and self.state == "running":
            body = render_plain_to_html("$ " + str(self.args.get("command", "")))
        self.body.setHtml(head + body)

    def set_result(self, state: str, summary: str, detail: str) -> None:
        self._live_timer.stop()
        self._live_dirty = False
        self.state = state
        self._detail = detail
        self.setProperty("state", state)
        self.style().unpolish(self)
        self.style().polish(self)
        self._set_badge(state, summary)
        self._refresh_body()

    def abort_if_pending(self) -> None:
        if self.state == "running":
            self.set_result("aborted", "", self._detail or self._live_buf)


class NoticeWidget(QFrame):
    def __init__(self, text: str, level: str = "warn"):
        super().__init__()
        self.setObjectName("noticeCard")
        self.setProperty("level", level)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(12, 8, 12, 8)
        icon = {"warn": "⚠️", "error": "❌", "info": "ℹ️"}.get(level, "ℹ️")
        color = {"warn": "#fde68a", "error": "#fecaca", "info": "#bae6fd"}.get(level, "#e2e8f0")
        lbl = QLabel(f"{icon}  {text}")
        lbl.setWordWrap(True)
        lbl.setTextInteractionFlags(Qt.TextSelectableByMouse)
        lbl.setStyleSheet(f"color:{color}; font-size:13px;")
        lay.addWidget(lbl, 1)


class ActivityIndicatorWidget(QFrame):
    """OpenCode 風格動態運作列 (點字 Spinner + 即時階段 + 耗時秒數)。"""
    FRAMES = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"

    def __init__(self):
        super().__init__()
        self.setObjectName("activityBar")
        self._idx = 0
        self._start = 0.0
        self._text = ""
        h = QHBoxLayout(self)
        h.setContentsMargins(12, 5, 12, 5)
        h.setSpacing(8)
        self.spinner = QLabel("⠋")
        self.spinner.setStyleSheet(f"color:#38bdf8; font-family:{MONO_FAMILY}; font-size:14px; font-weight:bold;")
        h.addWidget(self.spinner)
        self.label = QLabel()
        self.label.setStyleSheet("color:#cbd5e1; font-size:12px;")
        h.addWidget(self.label, 1)
        self.elapsed = QLabel("0.0s")
        self.elapsed.setStyleSheet(f"color:#64748b; font-family:{MONO_FAMILY}; font-size:12px;")
        h.addWidget(self.elapsed)
        hint = QLabel("Esc 中止")
        hint.setStyleSheet("color:#475569; font-size:11px;")
        h.addWidget(hint)
        self._timer = QTimer(self)
        self._timer.setInterval(90)
        self._timer.timeout.connect(self._tick)
        self.hide()

    def start(self, text: str = "正在連線…") -> None:
        self._idx = 0
        self._start = time.monotonic()
        self._text = text
        self.label.setText(text)
        self.elapsed.setText("0.0s")
        self.show()
        if not self._timer.isActive():
            self._timer.start()

    def set_text(self, text: str) -> None:
        self._text = text
        self.label.setText(text)

    def stop(self) -> None:
        self._timer.stop()
        self.hide()

    def _tick(self) -> None:
        self._idx = (self._idx + 1) % len(self.FRAMES)
        self.spinner.setText(self.FRAMES[self._idx])
        sec = max(0.0, time.monotonic() - self._start)
        self.elapsed.setText(f"{sec:.1f}s")


class TodoBarWidget(QFrame):
    ICON = {"completed": "✅", "in_progress": "⏳", "pending": "⬜", "failed": "❌"}

    def __init__(self):
        super().__init__()
        self.setObjectName("todoBar")
        self._open = True
        self._todos: List[Dict[str, str]] = []
        v = QVBoxLayout(self)
        v.setContentsMargins(10, 6, 10, 8)
        v.setSpacing(2)
        self.head = QPushButton()
        self.head.setObjectName("flat")
        self.head.setStyleSheet("text-align:left; font-weight:bold; color:#cbd5e1;")
        self.head.setCursor(Qt.PointingHandCursor)
        self.head.clicked.connect(self._toggle)
        v.addWidget(self.head)
        self.body = QLabel()
        self.body.setTextFormat(Qt.RichText)
        self.body.setWordWrap(True)
        v.addWidget(self.body)
        self.hide()

    def _toggle(self) -> None:
        self._open = not self._open
        self._refresh()

    def set_todos(self, todos: List[Dict[str, str]]) -> None:
        self._todos = todos
        self._refresh()

    def clear(self) -> None:
        self._todos = []
        self.hide()

    def _refresh(self) -> None:
        if not self._todos:
            self.hide()
            return
        done = sum(1 for t in self._todos if t["status"] == "completed")
        self.head.setText(f"📋 任務進度 ({done}/{len(self._todos)})  {'▾' if self._open else '▸'}")
        rows = []
        for t in self._todos:
            color = {"completed": "#6b7280", "in_progress": "#fbbf24", "failed": "#f87171"}.get(t["status"], "#cbd5e1")
            deco = "text-decoration:line-through;" if t["status"] == "completed" else ""
            rows.append(f'{self.ICON.get(t["status"], "⬜")}&nbsp;<span style="color:{color};{deco}">{html.escape(t["content"], quote=False)}</span>')
        self.body.setText("<br>".join(rows))
        self.body.setVisible(self._open)
        self.show()


class SessionSidebarWidget(QFrame):
    """OpenCode 風格左側對話清單側邊欄，支援建立 / 搜尋 / 切換 / 重新命名 / 刪除。"""
    session_selected = pyqtSignal(str)
    new_requested = pyqtSignal()
    rename_requested = pyqtSignal(str)
    delete_requested = pyqtSignal(str)

    def __init__(self):
        super().__init__()
        self.setObjectName("sidebar")
        self.setFixedWidth(252)
        self._sessions: List[SessionData] = []
        self._active_id: Optional[str] = None
        v = QVBoxLayout(self)
        v.setContentsMargins(8, 10, 8, 8)
        v.setSpacing(8)

        top = QHBoxLayout()
        top.setSpacing(6)
        lbl = QLabel("對話清單")
        lbl.setStyleSheet("font-size:12px; font-weight:bold; color:#8b95a7; padding-left:2px;")
        top.addWidget(lbl)
        top.addStretch(1)
        self.new_btn = QPushButton("＋ 新對話")
        self.new_btn.setStyleSheet("padding:3px 9px; font-size:12px;")
        self.new_btn.setCursor(Qt.PointingHandCursor)
        self.new_btn.clicked.connect(self.new_requested.emit)
        top.addWidget(self.new_btn)
        v.addLayout(top)

        self.search = QLineEdit()
        self.search.setPlaceholderText("搜尋對話…")
        self.search.textChanged.connect(self._rebuild)
        v.addWidget(self.search)

        self.list_w = QListWidget()
        self.list_w.setObjectName("sessionList")
        self.list_w.setContextMenuPolicy(Qt.CustomContextMenu)
        self.list_w.customContextMenuRequested.connect(self._show_menu)
        self.list_w.itemClicked.connect(self._on_clicked)
        v.addWidget(self.list_w, 1)

        hint = QLabel("右鍵對話可改名或刪除")
        hint.setStyleSheet("color:#475569; font-size:11px; padding-left:4px;")
        v.addWidget(hint)

    def set_sessions(self, sessions: List[SessionData], active_id: Optional[str]) -> None:
        self._sessions = list(sessions)
        self._active_id = active_id
        self._rebuild()

    def _rebuild(self) -> None:
        q = self.search.text().strip().lower()
        self.list_w.blockSignals(True)
        self.list_w.clear()
        ordered = sorted(self._sessions, key=lambda s: s.updated_at, reverse=True)
        for s in ordered:
            if q and q not in s.title.lower():
                continue
            item = QListWidgetItem()
            item.setData(Qt.UserRole, s.id)
            turns = s.user_turns()
            ts = datetime.fromtimestamp(s.updated_at).strftime("%m/%d %H:%M")
            done = sum(1 for t in s.todos if t.get("status") == "completed")
            todo_txt = f"  ·  ✓{done}/{len(s.todos)}" if s.todos else ""
            mode_tag = "PLAN" if s.mode == "plan" else "BUILD"
            title_short = s.title if len(s.title) <= 24 else s.title[:23] + "…"
            item.setText(f"{title_short}\n{ts} · {turns} 輪 · {mode_tag}{todo_txt}")
            item.setToolTip(f"{s.title}\n工作目錄: {s.workspace}\n更新時間: {ts}")
            item.setSizeHint(QtCore.QSize(220, 48))
            self.list_w.addItem(item)
            if s.id == self._active_id:
                self.list_w.setCurrentItem(item)
        self.list_w.blockSignals(False)

    def _on_clicked(self, item: QListWidgetItem) -> None:
        sid = item.data(Qt.UserRole)
        if sid:
            self.session_selected.emit(str(sid))

    def _show_menu(self, pos: QtCore.QPoint) -> None:
        item = self.list_w.itemAt(pos)
        if item is None:
            return
        sid = str(item.data(Qt.UserRole))
        menu = QMenu(self)
        act_ren = menu.addAction("重新命名")
        act_del = menu.addAction("刪除對話")
        chosen = menu.exec_(self.list_w.mapToGlobal(pos))
        if chosen == act_ren:
            self.rename_requested.emit(sid)
        elif chosen == act_del:
            self.delete_requested.emit(sid)


class CommandPopup(QListWidget):
    """浮動 Slash 指令 (/new, /undo...) 與 @file 引用自動補完選單。"""
    item_chosen = pyqtSignal(str, str)  # kind('slash'/'file'), insert_value

    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self.setObjectName("cmdPopup")
        self.setWindowFlags(Qt.SubWindow)
        self.setFocusPolicy(Qt.NoFocus)
        self.itemClicked.connect(self._emit_item)
        self.hide()

    def _emit_item(self, item: QListWidgetItem) -> None:
        data = item.data(Qt.UserRole)
        if isinstance(data, tuple) and len(data) == 2:
            self.item_chosen.emit(data[0], data[1])

    def show_items(self, rows: List[Tuple[str, str, str]], anchor_widget: QWidget) -> None:
        """rows: [(kind, display_text, insert_value)]"""
        self.clear()
        if not rows:
            self.hide()
            return
        for kind, display, val in rows:
            it = QListWidgetItem(display)
            it.setData(Qt.UserRole, (kind, val))
            self.addItem(it)
        self.setCurrentRow(0)
        h = min(240, len(rows) * 32 + 12)
        w = min(560, max(360, anchor_widget.width()))
        top_left = anchor_widget.mapTo(self.parentWidget(), QtCore.QPoint(0, 0))
        self.setGeometry(top_left.x(), max(8, top_left.y() - h - 6), w, h)
        self.show()
        self.raise_()

    def move_selection(self, delta: int) -> None:
        if not self.count():
            return
        row = (self.currentRow() + delta) % self.count()
        self.setCurrentRow(row)

    def accept_current(self) -> bool:
        it = self.currentItem()
        if it is None:
            return False
        self._emit_item(it)
        return True


class ChatInputEdit(QPlainTextEdit):
    send_requested = pyqtSignal()
    escape_pressed = pyqtSignal()
    history_up_requested = pyqtSignal()

    def __init__(self):
        super().__init__()
        self.setObjectName("chatInput")
        self.setPlaceholderText("輸入任務、/new 新對話、/undo 復原、@ 引用檔案… (Enter 送出，Shift+Enter 換行)")
        self.setTabChangesFocus(False)
        self._popup: Optional[CommandPopup] = None
        self.textChanged.connect(self._autosize)
        self._autosize()

    def set_popup(self, popup: CommandPopup) -> None:
        self._popup = popup

    def _autosize(self) -> None:
        fm = QFontMetrics(self.font())
        lines = max(1, int(self.document().documentLayout().documentSize().height()))
        h = lines * fm.lineSpacing() + 2 * int(self.document().documentMargin()) + 22
        self.setFixedHeight(max(48, min(150, h)))

    def keyPressEvent(self, e: QtGui.QKeyEvent) -> None:
        popup = self._popup
        popup_on = popup is not None and popup.isVisible()
        key = e.key()
        if popup_on:
            if key == Qt.Key_Up:
                popup.move_selection(-1)
                return
            if key == Qt.Key_Down:
                popup.move_selection(1)
                return
            if key in (Qt.Key_Tab, Qt.Key_Return, Qt.Key_Enter) and not (e.modifiers() & Qt.ShiftModifier):
                if popup.accept_current():
                    return
            if key == Qt.Key_Escape:
                popup.hide()
                return
        if key == Qt.Key_Escape:
            self.escape_pressed.emit()
            return
        if key == Qt.Key_Up and not self.toPlainText() and not (e.modifiers() & Qt.ShiftModifier):
            self.history_up_requested.emit()
            return
        if key in (Qt.Key_Return, Qt.Key_Enter) and not (e.modifiers() & Qt.ShiftModifier):
            self.send_requested.emit()
            return
        super().keyPressEvent(e)


class CommandConfirmDialog(QDialog):
    def __init__(self, title: str, detail: str, allow_session: bool, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.setWindowTitle("需要你的確認")
        self.setMinimumWidth(620)
        self.decision = "deny"
        self.reason = ""
        v = QVBoxLayout(self)
        v.setSpacing(10)
        t = QLabel(f"🛡️  Agent 想要: <b>{html.escape(title)}</b>")
        t.setStyleSheet("font-size:15px;")
        v.addWidget(t)
        box = QPlainTextEdit(detail)
        box.setReadOnly(True)
        box.setMinimumHeight(130)
        box.setStyleSheet(f"font-family:{MONO_FAMILY}; font-size:13px; background:#0b0e14;")
        v.addWidget(box)
        self.reason_edit = QLineEdit()
        self.reason_edit.setPlaceholderText("(選填) 拒絕時，告訴 Agent 原因或改用的方法…")
        v.addWidget(self.reason_edit)
        row = QHBoxLayout()
        row.addStretch(1)
        deny = QPushButton("❌ 拒絕")
        deny.clicked.connect(lambda: self._finish("deny"))
        row.addWidget(deny)
        if allow_session:
            sess = QPushButton("⚡ 本次對話全部允許")
            sess.clicked.connect(lambda: self._finish("allow_session"))
            row.addWidget(sess)
        once = QPushButton("✅ 允許本次")
        once.setObjectName("primary")
        once.setDefault(True)
        once.clicked.connect(lambda: self._finish("allow_once"))
        row.addWidget(once)
        v.addLayout(row)

    def _finish(self, decision: str) -> None:
        self.decision = decision
        self.reason = self.reason_edit.text().strip()
        self.accept()

    def reject(self) -> None:  # 按 X / Esc 視為拒絕
        self.decision = "deny"
        self.reason = self.reason_edit.text().strip()
        super().reject()


class SettingsDialog(QDialog):
    def __init__(self, cfg: AppConfig, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.setWindowTitle("設定 (config.ini)")
        self.setMinimumWidth(620)
        v = QVBoxLayout(self)
        tabs = QTabWidget()
        v.addWidget(tabs)

        # --- LLM ---
        w1 = QWidget()
        f1 = QFormLayout(w1)
        self.base_url = QLineEdit(cfg.base_url)
        self.api_key = QLineEdit(cfg.api_key)
        self.api_key.setEchoMode(QLineEdit.Password)
        show = QPushButton("顯示")
        show.setCheckable(True)
        show.toggled.connect(lambda on: (self.api_key.setEchoMode(QLineEdit.Normal if on else QLineEdit.Password),
                                         show.setText("隱藏" if on else "顯示")))
        key_row = QHBoxLayout()
        key_row.addWidget(self.api_key, 1)
        key_row.addWidget(show)
        self.model = QLineEdit(cfg.model)
        self.temperature = QDoubleSpinBox()
        self.temperature.setRange(0.0, 2.0)
        self.temperature.setSingleStep(0.1)
        self.temperature.setValue(cfg.temperature)
        self.max_tokens = QSpinBox()
        self.max_tokens.setRange(0, 1_000_000)
        self.max_tokens.setSpecialValueText("0 (不傳送)")
        self.max_tokens.setValue(cfg.max_tokens)
        self.timeout = QSpinBox()
        self.timeout.setRange(5, 3600)
        self.timeout.setSuffix(" 秒")
        self.timeout.setValue(cfg.timeout)
        self.stream = QCheckBox("啟用串流輸出")
        self.stream.setChecked(cfg.stream)
        f1.addRow("Base URL", self.base_url)
        f1.addRow("API Key / Token", key_row)
        f1.addRow("Model", self.model)
        f1.addRow("Temperature", self.temperature)
        f1.addRow("Max Tokens", self.max_tokens)
        f1.addRow("Timeout", self.timeout)
        f1.addRow("", self.stream)
        tabs.addTab(w1, "LLM")

        # --- System ---
        w2 = QWidget()
        f2 = QFormLayout(w2)
        self.os_combo = QComboBox()
        self.os_combo.addItems(["windows", "linux", "auto"])
        self.os_combo.setCurrentText(cfg.os_name if cfg.os_name in ("windows", "linux", "auto") else "auto")
        self.shell_combo = QComboBox()
        self.shell_combo.addItems(["auto", "powershell", "cmd", "bash", "sh"])
        self.shell_combo.setCurrentText(cfg.shell if cfg.shell in ("auto", "powershell", "cmd", "bash", "sh") else "auto")
        self.workspace = QLineEdit(str(cfg.resolve_workspace()))
        browse = QPushButton("瀏覽…")
        browse.clicked.connect(self._browse)
        ws_row = QHBoxLayout()
        ws_row.addWidget(self.workspace, 1)
        ws_row.addWidget(browse)
        self.sessions_file = QLineEdit(cfg.sessions_file)
        f2.addRow("作業系統 (OS)", self.os_combo)
        f2.addRow("Shell", self.shell_combo)
        f2.addRow("工作目錄", ws_row)
        f2.addRow("對話儲存檔", self.sessions_file)
        tabs.addTab(w2, "系統")

        # --- Agent ---
        w3 = QWidget()
        f3 = QFormLayout(w3)
        self.mode_combo = QComboBox()
        self.mode_combo.addItems(["build", "plan"])
        self.mode_combo.setCurrentText(cfg.normalized_mode())
        self.max_iter = QSpinBox()
        self.max_iter.setRange(1, 500)
        self.max_iter.setValue(cfg.max_iterations)
        self.cmd_timeout = QSpinBox()
        self.cmd_timeout.setRange(1, 3600)
        self.cmd_timeout.setSuffix(" 秒")
        self.cmd_timeout.setValue(cfg.command_timeout)
        self.max_read = QSpinBox()
        self.max_read.setRange(1000, 2_000_000)
        self.max_read.setSingleStep(1000)
        self.max_read.setValue(cfg.max_file_read_chars)
        self.max_out = QSpinBox()
        self.max_out.setRange(1000, 2_000_000)
        self.max_out.setSingleStep(1000)
        self.max_out.setValue(cfg.max_cmd_output_chars)
        self.confirm_cmd = QCheckBox("執行指令前需要確認")
        self.confirm_cmd.setChecked(cfg.require_confirm_command)
        self.confirm_write = QCheckBox("寫入 / 編輯檔案前需要確認")
        self.confirm_write.setChecked(cfg.require_confirm_write)
        self.reflection = QCheckBox("啟用自我檢查與反省提示")
        self.reflection.setChecked(cfg.enable_reflection)
        self.extra = QPlainTextEdit(cfg.system_prompt_extra)
        self.extra.setFixedHeight(90)
        f3.addRow("預設模式", self.mode_combo)
        f3.addRow("最大步驟數", self.max_iter)
        f3.addRow("指令逾時", self.cmd_timeout)
        f3.addRow("讀檔字元上限", self.max_read)
        f3.addRow("指令輸出上限", self.max_out)
        f3.addRow("", self.confirm_cmd)
        f3.addRow("", self.confirm_write)
        f3.addRow("", self.reflection)
        f3.addRow("額外系統提示詞", self.extra)
        tabs.addTab(w3, "Agent")

        btns = QHBoxLayout()
        btns.addStretch(1)
        cancel = QPushButton("取消")
        cancel.clicked.connect(self.reject)
        ok = QPushButton("儲存並套用")
        ok.setObjectName("primary")
        ok.clicked.connect(self.accept)
        btns.addWidget(cancel)
        btns.addWidget(ok)
        v.addLayout(btns)

    def _browse(self) -> None:
        d = QFileDialog.getExistingDirectory(self, "選擇工作目錄", self.workspace.text())
        if d:
            self.workspace.setText(d)

    def apply_to(self, cfg: AppConfig) -> None:
        cfg.base_url = self.base_url.text().strip()
        cfg.api_key = self.api_key.text().strip()
        cfg.model = self.model.text().strip()
        cfg.temperature = float(self.temperature.value())
        cfg.max_tokens = int(self.max_tokens.value())
        cfg.timeout = int(self.timeout.value())
        cfg.stream = self.stream.isChecked()
        cfg.os_name = self.os_combo.currentText()
        cfg.shell = self.shell_combo.currentText()
        cfg.workspace = self.workspace.text().strip() or "."
        cfg.sessions_file = self.sessions_file.text().strip() or "sessions.json"
        cfg.default_mode = self.mode_combo.currentText()
        cfg.max_iterations = int(self.max_iter.value())
        cfg.command_timeout = int(self.cmd_timeout.value())
        cfg.max_file_read_chars = int(self.max_read.value())
        cfg.max_cmd_output_chars = int(self.max_out.value())
        cfg.require_confirm_command = self.confirm_cmd.isChecked()
        cfg.require_confirm_write = self.confirm_write.isChecked()
        cfg.enable_reflection = self.reflection.isChecked()
        cfg.system_prompt_extra = self.extra.toPlainText().strip()


class WelcomeWidget(QFrame):
    EXAMPLES = [
        "幫我分析目前工作目錄的專案結構，整理成 README.md",
        "寫一個 Python 小工具計算檔案 MD5，並實際執行測試",
        "/plan 規劃如何重構目前的專案並列出風險",
        "/help 查看所有可用的 slash 指令與快捷鍵",
    ]

    def __init__(self, on_pick: Callable[[str], None]):
        super().__init__()
        self.setObjectName("welcome")
        v = QVBoxLayout(self)
        v.setContentsMargins(24, 20, 24, 20)
        v.setSpacing(8)
        self.title = QLabel("◈  OpenCode AI Coding Agent")
        self.title.setStyleSheet("font-size:20px; font-weight:bold; color:#f1f5f9;")
        v.addWidget(self.title)
        sub = QLabel("支援多對話清單保存、/new 與 /undo (含檔案回復)、BUILD/PLAN 模式、即時串流與自我檢查。")
        sub.setStyleSheet("color:#8b95a7;")
        sub.setWordWrap(True)
        v.addWidget(sub)
        self.info = QLabel()
        self.info.setTextFormat(Qt.RichText)
        self.info.setWordWrap(True)
        self.info.setStyleSheet("color:#8b95a7; font-size:12px; margin-top:4px; margin-bottom:6px;")
        v.addWidget(self.info)
        for ex in self.EXAMPLES:
            b = QPushButton("▸  " + ex)
            b.setObjectName("chip")
            b.setCursor(Qt.PointingHandCursor)
            b.clicked.connect(lambda _=False, t=ex: on_pick(t))
            v.addWidget(b)

    def set_info(self, cfg: AppConfig, workspace: Path, mode: str = "build") -> None:
        e = lambda s: html.escape(str(s))
        is_git, branch = _detect_git_info(workspace)
        git_txt = f" &nbsp;|&nbsp; Git: <b>{e(branch or 'yes')}</b>" if is_git else ""
        self.info.setText(
            f"Model: <b>{e(cfg.model)}</b> &nbsp;|&nbsp; Mode: <b>{e(mode.upper())}</b>"
            f" &nbsp;|&nbsp; Stream: <b>{'ON' if cfg.stream else 'OFF'}</b><br>"
            f"OS: <b>{e(cfg.effective_os())}</b> &nbsp;|&nbsp; Shell: {e(cfg.shell)}{git_txt}<br>"
            f"工作目錄: {e(workspace)}"
        )


class MainWindow(QMainWindow):
    STATE_COLORS = {"idle": "#22c55e", "thinking": "#38bdf8", "tool": "#f59e0b", "waiting": "#a78bfa", "error": "#ef4444"}

    def __init__(self, cfg: AppConfig):
        super().__init__()
        self.cfg = cfg
        self.store = SessionStore(cfg.resolve_sessions_file())
        self.sessions: List[SessionData] = []
        self.current_session: Optional[SessionData] = None
        self.history: List[Dict[str, Any]] = []
        self.worker: Optional[AgentWorker] = None
        self._running = False
        self._cur_asst: Optional[AssistantMessageWidget] = None
        self._tools: Dict[str, ToolCallWidget] = {}
        self._pending_checkpoint: Optional[Dict[str, Any]] = None
        self._tok_in = 0
        self._tok_out = 0
        self._stick_bottom = True
        self._ws_file_cache: List[str] = []
        self._ws_cache_time = 0.0
        self.setWindowTitle(APP_TITLE)
        self.resize(1240, 840)
        self.setMinimumSize(820, 560)
        self._build_ui()
        self._init_sessions()
        self.refresh_header()

    # ---------- 建構 ----------
    def _build_ui(self) -> None:
        root = QWidget()
        root.setObjectName("root")
        self.setCentralWidget(root)
        outer_h = QHBoxLayout(root)
        outer_h.setContentsMargins(0, 0, 0, 0)
        outer_h.setSpacing(0)

        # Left collapsible sidebar (Saved Sessions List)
        self.sidebar = SessionSidebarWidget()
        self.sidebar.session_selected.connect(self.switch_session)
        self.sidebar.new_requested.connect(lambda: self.create_new_session())
        self.sidebar.rename_requested.connect(self.rename_session)
        self.sidebar.delete_requested.connect(self.delete_session)
        outer_h.addWidget(self.sidebar)

        # Right main panel
        right = QWidget()
        main = QVBoxLayout(right)
        main.setContentsMargins(0, 0, 0, 0)
        main.setSpacing(0)
        outer_h.addWidget(right, 1)

        # Header
        header = QFrame()
        header.setObjectName("header")
        h = QHBoxLayout(header)
        h.setContentsMargins(12, 9, 14, 9)
        h.setSpacing(8)
        self.sidebar_btn = QPushButton("☰")
        self.sidebar_btn.setToolTip("顯示 / 隱藏對話清單側邊欄")
        self.sidebar_btn.setFixedWidth(34)
        self.sidebar_btn.clicked.connect(self.toggle_sidebar)
        h.addWidget(self.sidebar_btn)
        self.dot = QLabel("●")
        h.addWidget(self.dot)
        title = QLabel("OpenCode Agent")
        title.setObjectName("title")
        h.addWidget(title)
        self.mode_btn = QPushButton("⚡ BUILD")
        self.mode_btn.setObjectName("modeBuild")
        self.mode_btn.setToolTip("點擊切換 BUILD (可讀寫/執行) 與 PLAN (唯讀規劃) 模式")
        self.mode_btn.setCursor(Qt.PointingHandCursor)
        self.mode_btn.clicked.connect(self.toggle_mode)
        h.addWidget(self.mode_btn)
        self.model_pill = QLabel()
        self.model_pill.setObjectName("pill")
        self.os_pill = QLabel()
        self.os_pill.setObjectName("pill")
        h.addWidget(self.model_pill)
        h.addWidget(self.os_pill)
        h.addStretch(1)
        self.ws_btn = QPushButton()
        self.ws_btn.clicked.connect(self.choose_workspace)
        h.addWidget(self.ws_btn)
        self.auto_cb = QCheckBox("自動允許指令")
        self.auto_cb.setToolTip("勾選後，本次執行中的指令 (及檔案寫入) 不再跳出確認視窗")
        self.auto_cb.toggled.connect(self._on_auto_toggled)
        h.addWidget(self.auto_cb)
        self.undo_btn = QPushButton("↩ 復原")
        self.undo_btn.setToolTip("復原上一輪對話與該輪修改的檔案 (/undo)")
        self.undo_btn.clicked.connect(lambda: self.undo_turn(1))
        h.addWidget(self.undo_btn)
        self.new_btn = QPushButton("＋ 新對話")
        self.new_btn.setToolTip("建立並切換到新對話 (/new)")
        self.new_btn.clicked.connect(lambda: self.create_new_session())
        h.addWidget(self.new_btn)
        self.set_btn = QPushButton("⚙️ 設定")
        self.set_btn.clicked.connect(self.open_settings)
        h.addWidget(self.set_btn)
        main.addWidget(header)

        # Chat area
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        outer = QWidget()
        outer_l = QHBoxLayout(outer)
        outer_l.setContentsMargins(8, 0, 8, 0)
        outer_l.addStretch(1)
        self.inner = QWidget()
        self.inner.setMaximumWidth(980)
        self.chat_l = QVBoxLayout(self.inner)
        self.chat_l.setContentsMargins(8, 14, 8, 14)
        self.chat_l.setSpacing(10)
        self.chat_l.addStretch(1)
        outer_l.addWidget(self.inner, 100)
        outer_l.addStretch(1)
        self.scroll.setWidget(outer)
        bar = self.scroll.verticalScrollBar()
        bar.rangeChanged.connect(self._on_range_changed)
        bar.valueChanged.connect(self._on_scroll_value)
        main.addWidget(self.scroll, 1)

        # Live Activity Bar
        act_wrap = QWidget()
        aw = QHBoxLayout(act_wrap)
        aw.setContentsMargins(16, 4, 16, 0)
        self.activity_bar = ActivityIndicatorWidget()
        aw.addWidget(self.activity_bar)
        main.addWidget(act_wrap)

        # Todo bar
        todo_wrap = QWidget()
        tw = QHBoxLayout(todo_wrap)
        tw.setContentsMargins(16, 4, 16, 0)
        self.todo_bar = TodoBarWidget()
        tw.addWidget(self.todo_bar)
        main.addWidget(todo_wrap)

        # Composer
        comp = QFrame()
        comp.setObjectName("composer")
        c = QHBoxLayout(comp)
        c.setContentsMargins(16, 10, 16, 10)
        c.setSpacing(8)
        self.attach_btn = QPushButton("＋ 檔案")
        self.attach_btn.setToolTip("選擇檔案，將其路徑插入訊息中 (也可直接輸入 @)")
        self.attach_btn.setFixedHeight(44)
        self.attach_btn.clicked.connect(self.attach_file)
        c.addWidget(self.attach_btn, 0, Qt.AlignBottom)
        self.input = ChatInputEdit()
        self.input.send_requested.connect(self.send_message)
        self.input.escape_pressed.connect(self.stop_run)
        self.input.history_up_requested.connect(self._recall_last_prompt)
        self.input.textChanged.connect(self._update_popup)
        c.addWidget(self.input, 1)
        self.send_btn = QPushButton("送出")
        self.send_btn.setObjectName("primary")
        self.send_btn.setFixedSize(84, 44)
        self.send_btn.clicked.connect(self._on_send_clicked)
        c.addWidget(self.send_btn, 0, Qt.AlignBottom)
        main.addWidget(comp)

        # Status bar
        sb = QFrame()
        sb.setObjectName("statusbar")
        s = QHBoxLayout(sb)
        s.setContentsMargins(16, 4, 16, 4)
        self.status_text = QLabel("就緒")
        self.status_text.setObjectName("statusText")
        s.addWidget(self.status_text)
        s.addStretch(1)
        self.hint_label = QLabel("/new 新對話 · /undo 復原 · /plan 規劃 · @ 引用檔案")
        self.hint_label.setStyleSheet("color:#475569; font-size:11px;")
        s.addWidget(self.hint_label)
        s.addSpacing(14)
        self.iter_label = QLabel("步驟 0/%d" % self.cfg.max_iterations)
        self.iter_label.setObjectName("statusInfo")
        self.tok_label = QLabel("Tokens: 0")
        self.tok_label.setObjectName("statusInfo")
        s.addWidget(self.iter_label)
        s.addSpacing(12)
        s.addWidget(self.tok_label)
        main.addWidget(sb)

        # Floating slash/@file autocomplete popup
        self.cmd_popup = CommandPopup(root)
        self.cmd_popup.item_chosen.connect(self._apply_popup_choice)
        self.input.set_popup(self.cmd_popup)

        self.welcome = WelcomeWidget(self._pick_example)
        self._set_dot("idle")

    # ---------- 對話清單與持久化 ----------
    def _init_sessions(self) -> None:
        loaded, active_id = self.store.load()
        self.sessions = loaded
        if not self.sessions:
            s = SessionData(workspace=str(self.cfg.resolve_workspace()), mode=self.cfg.normalized_mode())
            self.sessions.append(s)
            self.current_session = s
            self._save_sessions()
        else:
            target = next((s for s in self.sessions if s.id == active_id), None)
            if target is None:
                target = max(self.sessions, key=lambda s: s.updated_at)
            self.current_session = target
        self._load_session_into_ui(self.current_session)
        self._refresh_sidebar()

    def _save_sessions(self) -> None:
        aid = self.current_session.id if self.current_session else None
        self.store.save(self.sessions, aid)

    def _refresh_sidebar(self) -> None:
        aid = self.current_session.id if self.current_session else None
        self.sidebar.set_sessions(self.sessions, aid)
        can_undo = bool(self.current_session and self.current_session.undo_stack)
        self.undo_btn.setEnabled(can_undo and not self._running)

    def toggle_sidebar(self) -> None:
        self.sidebar.setVisible(not self.sidebar.isVisible())

    def current_mode(self) -> str:
        if self.current_session is not None:
            return "plan" if self.current_session.mode == "plan" else "build"
        return self.cfg.normalized_mode()

    def set_mode(self, mode: str, announce: bool = True) -> None:
        mode_n = "plan" if (mode or "").lower() == "plan" else "build"
        if self.current_session is not None:
            self.current_session.mode = mode_n
            self.current_session.updated_at = time.time()
            self._save_sessions()
        self._update_mode_btn()
        self.welcome.set_info(self.cfg, self.workspace(), self.current_mode())
        self._refresh_sidebar()
        if announce:
            desc = "PLAN (唯讀探索與規劃模式，禁止寫檔與執行指令)" if mode_n == "plan" else "BUILD (完整執行模式，可讀寫檔案與執行指令)"
            self._append_notice(f"已切換至 {desc}", "info")

    def toggle_mode(self) -> None:
        if self._running:
            return
        self.set_mode("plan" if self.current_mode() == "build" else "build")

    def _update_mode_btn(self) -> None:
        m = self.current_mode()
        if m == "plan":
            self.mode_btn.setText("🧭 PLAN")
            self.mode_btn.setObjectName("modePlan")
        else:
            self.mode_btn.setText("⚡ BUILD")
            self.mode_btn.setObjectName("modeBuild")
        self.mode_btn.style().unpolish(self.mode_btn)
        self.mode_btn.style().polish(self.mode_btn)

    def create_new_session(self, title: str = "") -> None:
        if self._running:
            self._append_notice("Agent 正在執行中，請先按 Esc 或停止按鈕再切換對話。", "warn")
            return
        s = SessionData(
            title=title.strip() or "新對話",
            workspace=str(self.cfg.resolve_workspace()),
            mode=self.cfg.normalized_mode(),
        )
        self.sessions.append(s)
        self.current_session = s
        self._save_sessions()
        self._load_session_into_ui(s)
        self._refresh_sidebar()
        self.refresh_header()
        self.status_text.setText("已建立新對話")
        self.input.setFocus()

    def switch_session(self, session_id: str) -> None:
        if self._running:
            self._refresh_sidebar()
            self._append_notice("Agent 正在執行中，請先停止後再切換對話。", "warn")
            return
        target = next((s for s in self.sessions if s.id == session_id), None)
        if target is None or (self.current_session and target.id == self.current_session.id):
            return
        self.current_session = target
        self._save_sessions()
        self._load_session_into_ui(target)
        self._refresh_sidebar()
        self.refresh_header()
        self.status_text.setText(f"已切換對話: {target.title}")

    def rename_session(self, session_id: str) -> None:
        target = next((s for s in self.sessions if s.id == session_id), None)
        if target is None:
            return
        new_name, ok = QInputDialog.getText(self, "重新命名對話", "輸入新的對話標題：", text=target.title)
        if ok and new_name.strip():
            target.title = new_name.strip()[:60]
            target.updated_at = time.time()
            self._save_sessions()
            self._refresh_sidebar()

    def delete_session(self, session_id: str) -> None:
        if self._running:
            return
        target = next((s for s in self.sessions if s.id == session_id), None)
        if target is None:
            return
        if target.messages:
            ans = QMessageBox.question(self, "刪除對話", f"確定要刪除「{target.title}」嗎？此動作無法復原。")
            if ans != QMessageBox.Yes:
                return
        self.sessions = [s for s in self.sessions if s.id != session_id]
        if not self.sessions:
            self.create_new_session()
            return
        if self.current_session and self.current_session.id == session_id:
            self.current_session = max(self.sessions, key=lambda s: s.updated_at)
            self._load_session_into_ui(self.current_session)
        self._save_sessions()
        self._refresh_sidebar()
        self.refresh_header()

    def _load_session_into_ui(self, s: SessionData) -> None:
        self.history = list(s.messages)
        self._tok_in = s.tok_in
        self._tok_out = s.tok_out
        self._update_tok_label()
        self.iter_label.setText(f"步驟 0/{self.cfg.max_iterations}")
        self._update_mode_btn()
        self.clear_chat(show_welcome=False)
        if s.todos:
            self.todo_bar.set_todos(list(s.todos))
        if not s.ui_events:
            self.welcome.set_info(self.cfg, self.workspace(), self.current_mode())
            self._add(self.welcome)
            self.welcome.show()
            return
        self.welcome.hide()
        for ev in s.ui_events:
            kind = ev.get("kind")
            if kind == "user":
                self._add(UserMessageWidget(str(ev.get("text") or "")))
            elif kind == "assistant":
                aw = AssistantMessageWidget()
                r = str(ev.get("reasoning") or "")
                c = str(ev.get("content") or "")
                if r:
                    aw.append_reasoning(r)
                if c:
                    aw.append_content(c)
                aw.finish()
                if not aw.is_empty():
                    self._add(aw)
                else:
                    aw.deleteLater()
            elif kind == "tool":
                tw = ToolCallWidget(str(ev.get("name") or "tool"), dict(ev.get("args") or {}))
                tw.set_result(str(ev.get("status") or "ok"), str(ev.get("summary") or ""), str(ev.get("detail") or ""))
                self._add(tw)
            elif kind == "notice":
                self._add(NoticeWidget(str(ev.get("text") or ""), str(ev.get("level") or "warn")))
        self._stick_bottom = True
        QTimer.singleShot(0, lambda: self.scroll.verticalScrollBar().setValue(self.scroll.verticalScrollBar().maximum()))

    def _append_notice(self, text: str, level: str = "warn", persist: bool = False) -> None:
        self._add(NoticeWidget(text, level))
        if persist and self.current_session is not None:
            self.current_session.ui_events.append({"kind": "notice", "text": text, "level": level})
            self._save_sessions()

    # ---------- 小工具 ----------
    def workspace(self) -> Path:
        return self.cfg.resolve_workspace()

    def _update_tok_label(self) -> None:
        if self._tok_in == 0 and self._tok_out == 0:
            self.tok_label.setText("Tokens: 0")
            return
        fmt = lambda n: f"{n / 1000:.1f}k" if n >= 1000 else str(n)
        self.tok_label.setText(f"Tokens: 輸入 {fmt(self._tok_in)} / 輸出 {fmt(self._tok_out)}")

    def refresh_header(self) -> None:
        self.model_pill.setText(f"🧠 {self.cfg.model}")
        self.os_pill.setText("🪟 Windows" if self.cfg.effective_os() == "windows" else "🐧 Linux")
        ws = self.workspace()
        is_git, branch = _detect_git_info(ws)
        ws_text = f"📁 {ws.name or str(ws)}" + (f" ({branch})" if is_git and branch else "")
        self.ws_btn.setText(ws_text)
        self.ws_btn.setToolTip(str(ws))
        self.auto_cb.blockSignals(True)
        self.auto_cb.setChecked(not self.cfg.require_confirm_command)
        self.auto_cb.blockSignals(False)
        self._update_mode_btn()
        self.iter_label.setText(f"步驟 0/{self.cfg.max_iterations}")
        self.welcome.set_info(self.cfg, ws, self.current_mode())
        self._ws_cache_time = 0.0

    def _set_dot(self, state: str) -> None:
        self.dot.setStyleSheet(f"color:{self.STATE_COLORS.get(state, '#22c55e')}; font-size:14px;")

    def _add(self, w: QWidget) -> None:
        self.chat_l.insertWidget(self.chat_l.count() - 1, w)

    def _remove(self, w: QWidget) -> None:
        self.chat_l.removeWidget(w)
        w.hide()
        w.setParent(None)
        w.deleteLater()

    def _on_range_changed(self, _mn: int, mx: int) -> None:
        if self._stick_bottom:
            QTimer.singleShot(0, lambda: self.scroll.verticalScrollBar().setValue(self.scroll.verticalScrollBar().maximum()))

    def _on_scroll_value(self, v: int) -> None:
        bar = self.scroll.verticalScrollBar()
        self._stick_bottom = v >= bar.maximum() - 40

    def _pick_example(self, text: str) -> None:
        self.input.setPlainText(text)
        self.input.setFocus()

    def _recall_last_prompt(self) -> None:
        if self.current_session is None:
            return
        for ev in reversed(self.current_session.ui_events):
            if ev.get("kind") == "user":
                self.input.setPlainText(str(ev.get("text") or ""))
                cur = self.input.textCursor()
                cur.movePosition(QTextCursor.End)
                self.input.setTextCursor(cur)
                return

    def clear_chat(self, show_welcome: bool = True) -> None:
        while self.chat_l.count() > 1:
            item = self.chat_l.takeAt(0)
            w = item.widget()
            if w is not None and w is not self.welcome:
                w.hide()
                w.setParent(None)
                w.deleteLater()
            elif w is self.welcome:
                w.setParent(None)
        self._tools.clear()
        self._cur_asst = None
        self.todo_bar.clear()
        if show_welcome:
            self.welcome.set_info(self.cfg, self.workspace(), self.current_mode())
            self._add(self.welcome)
            self.welcome.show()
        self._stick_bottom = True

    # ---------- Slash 指令 & @file 自動補完 ----------
    def _scan_workspace_files(self) -> List[str]:
        now = time.monotonic()
        if self._ws_file_cache and (now - self._ws_cache_time) < 10.0:
            return self._ws_file_cache
        ws = self.workspace()
        found: List[str] = []
        for root, dirs, files in os.walk(ws):
            dirs[:] = [d for d in dirs if d not in NOISY_DIRS]
            for f in files:
                try:
                    rel = (Path(root) / f).relative_to(ws).as_posix()
                    found.append(rel)
                    if len(found) >= 300:
                        break
                except ValueError:
                    pass
            if len(found) >= 300:
                break
        self._ws_file_cache = found
        self._ws_cache_time = now
        return found

    def _update_popup(self) -> None:
        if self._running:
            self.cmd_popup.hide()
            return
        text = self.input.toPlainText()
        if text.startswith("/") and "\n" not in text and " " not in text:
            q = text.lower()
            rows = [("slash", f"{cmd:<10}  {desc}", cmd) for cmd, desc in SLASH_COMMANDS if cmd.startswith(q)]
            self.cmd_popup.show_items(rows, self.input)
            return
        cur_pos = self.input.textCursor().position()
        before = text[:cur_pos]
        m = re.search(r"(?:^|\s)@([^\s]*)$", before)
        if m:
            q = m.group(1).lower()
            files = [f for f in self._scan_workspace_files() if q in f.lower()][:15]
            rows = [("file", f"📄  {f}", f) for f in files]
            self.cmd_popup.show_items(rows, self.input)
            return
        self.cmd_popup.hide()

    def _apply_popup_choice(self, kind: str, value: str) -> None:
        self.cmd_popup.hide()
        if kind == "slash":
            if value in ("/new", "/undo"):
                self.input.setPlainText(value + " ")
                cur = self.input.textCursor()
                cur.movePosition(QTextCursor.End)
                self.input.setTextCursor(cur)
                self.input.setFocus()
            else:
                self.input.clear()
                self._handle_slash_command(value)
        elif kind == "file":
            cur = self.input.textCursor()
            text = self.input.toPlainText()
            pos = cur.position()
            before = text[:pos]
            m = re.search(r"@([^\s]*)$", before)
            if m:
                start = pos - len(m.group(0))
                cur.setPosition(start)
                cur.setPosition(pos, QTextCursor.KeepAnchor)
                cur.insertText(f"`{value}` ")
                self.input.setTextCursor(cur)
            self.input.setFocus()

    def _handle_slash_command(self, text: str) -> bool:
        """回傳 True 表示已作為 slash 指令處理，不再送給 LLM。"""
        if text.startswith("//"):
            return False
        if not text.startswith("/"):
            return False
        parts = text.split(None, 1)
        cmd = parts[0].lower()
        arg = parts[1].strip() if len(parts) > 1 else ""
        if cmd == "/new":
            self.create_new_session(arg)
            return True
        if cmd == "/undo":
            n = 1
            if arg:
                try:
                    n = max(1, int(arg))
                except ValueError:
                    self._append_notice(f"無效的次數 {arg}，請輸入例如 /undo 或 /undo 2。", "warn")
                    return True
            self.undo_turn(n)
            return True
        if cmd == "/redo":
            self.redo_turn()
            return True
        if cmd == "/plan":
            self.set_mode("plan")
            return True
        if cmd == "/build":
            self.set_mode("build")
            return True
        if cmd == "/compact":
            self._compact_current_session()
            return True
        if cmd == "/clear":
            self.clear_current_session_messages()
            return True
        if cmd == "/help":
            help_lines = [
                "### 可用 Slash 指令",
                *[f"- `{c}` — {d}" for c, d in SLASH_COMMANDS],
                "",
                "### 快捷鍵與操作",
                "- `Enter` 送出 / `Shift+Enter` 換行",
                "- `Esc` 關閉補完選單，或中止執行中的 Agent",
                "- `@` 搜尋並引用工作區檔案",
                "- `↑` (輸入框為空時) 帶回上一則提示詞",
                "- `//文字` 開頭可用來送出以 `/` 開頭的一般訊息",
            ]
            aw = AssistantMessageWidget()
            aw.append_content("\n".join(help_lines))
            aw.finish()
            self.welcome.hide()
            self._add(aw)
            return True
        valid = ", ".join(c for c, _ in SLASH_COMMANDS)
        self._append_notice(f"未知的指令 {cmd}。可用指令: {valid} (若要送出原文請改用 //{cmd.lstrip('/')})", "warn")
        return True

    def undo_turn(self, count: int = 1) -> None:
        if self._running or self.current_session is None:
            return
        s = self.current_session
        if not s.undo_stack:
            self._append_notice("目前對話沒有可復原的紀錄。", "info")
            return
        restored_notes: List[str] = []
        skipped_notes: List[str] = []
        last_prompt = ""
        undone = 0
        for _ in range(count):
            if not s.undo_stack:
                break
            cp = s.undo_stack.pop()
            backups = dict(cp.get("file_backups") or {})
            post_files = capture_current_file_states(list(backups.keys())) if backups else {}
            redo_entry = {
                "user_text": cp.get("user_text", ""),
                "messages_after": list(s.messages),
                "ui_events_after": list(s.ui_events),
                "todos_after": list(s.todos),
                "tok_in_after": s.tok_in,
                "tok_out_after": s.tok_out,
                "file_backups_before": backups,
                "file_states_after": post_files,
                "history_len": cp.get("history_len", 0),
                "ui_events_len": cp.get("ui_events_len", 0),
                "todos_before": list(cp.get("todos_before") or []),
                "tok_in_before": int(cp.get("tok_in_before") or 0),
                "tok_out_before": int(cp.get("tok_out_before") or 0),
            }
            s.redo_stack.append(redo_entry)
            if backups:
                r_list, sk_list = restore_file_backups(backups)
                restored_notes.extend(r_list)
                skipped_notes.extend(sk_list)
            s.messages = s.messages[: int(cp.get("history_len") or 0)]
            s.ui_events = s.ui_events[: int(cp.get("ui_events_len") or 0)]
            s.todos = list(cp.get("todos_before") or [])
            s.tok_in = int(cp.get("tok_in_before") or 0)
            s.tok_out = int(cp.get("tok_out_before") or 0)
            last_prompt = str(cp.get("user_text") or "")
            undone += 1
        s.updated_at = time.time()
        self._save_sessions()
        self._load_session_into_ui(s)
        self._refresh_sidebar()
        if last_prompt:
            self.input.setPlainText(last_prompt)
            cur = self.input.textCursor()
            cur.movePosition(QTextCursor.End)
            self.input.setTextCursor(cur)
        msg = f"已復原 {undone} 輪對話"
        if restored_notes:
            msg += f"，並還原檔案: {', '.join(restored_notes[:8])}"
        if skipped_notes:
            msg += f" (略過: {', '.join(skipped_notes[:4])})"
        msg += "。可用 /redo 重做。"
        self._append_notice(msg, "info")
        self.status_text.setText(f"已復原 {undone} 輪")

    def redo_turn(self) -> None:
        if self._running or self.current_session is None:
            return
        s = self.current_session
        if not s.redo_stack:
            self._append_notice("沒有可重做的紀錄。", "info")
            return
        entry = s.redo_stack.pop()
        restored_notes: List[str] = []
        skipped_notes: List[str] = []
        post_files = dict(entry.get("file_states_after") or {})
        if post_files:
            restored_notes, skipped_notes = restore_file_backups(post_files)
        s.undo_stack.append({
            "user_text": entry.get("user_text", ""),
            "history_len": entry.get("history_len", 0),
            "ui_events_len": entry.get("ui_events_len", 0),
            "todos_before": list(entry.get("todos_before") or []),
            "tok_in_before": int(entry.get("tok_in_before") or 0),
            "tok_out_before": int(entry.get("tok_out_before") or 0),
            "file_backups": dict(entry.get("file_backups_before") or {}),
        })
        s.messages = list(entry.get("messages_after") or [])
        s.ui_events = list(entry.get("ui_events_after") or [])
        s.todos = list(entry.get("todos_after") or [])
        s.tok_in = int(entry.get("tok_in_after") or 0)
        s.tok_out = int(entry.get("tok_out_after") or 0)
        s.updated_at = time.time()
        self._save_sessions()
        self._load_session_into_ui(s)
        self._refresh_sidebar()
        msg = "已重做 1 輪對話"
        if restored_notes:
            msg += f"，並重新套用檔案: {', '.join(restored_notes[:8])}"
        if skipped_notes:
            msg += f" (略過: {', '.join(skipped_notes[:4])})"
        self._append_notice(msg, "info")
        self.status_text.setText("已重做 1 輪")

    def _compact_current_session(self) -> None:
        if self.current_session is None:
            return
        s = self.current_session
        saved = 0
        for m in s.messages[:-4]:
            if m.get("role") == "tool" and len(str(m.get("content") or "")) > 600:
                old = str(m["content"])
                new = old[:400] + "\n...[已透過 /compact 壓縮]..."
                saved += len(old) - len(new)
                m["content"] = new
        self.history = list(s.messages)
        self._save_sessions()
        self._append_notice(f"Context 壓縮完成，已節省約 {saved:,} 字元。", "info")

    def clear_current_session_messages(self) -> None:
        if self._running or self.current_session is None:
            return
        s = self.current_session
        if s.messages:
            s.undo_stack.append({
                "user_text": "",
                "history_len": 0,
                "ui_events_len": 0,
                "todos_before": list(s.todos),
                "tok_in_before": s.tok_in,
                "tok_out_before": s.tok_out,
                "file_backups": {},
            })
        s.messages = []
        s.ui_events = []
        s.todos = []
        s.tok_in = s.tok_out = 0
        s.updated_at = time.time()
        self._save_sessions()
        self._load_session_into_ui(s)
        self._refresh_sidebar()
        self.status_text.setText("已清空目前對話")

    # ---------- 使用者動作 ----------
    def new_conversation(self) -> None:
        self.create_new_session()

    def choose_workspace(self) -> None:
        if self._running:
            return
        d = QFileDialog.getExistingDirectory(self, "選擇工作目錄", str(self.workspace()))
        if d:
            self.cfg.workspace = d
            if self.current_session is not None:
                self.current_session.workspace = d
                self._save_sessions()
            try:
                save_config(self.cfg)
            except Exception as e:
                QMessageBox.warning(self, "儲存失敗", f"無法寫入 config.ini:\n{e}")
            self.refresh_header()

    def open_settings(self) -> None:
        if self._running:
            return
        dlg = SettingsDialog(self.cfg, self)
        if dlg.exec_() == QDialog.Accepted:
            old_sf = self.store.path
            dlg.apply_to(self.cfg)
            try:
                save_config(self.cfg)
            except Exception as e:
                QMessageBox.warning(self, "儲存失敗", f"無法寫入 config.ini:\n{e}")
            new_sf = self.cfg.resolve_sessions_file()
            if new_sf != old_sf:
                self.store = SessionStore(new_sf)
                self._init_sessions()
            self.refresh_header()
            self.status_text.setText("設定已儲存並套用")

    def attach_file(self) -> None:
        f, _ = QFileDialog.getOpenFileName(self, "選擇檔案", str(self.workspace()))
        if not f:
            return
        p = Path(f)
        try:
            shown = p.resolve().relative_to(self.workspace()).as_posix()
        except ValueError:
            shown = str(p)
        self.input.insertPlainText(f"`{shown}` ")
        self.input.setFocus()

    def _on_auto_toggled(self, on: bool) -> None:
        if self.worker is not None and self._running:
            self.worker.set_auto_approve(on)

    def _on_send_clicked(self) -> None:
        if self._running:
            self.stop_run()
        else:
            self.send_message()

    def stop_run(self) -> None:
        if self.worker is not None and self._running:
            self.status_text.setText("正在停止…")
            self.activity_bar.set_text("正在中止執行…")
            self.send_btn.setEnabled(False)
            self.worker.stop()

    def _set_running(self, running: bool) -> None:
        self._running = running
        for b in (self.ws_btn, self.new_btn, self.set_btn, self.mode_btn):
            b.setEnabled(not running)
        self.undo_btn.setEnabled((not running) and bool(self.current_session and self.current_session.undo_stack))
        self.send_btn.setEnabled(True)
        self.send_btn.setText("■ 停止" if running else "送出")
        self.send_btn.setObjectName("danger" if running else "primary")
        self.send_btn.style().unpolish(self.send_btn)
        self.send_btn.style().polish(self.send_btn)
        if not running:
            self.activity_bar.stop()

    # ---------- 送出與 Worker ----------
    def send_message(self) -> None:
        if self._running:
            return
        self.cmd_popup.hide()
        text = self.input.toPlainText().strip()
        if not text:
            return
        if self._handle_slash_command(text):
            if not text.startswith("/undo"):
                self.input.clear()
            return
        if text.startswith("//"):
            text = text[1:]
        key = (self.cfg.api_key or "").strip()
        if (not key or key == "sk-your-api-key-here") and "api.openai.com" in (self.cfg.base_url or ""):
            QMessageBox.information(self, "請先設定 API Key", "尚未設定有效的 API Key。\n請在「設定」中填入 Token / Base URL / Model (或直接編輯 config.ini)。")
            self.open_settings()
            return
        if self.current_session is None:
            self.create_new_session()
        s = self.current_session
        assert s is not None
        self._pending_checkpoint = {
            "user_text": text,
            "history_len": len(s.messages),
            "ui_events_len": len(s.ui_events),
            "todos_before": [dict(t) for t in s.todos],
            "tok_in_before": s.tok_in,
            "tok_out_before": s.tok_out,
            "file_backups": {},
        }
        s.redo_stack.clear()
        if s.title == "新對話" and not s.messages:
            first_line = text.splitlines()[0].strip()
            s.title = first_line[:36] + ("…" if len(first_line) > 36 else "")
        s.workspace = str(self.workspace())
        s.updated_at = time.time()
        s.ui_events.append({"kind": "user", "text": text})
        self._save_sessions()
        self._refresh_sidebar()

        self.welcome.hide()
        self._add(UserMessageWidget(text))
        self.input.clear()
        self._stick_bottom = True
        self._set_running(True)
        self.activity_bar.start(f"正在連線至 {self.cfg.model}…")
        w = AgentWorker(
            self.cfg,
            self.workspace(),
            self.history,
            text,
            self.auto_cb.isChecked(),
            mode=self.current_mode(),
            parent=self,
        )
        w.assistant_turn_started.connect(self._on_turn_started)
        w.reasoning_delta.connect(self._on_reasoning)
        w.content_delta.connect(self._on_content)
        w.assistant_turn_finished.connect(self._on_turn_finished)
        w.tool_started.connect(self._on_tool_started)
        w.tool_output_delta.connect(self._on_tool_output_delta)
        w.tool_finished.connect(self._on_tool_finished)
        w.todos_updated.connect(self._on_todos_updated)
        w.status_changed.connect(self._on_status)
        w.activity_changed.connect(self.activity_bar.set_text)
        w.iteration_changed.connect(lambda i, n: self.iter_label.setText(f"步驟 {i}/{n}"))
        w.usage_updated.connect(self._on_usage)
        w.confirm_requested.connect(self._on_confirm)
        w.turn_checkpoint_ready.connect(self._on_checkpoint_ready)
        w.error_occurred.connect(lambda m: self._append_notice(m, "error", persist=True))
        w.run_finished.connect(self._on_run_finished)
        w.finished.connect(w.deleteLater)
        self.worker = w
        w.start()

    def _on_turn_started(self) -> None:
        self._cur_asst = AssistantMessageWidget()
        self._add(self._cur_asst)

    def _on_reasoning(self, t: str) -> None:
        if self._cur_asst is not None:
            self._cur_asst.append_reasoning(t)

    def _on_content(self, t: str) -> None:
        if self._cur_asst is not None:
            self._cur_asst.append_content(t)

    def _on_turn_finished(self) -> None:
        w = self._cur_asst
        self._cur_asst = None
        if w is None:
            return
        if w.is_empty():
            self._remove(w)
        else:
            w.finish()
            if self.current_session is not None:
                self.current_session.ui_events.append({
                    "kind": "assistant",
                    "reasoning": w.reasoning,
                    "content": w.content,
                })

    def _on_tool_started(self, call_id: str, name: str, args: dict) -> None:
        tw = ToolCallWidget(name, args)
        self._tools[call_id] = tw
        self._add(tw)

    def _on_tool_output_delta(self, call_id: str, chunk: str) -> None:
        tw = self._tools.get(call_id)
        if tw is not None:
            tw.append_live_output(chunk)

    def _on_tool_finished(self, call_id: str, name: str, status: str, summary: str, detail: str) -> None:
        tw = self._tools.get(call_id)
        args = tw.args if tw is not None else {}
        if tw is not None:
            tw.set_result(status, summary, detail)
        if self.current_session is not None:
            self.current_session.ui_events.append({
                "kind": "tool",
                "name": name,
                "args": args,
                "status": status,
                "summary": summary,
                "detail": detail,
            })

    def _on_todos_updated(self, todos: list) -> None:
        self.todo_bar.set_todos(todos)
        if self.current_session is not None:
            self.current_session.todos = [dict(t) for t in todos]
            self._refresh_sidebar()

    def _on_status(self, state: str, text: str) -> None:
        self._set_dot(state)
        self.status_text.setText(text)

    def _on_usage(self, p: int, c: int, t: int) -> None:
        self._tok_in += p
        self._tok_out += c
        if self.current_session is not None:
            self.current_session.tok_in = self._tok_in
            self.current_session.tok_out = self._tok_out
        self._update_tok_label()

    def _on_checkpoint_ready(self, file_backups: dict) -> None:
        if self._pending_checkpoint is not None:
            self._pending_checkpoint["file_backups"] = dict(file_backups or {})

    def _on_confirm(self, req_id: str, title: str, detail: str, allow_session: bool) -> None:
        dlg = CommandConfirmDialog(title, detail, allow_session, self)
        dlg.exec_()
        if dlg.decision == "allow_session":
            self.auto_cb.setChecked(True)
        if self.worker is not None:
            self.worker.provide_confirm(dlg.decision, dlg.reason)

    def _on_run_finished(self, history: list, reason: str) -> None:
        self.history = history
        for tw in self._tools.values():
            tw.abort_if_pending()
        if self._cur_asst is not None:
            self._on_turn_finished()
        if self.current_session is not None:
            s = self.current_session
            s.messages = list(history)
            s.tok_in = self._tok_in
            s.tok_out = self._tok_out
            s.updated_at = time.time()
            if self._pending_checkpoint is not None:
                s.undo_stack.append(self._pending_checkpoint)
                if len(s.undo_stack) > MAX_UNDO_STACK:
                    s.undo_stack = s.undo_stack[-MAX_UNDO_STACK:]
            self._pending_checkpoint = None
            if reason == "stopped":
                self._append_notice("已由使用者停止。", "warn", persist=True)
            self._save_sessions()
        else:
            self._pending_checkpoint = None
            if reason == "stopped":
                self._append_notice("已由使用者停止。", "warn", persist=False)
        self._set_running(False)
        self._refresh_sidebar()
        self._set_dot("error" if reason == "error" else "idle")
        self.input.setFocus()

    def resizeEvent(self, e: QtGui.QResizeEvent) -> None:
        super().resizeEvent(e)
        if hasattr(self, "cmd_popup") and self.cmd_popup.isVisible():
            self._update_popup()

    def closeEvent(self, e: QtGui.QCloseEvent) -> None:
        if self.worker is not None and self._running:
            try:
                self.worker.stop()
                self.worker.wait(5000)
            except Exception:
                pass
        self._save_sessions()
        super().closeEvent(e)


def _install_excepthook() -> None:
    def hook(exc_type, exc, tb):
        msg = "".join(traceback.format_exception(exc_type, exc, tb))
        sys.stderr.write(msg)
        try:
            QMessageBox.critical(None, "未預期的錯誤", msg[-1800:])
        except Exception:
            pass
    sys.excepthook = hook


def main() -> int:
    QApplication.setAttribute(Qt.AA_EnableHighDpiScaling, True)
    QApplication.setAttribute(Qt.AA_UseHighDpiPixmaps, True)
    app = QApplication(sys.argv)
    f = QFont()
    f.setFamilies(UI_FONT_FAMILIES)
    f.setPointSize(10)
    app.setFont(f)
    app.setStyleSheet(APP_QSS)
    _install_excepthook()
    cfg = load_config(DEFAULT_CONFIG_PATH)
    win = MainWindow(cfg)
    win.show()
    return app.exec_()


if __name__ == "__main__":
    sys.exit(main())
