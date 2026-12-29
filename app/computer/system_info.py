import os
import platform
import plistlib
import re
import shutil
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import requests

Runner = Callable[..., subprocess.CompletedProcess[str]]

APP_DIRS = (
    Path("/Applications"),
    Path("/Applications/Utilities"),
    Path("/System/Applications"),
    Path("/System/Applications/Utilities"),
    Path.home() / "Applications",
)

# LSApplicationCategoryType -> Rivo category
_LS_CATEGORY_MAP = {
    "developer-tools": "development",
    "graphics-design": "design",
    "photography": "design",
    "video": "media",
    "music": "media",
    "entertainment": "media",
    "productivity": "productivity",
    "business": "productivity",
    "education": "productivity",
    "reference": "productivity",
    "social-networking": "communication",
    "utilities": "system_utilities",
    "news": "media",
    "games": "media",
    "finance": "productivity",
}

_NAME_HINTS: list[tuple[str, tuple[str, ...]]] = [
    ("ai_assistants", ("chatgpt", "claude", "gemini", "copilot", "grok", "ollama", "deepseek", "openjarvis",
                       "rivo", "operator", "freefall", "openclaw", "siri", "wisper")),
    ("browsers", ("safari", "chrome", "brave", "firefox", "arc", "edge", "tor browser", "opera", "vivaldi", "orion")),
    ("development", ("xcode", "code", "cursor", "pycharm", "android studio", "terminal", "docker", "iterm", "github",
                     "antigravity", "opencode", "arduino", "utm", "virtualbox", "script editor", "wireshark", "burp")),
    ("design", ("figma", "photoshop", "illustrator", "indesign", "affinity", "blender", "lightroom", "sketch",
                "after effects", "premiere", "davinci", "capcut", "craft", "color meter", "font book")),
    ("communication", ("whatsapp", "telegram", "discord", "messages", "mail", "outlook", "slack", "zoom", "facetime",
                       "teams", "phone")),
    ("productivity", ("notion", "notes", "reminders", "calendar", "word", "excel", "powerpoint", "pages", "numbers",
                      "keynote", "google docs", "google sheets", "google slides", "freeform", "stickies", "textedit",
                      "preview", "journal", "grammarly")),
    ("file_management", ("finder", "google drive", "localsend", "download manager", "archive", "the unarchiver")),
    ("system_utilities", ("activity monitor", "disk utility", "system settings", "system information", "console",
                          "keychain", "screenshot", "time machine", "migration", "automator", "shortcuts",
                          "airport", "bluetooth", "audio midi", "colorsync", "mission control", "passwords")),
]

BROWSER_BUNDLES = {
    "com.apple.Safari": "Safari",
    "com.google.Chrome": "Google Chrome",
    "com.brave.Browser": "Brave Browser",
    "org.mozilla.firefox": "Firefox",
    "company.thebrowser.Browser": "Arc",
    "com.microsoft.edgemac": "Microsoft Edge",
    "org.torproject.torbrowser": "Tor Browser",
}

# Standard user folders discovered by default (metadata counts only; never contents)
STANDARD_USER_DIRS = ("Desktop", "Documents", "Downloads", "Pictures", "Movies", "Music")


def _default_runner(cmd: list[str], *, timeout: float = 10) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)


