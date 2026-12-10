"""Configuration, state JSON I/O, and common helper utilities."""

import json
from datetime import timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Optional

# 한국 표준시 (KST, UTC+9)
KST = timezone(timedelta(hours=9))
CONFIG_FILE = Path("config.json")


def is_valid_secret(value: Optional[str]) -> bool:
    """Return True if an env secret is set and not a placeholder ('your-...')."""
    if not value:
        return False
    stripped = value.strip()
    return bool(stripped) and not stripped.startswith("your-")


def is_number(value: Any) -> bool:
    """Return True for int/float while explicitly excluding bool."""
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def load_config(path: Path = CONFIG_FILE) -> Dict[str, Any]:
    """Load JSON configuration from config.json."""
    if not path.exists():
        print(f"❌ 설정 파일을 찾을 수 없습니다: {path}")
        raise FileNotFoundError(f"설정 파일이 필요합니다: {path}")
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except json.JSONDecodeError as e:
        print(f"❌ 설정 파일 파싱 실패: {e}")
        raise


def load_json_file(path: Path, default: Any) -> Any:
    """Load a JSON file safely, returning default if missing or corrupted."""
    if not path.exists():
        return default
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception as e:
        print(f"⚠️ JSON 로드 실패 ({path}): {e}")
        return default


def save_json_file(path: Path, data: Any) -> None:
    """Write data as pretty-printed UTF-8 JSON."""
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
