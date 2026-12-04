"""Local .env credential store for OKX Demo Trading (no PowerShell env setup required)."""

from __future__ import annotations

import os
import urllib.request
from pathlib import Path

ENV_PATH = Path(__file__).resolve().parent / ".env"

_DEMO_KEYS = (
    "OKX_DEMO_API_KEY",
    "OKX_DEMO_API_SECRET",
    "OKX_DEMO_API_PASSPHRASE",
    "OKX_PROXY_URL",
)


def _strip_quotes(val: str) -> str:
    s = val.strip()
    if len(s) >= 2 and ((s[0] == s[-1] == '"') or (s[0] == s[-1] == "'")):
        return s[1:-1]
    return s


def read_env_file(env_path: Path = ENV_PATH) -> dict[str, str]:
    """Parse KEY=VALUE pairs from a local .env file."""
    if not env_path.exists():
        return {}
    result: dict[str, str] = {}
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        if key:
            result[key] = _strip_quotes(val)
    return result


def load_local_env(override: bool = False, env_path: Path = ENV_PATH) -> dict[str, str]:
    """Load key/value pairs from .env into os.environ."""
    parsed = read_env_file(env_path)
    for key, val in parsed.items():
        if override or not os.environ.get(key):
            os.environ[key] = val
    return parsed


def _mask_value(val: str | None) -> str:
    if not val:
        return ""
    if len(val) <= 8:
        return "*" * len(val)
    return f"{val[:4]}****{val[-4:]}"


def resolve_proxy_url(env_path: Path = ENV_PATH) -> tuple[str, str]:
    """Resolve explicit OKX_PROXY_URL, env HTTPS_PROXY/HTTP_PROXY, or Windows Registry proxy."""
    if os.getenv("QUANT_LAB_ISOLATED_ENV") == "1":
        tenant_proxy = os.getenv("OKX_PROXY_URL", "").strip()
        return tenant_proxy, "tenant_env" if tenant_proxy else "none"
    parsed = read_env_file(env_path)
    explicit = (parsed.get("OKX_PROXY_URL") or os.getenv("OKX_PROXY_URL") or "").strip()
    if explicit:
        return explicit, "env_file" if parsed.get("OKX_PROXY_URL") else "system_env"

    sys_proxy = (
        os.getenv("HTTPS_PROXY")
        or os.getenv("https_proxy")
        or os.getenv("HTTP_PROXY")
        or os.getenv("http_proxy")
        or ""
    ).strip()
    if sys_proxy:
        return sys_proxy, "system_env"

    get_reg = getattr(urllib.request, "getproxies_registry", None)
    if callable(get_reg):
        try:
            reg = get_reg() or {}
            reg_proxy = (reg.get("https") or reg.get("http") or "").strip()
            if reg_proxy:
                return reg_proxy, "windows_registry"
        except Exception:
            pass
    return "", "none"


def get_masked_credentials(env_path: Path = ENV_PATH) -> dict:
    """Return non-sensitive credential status and masked API key preview."""
    parsed = read_env_file(env_path)
    api_key = parsed.get("OKX_DEMO_API_KEY") or os.getenv("OKX_DEMO_API_KEY") or os.getenv("OKX_API_KEY") or ""
    api_secret = (
        parsed.get("OKX_DEMO_API_SECRET")
        or os.getenv("OKX_DEMO_API_SECRET")
        or os.getenv("OKX_API_SECRET")
        or ""
    )
    passphrase = (
        parsed.get("OKX_DEMO_API_PASSPHRASE")
        or os.getenv("OKX_DEMO_API_PASSPHRASE")
        or os.getenv("OKX_API_PASSPHRASE")
        or ""
    )
    proxy_url, proxy_source = resolve_proxy_url(env_path)

    has_key = bool(api_key.strip())
    has_secret = bool(api_secret.strip())
    has_pass = bool(passphrase.strip())
    return {
        "has_api_key": has_key,
        "api_key_masked": _mask_value(api_key.strip()),
        "has_api_secret": has_secret,
        "has_passphrase": has_pass,
        "proxy_url": proxy_url,
        "proxy_source": proxy_source,
        "all_configured": has_key and has_secret and has_pass,
        "env_file_exists": env_path.exists(),
    }


def save_demo_credentials(
    api_key: str | None = None,
    api_secret: str | None = None,
    api_passphrase: str | None = None,
    proxy_url: str | None = None,
    env_path: Path = ENV_PATH,
) -> dict:
    """Persist OKX Demo credentials to .env and refresh os.environ immediately."""
    data = read_env_file(env_path)

    updates = {
        "OKX_DEMO_API_KEY": api_key,
        "OKX_DEMO_API_SECRET": api_secret,
        "OKX_DEMO_API_PASSPHRASE": api_passphrase,
    }
    for env_key, new_val in updates.items():
        if new_val is not None and new_val.strip():
            clean = new_val.strip()
            data[env_key] = clean
            os.environ[env_key] = clean

    if proxy_url is not None:
        clean_proxy = proxy_url.strip()
        if clean_proxy:
            data["OKX_PROXY_URL"] = clean_proxy
            os.environ["OKX_PROXY_URL"] = clean_proxy
        else:
            data.pop("OKX_PROXY_URL", None)
            os.environ.pop("OKX_PROXY_URL", None)

    ordered_keys = list(_DEMO_KEYS) + [k for k in data if k not in _DEMO_KEYS]
    lines = ["# Local OKX Demo Trading credentials (auto-managed, gitignored)"]
    for k in ordered_keys:
        if k in data:
            safe_val = data[k].replace("\n", "").replace("\r", "")
            lines.append(f'{k}="{safe_val}"')

    env_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return get_masked_credentials(env_path)
