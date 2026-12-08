import json
import os
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent


def _boolean(name, default):
    raw = os.environ.get(name)
    if raw is None:
        return default
    normalized = raw.strip().lower()
    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off"}:
        return False
    raise ValueError(f"{name} must be a boolean value")


def _list(name, default, separator):
    raw = os.environ.get(name)
    if raw is None:
        return default
    return [part.strip() for part in raw.split(separator) if part.strip()]


def settings():
    config = json.loads((ROOT / "settings.json").read_text(encoding="utf-8-sig"))
    config["host"] = os.environ.get("MATERIAL_HOST", config.get("host", "127.0.0.1"))
    config["port"] = int(os.environ.get("MATERIAL_PORT", config.get("port", 8767)))
    config["local_no_auth"] = _boolean(
        "MATERIAL_LOCAL_NO_AUTH", config.get("local_no_auth", True)
    )
    config["trusted_lan_no_auth"] = _boolean(
        "MATERIAL_TRUSTED_LAN_NO_AUTH", config.get("trusted_lan_no_auth", False)
    )
    config["secure_cookie"] = _boolean(
        "MATERIAL_SECURE_COOKIE", config.get("secure_cookie", False)
    )
    config["allowed_hosts"] = _list(
        "MATERIAL_ALLOWED_HOSTS", config.get("allowed_hosts", ["127.0.0.1", "localhost"]), ","
    )
    config["source_roots"] = _list(
        "MATERIAL_SOURCE_ROOTS", config.get("source_roots", []), ";"
    )
    config["backup_destination"] = os.environ.get(
        "MATERIAL_BACKUP_DESTINATION", config.get("backup_destination", "")
    )
    config["data"] = Path(os.environ.get("MATERIAL_DATA", str(ROOT / "data"))).resolve()
    config["engine"] = Path(
        os.environ.get("MATERIAL_ENGINE", config.get("engine", str(ROOT)))
    ).resolve()
    config["engine_python"] = config["engine"] / "runtime" / "Scripts" / "python.exe"
    return config
