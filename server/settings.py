"""Common deployment settings for independent processes."""

from pathlib import Path
import os
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
ORIGIN = os.environ.get("MNEMOS_ORIGIN", "http://127.0.0.1:8765").rstrip("/")
url = urlsplit(ORIGIN)
if (
    (url.scheme != "https" and ORIGIN != "http://127.0.0.1:8765")
    or not url.hostname
    or url.username
    or url.path
    or url.query
    or url.fragment
):
    raise ValueError("MNEMOS_ORIGIN must be an HTTPS origin or the default loopback URL")
