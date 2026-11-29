"""Keep application checks and media off the temporary WeChat capture proxy."""
from __future__ import annotations

import os
import urllib.request


def direct_opener(*handlers):
    """Do not inherit Windows system proxy or process proxy variables.

    Capture is a separate transport. Hundreds of checks and media connections
    must not pass through it, including connections made after a redirect.
    """
    return urllib.request.build_opener(urllib.request.ProxyHandler({}), *handlers)


def direct_process_environment():
    """Return a private FFmpeg environment without changing this process.

    FFmpeg reads proxy variables itself; urllib's transport setting has no
    effect on subprocesses. Clear case variants, including ALL_PROXY, so a
    restarted recording or nested HLS request uses the same direct route.
    """
    proxy_names = {'http_proxy', 'https_proxy', 'all_proxy', 'ftp_proxy', 'no_proxy'}
    return {key: value for key, value in os.environ.items() if key.lower() not in proxy_names}
