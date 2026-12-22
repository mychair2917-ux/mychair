from typing import Optional
from urllib.parse import urlparse

from app.core.config import settings

_LOCAL_HOSTS = {"localhost", "127.0.0.1"}


def normalize_public_url(path: Optional[str]) -> Optional[str]:
    """
    Normalizes an asset path or URL for API responses.
    - Relative paths are prefixed with settings.BACKEND_PUBLIC_URL when configured,
      or kept root-relative (/...) if BACKEND_PUBLIC_URL is unset.
    - Legacy localhost/127.0.0.1 URLs saved in DB are rewritten to the active
      BACKEND_PUBLIC_URL (or stripped to root-relative if unset).
    - External http(s), data, and blob URLs are returned as-is.
    """
    if not path:
        return None
    if path.startswith("data:") or path.startswith("blob:"):
        return path

    base_url = (settings.BACKEND_PUBLIC_URL or "").strip().rstrip("/")
    if path.startswith("http://") or path.startswith("https://"):
        parsed = urlparse(path)
        if parsed.hostname in _LOCAL_HOSTS:
            suffix = parsed.path or "/"
            if parsed.query:
                suffix = f"{suffix}?{parsed.query}"
            return f"{base_url}{suffix}" if base_url else suffix
        return path

    relative_path = path.lstrip("/")
    return f"{base_url}/{relative_path}" if base_url else f"/{relative_path}"
