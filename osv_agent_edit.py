#!/usr/bin/env python3
"""Entry point for OSVAgentEdit — multi-EDL DuckDB project editor & OpenOSV previewer."""

from __future__ import annotations

import sys
import tkinter as tk

try:
    from tkinterdnd2 import TkinterDnD
except ImportError:
    TkinterDnD = None  # type: ignore[assignment]

from app_ui import OSVAgentEditApp


def main() -> int:
    initial_path = sys.argv[1] if len(sys.argv) > 1 else None
    root = TkinterDnD.Tk() if TkinterDnD is not None else tk.Tk()
    OSVAgentEditApp(root, initial_path=initial_path)
    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
