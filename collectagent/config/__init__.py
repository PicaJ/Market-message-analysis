import os
from pathlib import Path
import yaml

_CONFIG = None

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def load_config() -> dict:
    global _CONFIG
    if _CONFIG is not None:
        return _CONFIG
    config_path = PROJECT_ROOT / "config" / "settings.yaml"
    if config_path.exists():
        with open(config_path, "r") as f:
            _CONFIG = yaml.safe_load(f)
    else:
        _CONFIG = {}
    return _CONFIG


def get_config() -> dict:
    return load_config()
