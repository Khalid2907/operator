"""Native macOS floating-window configuration without stealing focus from other apps.

Uses stdlib `ctypes` against `/usr/lib/libobjc.A.dylib` (no external PyObjC dependency)
to configure Qt floating overlays so they:
- Stay visible even when another app (Discord, Chrome, Safari, VS Code) is active
  (`setHidesOnDeactivate: NO`),
- Float above regular application windows (`NSStatusWindowLevel = 25`),
- Remain visible across macOS Spaces and full-screen apps
  (`NSWindowCollectionBehaviorCanJoinAllSpaces | FullScreenAuxiliary | Stationary`).
"""

from __future__ import annotations

import ctypes
import os
import sys
from typing import Any

# Cocoa NSWindow constants
_NS_STATUS_WINDOW_LEVEL = 25
_NS_COLLECTION_CAN_JOIN_ALL_SPACES = 1 << 0
_NS_COLLECTION_STATIONARY = 1 << 4
_NS_COLLECTION_FULL_SCREEN_AUXILIARY = 1 << 8


def configure_macos_floating_panel(
    widget: Any,
    *,
    click_through: bool = False,
) -> bool:
    """Configure a PySide6 widget's native NSWindow to float over all apps & full-screen Spaces."""
    if sys.platform != "darwin" or os.getenv("QT_QPA_PLATFORM") == "offscreen":
        return False
    try:
        view_ptr = int(widget.winId())
        if not view_ptr:
            return False

        objc = ctypes.cdll.LoadLibrary("/usr/lib/libobjc.A.dylib")
        sel_register = objc.sel_registerName
        sel_register.argtypes = [ctypes.c_char_p]
        sel_register.restype = ctypes.c_void_p

        msg_ptr = ctypes.CFUNCTYPE(ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)(
            ("objc_msgSend", objc)
        )
        ns_window = msg_ptr(ctypes.c_void_p(view_ptr), sel_register(b"window"))
        if not ns_window:
            return False

        msg_bool = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_bool)(
            ("objc_msgSend", objc)
        )
        msg_long = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_long)(
            ("objc_msgSend", objc)
        )
        msg_ulong = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_ulong)(
            ("objc_msgSend", objc)
        )

        # Keep visible when Discord / Chrome / Safari is focused
        msg_bool(ns_window, sel_register(b"setHidesOnDeactivate:"), False)
        # Float above regular app windows
        msg_long(ns_window, sel_register(b"setLevel:"), _NS_STATUS_WINDOW_LEVEL)
        # Float across all Spaces & over full-screen macOS windows
        behavior = (
            _NS_COLLECTION_CAN_JOIN_ALL_SPACES
            | _NS_COLLECTION_STATIONARY
            | _NS_COLLECTION_FULL_SCREEN_AUXILIARY
        )
        msg_ulong(ns_window, sel_register(b"setCollectionBehavior:"), behavior)
        if click_through:
            msg_bool(ns_window, sel_register(b"setIgnoresMouseEvents:"), True)
        return True
    except Exception:
        return False
