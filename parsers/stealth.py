"""playwright-stealth evasions for the parsers' browser (Obscura).

The evasions are one init script
(`context.add_init_script`), a plain CDP call, so they work over `connect_over_cdp`.

All evasions run in one IIFE: one that throws takes down every evasion after it.
These throw in Obscura 0.2.7 (checked one by one) and stay off:
  navigator_permissions     - no `query` on Permissions.prototype
  navigator_user_agent_data - no NavigatorUAData property descriptor
  webgl_vendor              - no WebGLRenderingContext at all (getContext('webgl') is null)
"""

from __future__ import annotations

from typing import Any

from playwright_stealth import Stealth


def build_stealth(user_agent: str | None = None) -> Stealth:
    """Evasion set for Obscura; `user_agent` also derives the Sec-CH-UA header."""
    return Stealth(
        navigator_webdriver=True,      # navigator.webdriver -> undefined/false
        navigator_plugins=True,        # PDF Viewer & co + mimeTypes
        chrome_app=True,               # window.chrome.app
        chrome_csi=True,               # window.chrome.csi
        chrome_load_times=True,        # window.chrome.loadTimes
        chrome_runtime=False,          # window.chrome.runtime (off by default in the lib)
        navigator_permissions=False,
        navigator_user_agent_data=False,
        webgl_vendor=False,
        navigator_languages_override=("ru-RU", "ru"),
        # Obscura presents itself as Windows Chrome.
        navigator_platform_override="Win32",
        navigator_user_agent_override=user_agent,
    )


def apply_stealth(context: Any, stealth: Stealth) -> None:
    """Install the evasions on a context; they apply to documents created afterwards."""
    stealth.apply_stealth_sync(context)