def _out(runner: Runner, cmd: list[str], timeout: float = 10) -> str:
    try:
        proc = runner(cmd, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return (proc.stdout or "").strip() if proc.returncode == 0 else ""


def collect_hardware_and_os(runner: Runner = _default_runner) -> dict[str, Any]:
    def sysctl(key: str) -> str:
        return _out(runner, ["sysctl", "-n", key])

    mem_bytes = int(sysctl("hw.memsize") or 0)
    sw = _out(runner, ["sw_vers"])
    sw_map = {}
    for line in sw.splitlines():
        if ":" in line:
            k, v = line.split(":", 1)
            sw_map[k.strip()] = v.strip()
    disk = shutil.disk_usage("/System/Volumes/Data" if Path("/System/Volumes/Data").exists() else "/")
    return {
        "model_identifier": sysctl("hw.model"),
        "cpu": sysctl("machdep.cpu.brand_string"),
        "architecture": platform.machine(),
        "cpu_cores_total": int(sysctl("hw.ncpu") or 0),
        "cpu_cores_performance": int(sysctl("hw.perflevel0.physicalcpu") or 0),
        "cpu_cores_efficiency": int(sysctl("hw.perflevel1.physicalcpu") or 0),
        "unified_memory_gb": round(mem_bytes / 1024**3, 1),
        "macos_version": sw_map.get("ProductVersion", platform.mac_ver()[0]),
        "macos_build": sw_map.get("BuildVersion", ""),
        "disk_total_gb": round(disk.total / 1024**3, 1),
        "disk_free_gb": round(disk.free / 1024**3, 1),
        "disk_used_percent": round(100 * disk.used / disk.total, 1) if disk.total else 0,
        "shell": os.getenv("SHELL", ""),
        "external_volumes": sorted(
            p.name for p in Path("/Volumes").iterdir() if p.is_dir() and p.name not in {"Macintosh HD", "Recovery"}
        ) if Path("/Volumes").exists() else [],
    }


def collect_resource_usage(runner: Runner = _default_runner) -> dict[str, Any]:
    load1, load5, load15 = os.getloadavg()
    vm = _out(runner, ["vm_stat"])
    page_size = 16384
    m = re.search(r"page size of (\d+) bytes", vm)
    if m:
        page_size = int(m.group(1))
    pages: dict[str, int] = {}
    for line in vm.splitlines()[1:]:
        if ":" in line:
            k, v = line.split(":", 1)
            try:
                pages[k.strip()] = int(v.strip().rstrip("."))
            except ValueError:
                continue

    def gb(key: str) -> float:
        return round(pages.get(key, 0) * page_size / 1024**3, 2)

    free_pct = ""
    mp = _out(runner, ["memory_pressure"], timeout=5)
    m2 = re.search(r"free percentage:\s*(\d+)%", mp)
    if m2:
        free_pct = f"{m2.group(1)}%"
    swap = _out(runner, ["sysctl", "-n", "vm.swapusage"])
    top = _out(runner, ["ps", "-Ao", "pcpu=,pmem=,comm=", "-r"])
    top_procs = []
    for line in top.splitlines()[:8]:
        parts = line.split(None, 2)
        if len(parts) == 3:
            top_procs.append({"cpu_percent": float(parts[0]), "mem_percent": float(parts[1]), "process": Path(parts[2]).name})
    return {
        "load_average": [round(load1, 2), round(load5, 2), round(load15, 2)],
        "memory_free_gb": gb("Pages free"),
        "memory_active_gb": gb("Pages active"),
        "memory_wired_gb": gb("Pages wired down"),
        "memory_compressed_gb": gb("Pages occupied by compressor"),
        "memory_free_percent": free_pct,
        "swap_usage": swap,
        "top_processes": top_procs,
    }


def _read_info_plist(app: Path) -> dict[str, Any]:
    plist = app / "Contents" / "Info.plist"
    try:
        with plist.open("rb") as fh:
            return plistlib.load(fh)
    except Exception:
        return {}


def categorize_app(name: str, bundle_id: str, ls_category: str) -> str:
    if bundle_id in BROWSER_BUNDLES:
        return "browsers"
    lname = name.lower()
    if "extension" in bundle_id.lower() or " for safari" in lname:
        return "productivity"
    for category, hints in _NAME_HINTS:
        if category == "browsers":
            if any(re.search(rf"\b{re.escape(h)}\b", lname) for h in hints):
                return category
        elif any(h == lname or h in lname for h in hints):
            return category
    if ls_category:
        suffix = ls_category.rsplit(".", 1)[-1]
        if suffix in _LS_CATEGORY_MAP:
            return _LS_CATEGORY_MAP[suffix]
    return "other"


def discover_applications(dirs: tuple[Path, ...] = APP_DIRS) -> list[dict[str, Any]]:
    """Enumerate installed .app bundles via Info.plist (no app is launched)."""
    seen: set[str] = set()
    apps: list[dict[str, Any]] = []
    for d in dirs:
        if not d.is_dir():
            continue
        for app in sorted(d.glob("*.app")):
            info = _read_info_plist(app)
            name = str(info.get("CFBundleDisplayName") or info.get("CFBundleName") or app.stem)
            bundle_id = str(info.get("CFBundleIdentifier", ""))
            key = bundle_id or str(app)
            if key in seen:
                continue
            seen.add(key)
            ls_cat = str(info.get("LSApplicationCategoryType", ""))
            apps.append(
                {
                    "name": app.stem,
                    "display_name": name,
                    "bundle_id": bundle_id,
                    "version": str(info.get("CFBundleShortVersionString", "")),
                    "path": str(app),
                    "category": categorize_app(app.stem, bundle_id, ls_cat),
                    "system_app": str(app).startswith("/System/"),
                    "scriptable": bool(info.get("NSAppleScriptEnabled", False)),
                }
            )
    return apps


def detect_browsers(apps: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            "name": a["name"],
            "bundle_id": a["bundle_id"],
            "version": a["version"],
            "playwright_channel": {"com.google.Chrome": "chrome", "com.microsoft.edgemac": "msedge"}.get(a["bundle_id"]),
            "chromium_based": a["bundle_id"] in {"com.google.Chrome", "com.brave.Browser", "com.microsoft.edgemac", "company.thebrowser.Browser"},
        }
        for a in apps
        if a["category"] == "browsers"
    ]


