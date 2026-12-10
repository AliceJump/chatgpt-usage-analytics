"""Configurable paths, port, and baseline cutoff for ChatGPT Usage Analytics."""

from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent
CONFIG_PATH = Path(os.environ.get("USAGE_ANALYTICS_CONFIG", str(ROOT / "config.json")))


def load_config() -> dict[str, Any]:
    if CONFIG_PATH.is_file():
        try:
            data = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
        except Exception:
            pass
    return {}


def _expand_path(raw: str) -> Path:
    expanded = os.path.expandvars(os.path.expanduser(raw.strip()))
    p = Path(expanded)
    return p if p.is_absolute() else (ROOT / p).resolve()


def get_port(default: int = 18473) -> int:
    env_p = os.environ.get("USAGE_ANALYTICS_PORT", "").strip()
    if env_p.isdigit():
        return int(env_p)
    cfg = load_config()
    if isinstance(cfg.get("port"), int) and 1 <= cfg["port"] <= 65535:
        return cfg["port"]
    return default


def get_baseline_cutoff() -> str:
    env_c = os.environ.get("USAGE_BASELINE_CUTOFF", "").strip()
    if env_c:
        return env_c
    cfg = load_config()
    cfg_c = str(cfg.get("baseline_cutoff") or "").strip()
    if cfg_c:
        return cfg_c
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def get_codex_home() -> Path:
    env_h = os.environ.get("CODEX_HOME", "").strip()
    if env_h:
        return _expand_path(env_h)
    cfg = load_config()
    cfg_h = str(cfg.get("codex_home") or "").strip()
    if cfg_h:
        return _expand_path(cfg_h)
    return Path.home() / ".codex"


def get_extra_rollout_roots() -> list[Path]:
    roots: list[Path] = []
    for x in os.environ.get("USAGE_ROLLOUT_ROOTS", "").split(os.pathsep):
        if x.strip():
            roots.append(_expand_path(x))
    cfg = load_config()
    extra = cfg.get("rollout_roots")
    if isinstance(extra, list):
        for item in extra:
            if isinstance(item, str) and item.strip():
                roots.append(_expand_path(item))
    return roots


def get_cc_switch_dir() -> Path:
    env_d = os.environ.get("CC_SWITCH_DIR", "").strip()
    if env_d:
        return _expand_path(env_d)
    cfg = load_config()
    cfg_d = str(cfg.get("cc_switch_dir") or "").strip()
    if cfg_d:
        return _expand_path(cfg_d)
    return Path.home() / ".cc-switch"


def get_codexpool_db() -> Path:
    env_p = os.environ.get("CODEXPOOL_DB", "").strip()
    if env_p:
        return _expand_path(env_p)
    cfg = load_config()
    cfg_p = str(cfg.get("codexpool_db") or "").strip()
    if cfg_p:
        return _expand_path(cfg_p)
    return Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "CodexPool" / "usage.sqlite"


def get_codex_desktop_logs_dir() -> Path:
    env_d = os.environ.get("CODEX_DESKTOP_LOGS_DIR", "").strip()
    if env_d:
        return _expand_path(env_d)
    cfg = load_config()
    cfg_d = str(cfg.get("codex_desktop_logs_dir") or "").strip()
    if cfg_d:
        return _expand_path(cfg_d)
    return Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "Codex" / "Logs"


def get_token_speed_report_js() -> Path:
    env_p = os.environ.get("CODEX_SPEED_REPORT_JS", "").strip()
    if env_p:
        return _expand_path(env_p)
    cfg = load_config()
    cfg_p = str(cfg.get("token_speed_report_js") or "").strip()
    if cfg_p:
        return _expand_path(cfg_p)
    return Path.home() / "Documents" / "Codex" / "TokenSpeedReport" / "codex-speed-data.js"