def developer_environment(runner: Runner = _default_runner, ollama_url: str = "http://localhost:11434") -> dict[str, Any]:
    """Toolchain presence and versions. Never reads credential values — only presence flags."""
    tools: dict[str, dict[str, Any]] = {}
    for name, version_cmd in {
        "python3": ["python3", "--version"],
        "git": ["git", "--version"],
        "brew": ["brew", "--version"],
        "docker": ["docker", "--version"],
        "ollama": ["ollama", "--version"],
        "node": ["node", "--version"],
        "swift": ["swift", "--version"],
        "gh": ["gh", "--version"],
        "osascript": None,
        "shortcuts": None,
        "screencapture": None,
        "mdfind": None,
        "tesseract": ["tesseract", "--version"],
        "cliclick": None,
    }.items():
        path = shutil.which(name)
        entry: dict[str, Any] = {"installed": bool(path)}
        if path:
            entry["path"] = path
            if version_cmd:
                v = _out(runner, version_cmd, timeout=15)
                entry["version"] = v.splitlines()[0][:120] if v else ""
        tools[name] = entry

    git_identity = {
        "user_name_configured": bool(_out(runner, ["git", "config", "--global", "--get", "user.name"])),
        "user_email_configured": bool(_out(runner, ["git", "config", "--global", "--get", "user.email"])),
        "github_cli_authenticated": "Logged in" in (_out(runner, ["gh", "auth", "status"], timeout=10) or ""),
    }

    models: list[dict[str, Any]] = []
    try:
        resp = requests.get(f"{ollama_url}/api/tags", timeout=3)
        resp.raise_for_status()
        for m in resp.json().get("models", []):
            models.append(
                {
                    "name": m.get("name"),
                    "size_gb": round(int(m.get("size", 0)) / 1024**3, 2),
                    "quantization": (m.get("details") or {}).get("quantization_level"),
                }
            )
    except Exception:
        pass

    return {
        "python_runtime": platform.python_version(),
        "virtualenv_active": bool(os.getenv("VIRTUAL_ENV")) or ".venv" in sys.prefix,
        "tools": tools,
        "git_identity": git_identity,
        "ollama_models": models,
    }


def user_directories(home: Path | None = None) -> list[dict[str, Any]]:
    base = home or Path.home()
    out = []
    for name in STANDARD_USER_DIRS:
        p = base / name
        if p.is_dir():
            try:
                count = sum(1 for _ in p.iterdir())
                readable = True
            except PermissionError:
                count, readable = 0, False
            out.append({"name": name, "path": str(p), "entries": count, "readable": readable})
    return out


def full_inventory(runner: Runner = _default_runner) -> dict[str, Any]:
    apps = discover_applications()
    by_cat: dict[str, list[str]] = {}
    for a in apps:
        by_cat.setdefault(a["category"], []).append(a["name"])
    return {
        "hardware_os": collect_hardware_and_os(runner),
        "resources": collect_resource_usage(runner),
        "developer_environment": developer_environment(runner),
        "applications": {"count": len(apps), "by_category": {k: sorted(v) for k, v in sorted(by_cat.items())}},
        "browsers": detect_browsers(apps),
        "user_directories": user_directories(),
    }
