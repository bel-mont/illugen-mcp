"""Headless-style control of the real IlluGen application, with no mouse, focus or visible window.

How it works (each point verified against IlluGen 1.2.1; 2.1.2 notes inline):
- Every job runs a private copy: a hard link of IlluGen.exe in <state>/runtime/<job>/ with junctions to the
  resource folders and a copy of config.ini. IlluGen resolves config.ini, the recovery file and resources
  relative to its exe, so a GUI IlluGen the user has open is never affected (only logs/GL cache in HOME
  are shared). The folder is deleted afterwards (junctions are unlinked first, never followed).
- IlluGen opens the first argv entry that ends in ".illugen" and doesn't start with "-", but only when
  no recovery file exists next to the exe; the private folder starts without one.
- The app is started with SW_HIDE, then turned into a "ghost" window: layered with alpha 0, click-through,
  never activated, no taskbar entry. It stays invisible to the user but is still composited, so
  PrintWindow can take screenshots.
- Commands are sent with PostMessage(WM_KEYDOWN/WM_KEYUP) straight to the SDL window. Focus and cursor
  are not needed. The private config.ini gets its own [Shortcuts] bindings for the commands used here
  (ENGINE_SHORTCUTS): 2.1.2 has no working default for export-all, and the user's bindings may differ.
- The private config.ini also gets the running IlluGen's version ([General] version). Otherwise 2.x opens
  its "Release Notes" window on startup, which swallows every shortcut (Escape does not close it). The
  version comes from the release notes embedded in the exe; if the log reports another one, the job
  restarts once with that version.
- Progress comes from IlluGen's log (%LOCALAPPDATA%/JangaFX/illugen/logs/YYYY-MM-DD.log):
  "project.odin ... load project", "icons.odin ... Total icons" (UI ready),
  "export.odin:<line>] Write:" (one per exported item; line 243 in 1.2.1, 431 in 2.1.2),
  "main.odin ... Version: x.y.z", "main.odin ... Exiting".
- UI-only modals ("Issues when loading project", "Export Failed") are detected on the screenshot by their
  purple primary button and the red/yellow icon left of it (find_dialog). 1.2.1 centred them; 2.1.2 places
  them off-centre and scales them with the content scale, so no fixed position is assumed. A modal
  swallows every shortcut (save, export, force-quit), so waits check for one and fail fast.
"""
from __future__ import annotations

import ctypes
import datetime as _dt
import functools
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from ctypes import wintypes
from pathlib import Path

from .paths import DEFAULT_EXE, STATE_DIR

LOG_DIR = Path(os.environ.get("LOCALAPPDATA", "")) / "JangaFX" / "illugen" / "logs"

# Bindings written into every private config.ini (IlluGen 1.2.1's defaults). Also the fallback of
# read_shortcuts when config.ini can't be read.
DEFAULT_SHORTCUTS = {"export-all": "F9", "project-save": "Ctrl+S", "force-quit": "F8"}
ENGINE_SHORTCUTS = DEFAULT_SHORTCUTS
EXPORT_WRITE = re.compile(r"/export\.odin:\d+\] Write:")
LOGGED_VERSION = re.compile(r"main\.odin:\d+\] Version: (\S+)")

if sys.platform == "win32":  # project editing stays importable elsewhere; the engine needs Windows
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)

    WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user32.EnumWindows.argtypes = [WNDENUMPROC, wintypes.LPARAM]
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.MapVirtualKeyW.argtypes = [wintypes.UINT, wintypes.UINT]
    user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.SetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_long]
    user32.SetLayeredWindowAttributes.argtypes = [wintypes.HWND, wintypes.COLORREF, ctypes.c_ubyte, wintypes.DWORD]
    user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.UINT]
    user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    user32.PrintWindow.argtypes = [wintypes.HWND, wintypes.HDC, wintypes.UINT]
    user32.GetDC.argtypes = [wintypes.HWND]
    user32.GetDC.restype = wintypes.HDC
    user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
    gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
    gdi32.CreateCompatibleDC.restype = wintypes.HDC
    gdi32.CreateCompatibleBitmap.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int]
    gdi32.CreateCompatibleBitmap.restype = wintypes.HBITMAP
    gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
    gdi32.SelectObject.restype = wintypes.HGDIOBJ
    gdi32.GetDIBits.argtypes = [wintypes.HDC, wintypes.HBITMAP, wintypes.UINT, wintypes.UINT, ctypes.c_void_p, ctypes.c_void_p, wintypes.UINT]
    gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
    gdi32.DeleteDC.argtypes = [wintypes.HDC]

WM_KEYDOWN, WM_KEYUP = 0x0100, 0x0101
GWL_EXSTYLE = -20
WS_EX_LAYERED, WS_EX_TRANSPARENT, WS_EX_TOOLWINDOW, WS_EX_NOACTIVATE = 0x80000, 0x20, 0x80, 0x08000000
SW_HIDE, SW_SHOWNOACTIVATE = 0, 4
SWP_NOMOVE, SWP_NOZORDER, SWP_NOACTIVATE = 0x2, 0x4, 0x10
PW_RENDERFULLCONTENT = 2

VK_NAMES = {
    "ctrl": 0x11, "shift": 0x10, "alt": 0x12, "return": 0x0D, "enter": 0x0D, "escape": 0x1B, "space": 0x20,
    "tab": 0x09, "backspace": 0x08, "delete": 0x2E, "insert": 0x2D, "home": 0x24, "end": 0x23,
    "left": 0x25, "up": 0x26, "right": 0x27, "down": 0x28, ",": 0xBC, ".": 0xBE, "-": 0xBD, "=": 0xBB,
    "[": 0xDB, "]": 0xDD, "`": 0xC0, "keypad_add": 0x6B, "keypad_subtract": 0x6D,
}
VK_NAMES.update({f"f{i}": 0x6F + i for i in range(1, 25)})
VK_NAMES.update({f"keypad_{i}": 0x60 + i for i in range(10)})


class IlluGenError(RuntimeError):
    """Engine-side failure (IlluGen missing, did not start, timed out...)."""

    HINT = ("\nIf this persists, check the IlluGen log in %LOCALAPPDATA%\\JangaFX\\illugen\\logs and report it at "
            "https://github.com/dokaNc/illugen-mcp/issues")

    def __init__(self, *args, png=None) -> None:
        super().__init__(*args)
        self.png = png  # PIL image of the IlluGen window when the error happened, if any

    def __str__(self) -> str:
        return super().__str__() + self.HINT


class IlluGenExited(IlluGenError):
    """The IlluGen process ended on its own (crash) while a job was waiting on it."""


class ExportFailed(IlluGenError):
    HINT = ""  # usually a graph problem (shown in the screenshot), not an MCP defect


def _png(img) -> bytes:
    import io

    out = io.BytesIO()
    img.save(out, "PNG")
    return out.getvalue()


def parse_key_combo(combo: str) -> list[int]:
    """'Ctrl+Shift+S' -> [VK_CONTROL, VK_SHIFT, 'S']. Handles keys that are themselves '+'-free names."""
    vks = []
    for part in combo.split("+"):
        p = part.strip().lower()
        if p in VK_NAMES:
            vks.append(VK_NAMES[p])
        elif len(p) == 1 and p.isalnum():
            vks.append(ord(p.upper()))
        else:
            raise IlluGenError(f"unsupported key name {part!r} in shortcut {combo!r}")
    return vks


def read_shortcuts(config_path: Path) -> dict[str, str]:
    """command -> key combo, from config.ini [Shortcuts] (lines are 'Key+Combo = command')."""
    result = dict(DEFAULT_SHORTCUTS)
    try:
        text = config_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return result
    in_section, bound = False, {}
    for line in text.splitlines():
        s = line.strip()
        if s.startswith("["):
            in_section = s == "[Shortcuts]"
            continue
        if in_section and " = " in s:
            key, cmd = s.split(" = ", 1)
            bound.setdefault(cmd.strip(), key.strip())
    if bound:
        result = {**{k: v for k, v in DEFAULT_SHORTCUTS.items() if k not in bound}, **bound}
    return result


class LogTail:
    """Reads IlluGen's daily log from a byte offset, following the midnight rollover.

    IlluGen names the file after the UTC date, which differs from the local date around midnight
    (e.g. 00:00-02:00 in UTC+2), so both candidate names are followed."""

    def __init__(self) -> None:
        self.offsets: dict[Path, int] = {p: (p.stat().st_size if p.exists() else 0) for p in self._today()}
        self.lines: list[str] = []

    @staticmethod
    def _today() -> list[Path]:
        days = dict.fromkeys((_dt.datetime.now(_dt.timezone.utc).date(), _dt.date.today()))
        return [LOG_DIR / f"{d:%Y-%m-%d}.log" for d in days]

    def poll(self) -> list[str]:
        for p in self._today():
            self.offsets.setdefault(p, 0)  # rollover: a new day's file is read from its start
        new: list[str] = []
        for p, offset in self.offsets.items():
            if not p.exists():
                continue
            with open(p, "rb") as f:
                f.seek(offset)
                chunk = f.read()
            cut = chunk.rfind(b"\n") + 1  # keep incomplete last line for next poll
            if cut:
                self.offsets[p] = offset + cut
                new += chunk[:cut].decode("utf-8", errors="replace").splitlines()
        self.lines += new
        return new

    def count(self, needle: str) -> int:
        self.poll()
        return sum(needle in ln for ln in self.lines)

    def count_re(self, pattern: re.Pattern) -> int:
        self.poll()
        return sum(bool(pattern.search(ln)) for ln in self.lines)

    def version(self) -> str | None:
        """IlluGen version reported by the instance whose start this tail has seen."""
        self.poll()
        found = [m.group(1) for ln in self.lines if (m := LOGGED_VERSION.search(ln))]
        return found[-1] if found else None

    def wait_for(self, needle: str, timeout: float, alive=None, min_count: int = 1) -> bool:
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if self.count(needle) >= min_count:
                return True
            if alive is not None and not alive():
                return False
            time.sleep(0.25)
        return False

    def issues(self) -> list[str]:
        self.poll()
        keep = ("serialization", "project.odin", "export.odin", "FATAL", "Fatal", "panic")
        return [ln for ln in self.lines if ("ERROR" in ln or "WARN" in ln) and any(k in ln for k in keep)]


def _is_purple(p) -> bool:
    r, g, b = p[:3]
    return abs(r - 119) < 30 and abs(g - 107) < 30 and abs(b - 247) < 30


def find_dialog(img, step: int = 3) -> str | None:
    """Finds an IlluGen modal anywhere in a screenshot, independent of UI scale and position.

    Every IlluGen modal (Export Failed, Issues when loading project, Recovery...) has one bright purple
    primary button (~(119,107,247)), a solid rectangle. Its icon (red circle = error, yellow triangle =
    warning) sits left of and above the button. 1.2.1 centred the dialog; 2.1.2 places it off-centre and
    scales it with the content scale (e.g. 1.25), so nothing here assumes a position or size."""
    small = img.reduce(step) if step > 1 else img
    w, h = small.size
    px = small.load()
    seen: set[tuple[int, int]] = set()
    best = None  # (count, x0, y0, x1, y1)
    for y in range(h):
        for x in range(w):
            if (x, y) in seen or not _is_purple(px[x, y]):
                continue
            stack, n, x0, y0, x1, y1 = [(x, y)], 0, x, y, x, y
            seen.add((x, y))
            while stack:  # flood fill one purple blob
                cx, cy = stack.pop()
                n += 1
                x0, y0, x1, y1 = min(x0, cx), min(y0, cy), max(x1, cx), max(y1, cy)
                for nx, ny in ((cx + 1, cy), (cx - 1, cy), (cx, cy + 1), (cx, cy - 1)):
                    if 0 <= nx < w and 0 <= ny < h and (nx, ny) not in seen and _is_purple(px[nx, ny]):
                        seen.add((nx, ny))
                        stack.append((nx, ny))
            bw, bh = x1 - x0 + 1, y1 - y0 + 1
            # a button: wide, not tall, solid (>= 70% filled), at least ~75x20 real pixels
            if bw * step >= 75 and 15 <= bh * step <= 90 and bw > 1.8 * bh and n >= 0.7 * bw * bh:
                if best is None or n > best[0]:
                    best = (n, x0, y0, x1, y1)
    if best is None:
        return None
    _, x0, y0, x1, y1 = best
    bw, bh = x1 - x0 + 1, y1 - y0 + 1
    red = yellow = 0
    for y in range(max(0, int(y0 - 4.5 * bh)), y0):
        for x in range(max(0, int(x0 - 3.2 * bw)), x0):
            r, g, b = px[x, y][:3]
            if r > 220 and g < 120 and b < 120:
                red += 1
            elif r > 220 and 150 < g < 225 and b < 110:
                yellow += 1
    icon = max(8, bh * bh // 4)  # the icon is about 2 button heights wide
    if red >= icon:
        return "error"
    if yellow >= icon:
        return "warning"
    return "modal"


def _illugen_pids() -> list[int]:
    out = subprocess.run(["tasklist", "/FI", "IMAGENAME eq IlluGen.exe", "/FO", "CSV", "/NH"],
                         capture_output=True, text=True, creationflags=0x08000000).stdout
    pids = []
    for line in out.splitlines():
        parts = [p.strip('"') for p in line.split('","')]
        if len(parts) > 1 and parts[0].lower().startswith("illugen") and parts[1].isdigit():
            pids.append(int(parts[1]))
    return pids


def _find_window(pid: int) -> int | None:
    found: list[int] = []

    def cb(hwnd, _):
        p = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(p))
        if p.value == pid:
            buf = ctypes.create_unicode_buffer(64)
            user32.GetClassNameW(hwnd, buf, 64)
            rect = wintypes.RECT()
            user32.GetWindowRect(hwnd, ctypes.byref(rect))
            # 2.1.2 first creates a tiny (8x8) helper SDL window that it destroys again: skip it
            if buf.value == "SDL_app" and rect.right - rect.left >= 100:
                found.append(hwnd)
                return False
        return True

    user32.EnumWindows(WNDENUMPROC(cb), 0)
    return found[0] if found else None


RESOURCE_DIRS = ("hdri", "textures", "presets_1_0_0", "presets_2_0_0", "node_presets")


def _is_junction(p: Path) -> bool:
    try:
        return bool(os.lstat(p).st_file_attributes & 0x400)  # FILE_ATTRIBUTE_REPARSE_POINT
    except OSError:
        return False


def _remove_runtime(d: Path) -> None:
    """Deletes a private runtime dir. Junctions are unlinked first (os.rmdir removes the link only), so
    the real install folders they point to can never be touched."""
    if _is_junction(d):
        return
    for entry in os.scandir(d):
        if entry.is_dir(follow_symlinks=False) or _is_junction(Path(entry.path)):
            if _is_junction(Path(entry.path)):
                try:
                    os.rmdir(entry.path)
                except OSError:
                    return  # keep the dir rather than risk recursing into the install
    if any(_is_junction(Path(e.path)) for e in os.scandir(d)):
        return
    shutil.rmtree(d, ignore_errors=True)


def exe_version(exe: Path) -> str | None:
    """Version of an IlluGen exe, from the release notes it embeds ("#release_notes_body", then "# x.y.z",
    newest first). None when not found (e.g. 1.x builds)."""
    st = exe.stat()
    return _exe_version(str(exe), st.st_size, st.st_mtime_ns)


@functools.lru_cache(maxsize=4)
def _exe_version(path: str, _size: int, _mtime: int) -> str | None:
    data = Path(path).read_bytes()
    i = data.find(b"#release_notes_body")
    m = re.search(rb"# (\d+\.\d+\.\d+)", data[i:i + 256]) if i >= 0 else None
    return m.group(1).decode() if m else None


def prepare_config(text: str, version: str | None, bindings: dict[str, str]) -> str:
    """The user's config.ini text for a private runtime: [General] version set to `version` (if given), and
    `bindings` (command -> key) as the only [Shortcuts] lines for those commands and keys."""
    lines = text.splitlines()

    def section(name: str) -> tuple[int, int]:
        head = next((i for i, ln in enumerate(lines) if ln.strip() == f"[{name}]"), None)
        if head is None:
            lines.extend(["", f"[{name}]"] if lines else [f"[{name}]"])
            head = len(lines) - 1
        end = next((i for i in range(head + 1, len(lines)) if lines[i].strip().startswith("[")), len(lines))
        return head, end

    if version:
        head, end = section("General")
        at = next((i for i in range(head + 1, end) if re.match(r"\s*version\s*=", lines[i])), None)
        if at is None:
            lines.insert(head + 1, f"version = {version}")
        else:
            lines[at] = f"version = {version}"
    head, end = section("Shortcuts")
    keys = {k.lower() for k in bindings.values()}
    kept = [ln for ln in lines[head + 1:end]
            if not (" = " in ln and (ln.split(" = ", 1)[0].strip().lower() in keys
                                     or ln.split(" = ", 1)[1].strip() in bindings))]
    lines[head + 1:end] = [f"{key} = {cmd}" for cmd, key in bindings.items()] + kept
    return "\n".join(lines) + "\n"


def _write_runtime_config(d: Path, install: Path, version: str | None) -> None:
    src = install / "config.ini"
    if src.exists():  # user's preferences, plus our version and bindings
        text = src.read_text(encoding="utf-8", errors="replace")
        (d / "config.ini").write_text(prepare_config(text, version, ENGINE_SHORTCUTS), encoding="utf-8")


def _make_runtime(install: Path) -> Path:
    """Private IlluGen 'install' for one job. IlluGen resolves config.ini, the recovery file and resources
    relative to its exe, so a hard link of IlluGen.exe in its own folder runs
    fully isolated from a GUI IlluGen the user may have open. Only HOME (logs, GL cache) stays shared."""
    root = STATE_DIR / "runtime"
    root.mkdir(parents=True, exist_ok=True)
    for old in root.iterdir():  # leftovers of jobs that died: only our own "<pid>_<hex>" dirs, never links
        if (re.fullmatch(r"\d+_[0-9a-f]+", old.name) and not os.path.islink(old) and not _is_junction(old)
                and old.is_dir() and time.time() - old.stat().st_mtime > 3600):
            _remove_runtime(old)
    d = root / f"{os.getpid()}_{time.time_ns():x}"
    d.mkdir()
    try:
        os.link(install / "IlluGen.exe", d / "IlluGen.exe")
    except OSError:
        shutil.copy2(install / "IlluGen.exe", d / "IlluGen.exe")
    import _winapi

    for sub in RESOURCE_DIRS:
        if (install / sub).is_dir():
            _winapi.CreateJunction(str(install / sub), str(d / sub))
    _write_runtime_config(d, install, exe_version(install / "IlluGen.exe"))
    return d


class _JobLock:
    """Serializes engine jobs across processes (several MCP clients may run this server)."""

    def __init__(self, timeout: float = 360):
        self.timeout = timeout
        self.f = None

    def __enter__(self):
        import msvcrt

        STATE_DIR.mkdir(parents=True, exist_ok=True)
        self.f = open(STATE_DIR / "job.lock", "a+b")
        end = time.monotonic() + self.timeout
        while True:
            try:
                self.f.seek(0)
                msvcrt.locking(self.f.fileno(), msvcrt.LK_NBLCK, 1)
                return self
            except OSError:
                if time.monotonic() > end:
                    self.f.close()
                    raise IlluGenError("another IlluGen job is still running") from None
                time.sleep(0.5)

    def __exit__(self, *exc):
        import msvcrt

        try:
            self.f.seek(0)
            msvcrt.locking(self.f.fileno(), msvcrt.LK_UNLCK, 1)
        finally:
            self.f.close()


class IlluGenSession:
    """One managed, invisible IlluGen instance with one project loaded, in a private runtime folder."""

    _lock = threading.Lock()

    def __init__(self, project: Path, exe: Path = DEFAULT_EXE, width: int = 1600, height: int = 900):
        self.project = Path(project).resolve()
        self.install = Path(exe).parent
        self.runtime: Path | None = None
        self.size = (width, height)
        self.proc: subprocess.Popen | None = None
        self.hwnd: int | None = None
        self.log: LogTail | None = None
        self.shortcuts = dict(ENGINE_SHORTCUTS)  # written into the private config.ini
        self.notes: list[str] = []
        self.load_issue_png: bytes | None = None
        self.failure_png: bytes | None = None
        self._job: _JobLock | None = None

    # ---- lifecycle ----
    def __enter__(self) -> IlluGenSession:
        if not IlluGenSession._lock.acquire(timeout=360):
            raise IlluGenError("another IlluGen job is still running")
        try:
            self._job = _JobLock().__enter__()
            self.start()
        except BaseException:
            self.__exit__()
            raise
        return self

    def __exit__(self, *exc) -> None:
        try:
            self.stop()
        finally:
            if self._job:
                self._job.__exit__()
                self._job = None
            IlluGenSession._lock.release()

    def alive(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def start(self, timeout: float = 60) -> None:
        if not (self.install / "IlluGen.exe").exists():
            raise IlluGenError(f"IlluGen not found in {self.install} (set ILLUGEN_EXE)")
        if not self.project.exists():
            raise IlluGenError(f"project not found: {self.project}")
        if self.project.suffix.lower() != ".illugen":
            raise IlluGenError("IlluGen only opens files ending in .illugen from the command line")
        self.runtime = _make_runtime(self.install)
        written = exe_version(self.install / "IlluGen.exe")
        for attempt in (1, 2):
            self.log = LogTail()
            si = subprocess.STARTUPINFO()
            si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            si.wShowWindow = SW_HIDE
            self.proc = subprocess.Popen([str(self.runtime / "IlluGen.exe"), "--nosplash", str(self.project)],
                                         cwd=str(self.runtime), startupinfo=si)
            self.hwnd = None
            end = time.monotonic() + timeout
            while self.log.count("Total icons") == 0:
                # make the window invisible as soon as it exists (IlluGen shows and enlarges it itself
                # while starting). It is not resized yet: a modal opened at load (2.1.2) is centred on the
                # window size of that moment and not moved by a later resize, which could push its button
                # out of the window and out of sight. The resize happens once load dialogs are handled.
                if self.hwnd is None and (h := _find_window(self.proc.pid)):
                    self.hwnd = h
                    self._ghost(resize=False)
                if not self.alive() or time.monotonic() > end:
                    cls = IlluGenError if self.alive() else IlluGenExited
                    raise cls("IlluGen did not finish starting:\n" + "\n".join(self.log.lines[-15:]))
                time.sleep(0.05)
            running = self.log.version()
            if attempt == 2 or running is None or running == written:
                break
            # config.ini names another version: IlluGen shows its Release Notes window, which swallows
            # shortcuts. Restart once with the version the log reports.
            self._kill()
            for f in self.runtime.glob("*.illugen-recover"):  # a recovery file stops argv project loading
                f.unlink()
            _write_runtime_config(self.runtime, self.install, running)
            written = running
        if self.log.count("load project") == 0:
            raise IlluGenError("IlluGen started but did not load the project")
        end = time.monotonic() + 10
        while self.hwnd is None and time.monotonic() < end:
            self.hwnd = _find_window(self.proc.pid)
            time.sleep(0.2)
        if self.hwnd is None:
            raise IlluGenError("IlluGen window not found")
        self._ghost(resize=False)  # again: IlluGen may have replaced or re-styled its window while starting
        # "Issues when loading project" (unknown node types...) is UI-only, never logged, and may take a
        # moment to appear: watch for it briefly and keep its picture
        end = time.monotonic() + 3.0
        while time.monotonic() < end:
            time.sleep(0.5)
            img = self.capture()
            if self.dialog(img):
                self.load_issue_png = _png(img)
                self.notes.append("IlluGen reported issues while loading the project (see screenshot)")
                self.dismiss_dialog()
                break
        self._ghost()  # now at the requested size (screenshots, layout)
        time.sleep(0.5)

    def dismiss_dialog(self, tries: int = 3) -> None:
        """Closes an open modal with Return (its primary button). Raises if it stays open: every
        shortcut would be swallowed, so waiting any longer is pointless."""
        for _ in range(tries):
            if not self.dialog():
                time.sleep(0.8)  # let a closing dialog finish: it can still swallow the next key
                return
            self.key("Return")
            time.sleep(0.6)
        if self.dialog():
            self.failure_png = self.screenshot_png()
            raise IlluGenError("an IlluGen dialog stays open and blocks all commands (see screenshot)")

    def _ghost(self, resize: bool = True) -> None:
        h = self.hwnd
        ex = user32.GetWindowLongW(h, GWL_EXSTYLE)
        user32.SetWindowLongW(h, GWL_EXSTYLE, ex | WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE)
        user32.SetLayeredWindowAttributes(h, 0, 0, 2)  # LWA_ALPHA, fully transparent
        user32.ShowWindow(h, SW_SHOWNOACTIVATE)
        if resize:
            user32.SetWindowPos(h, None, 0, 0, self.size[0], self.size[1], SWP_NOMOVE | SWP_NOZORDER | SWP_NOACTIVATE)

    def stop(self, timeout: float = 15) -> None:
        if self.alive() and self.hwnd:
            try:
                for _ in range(3):  # a modal dialog swallows shortcuts
                    if not self.dialog():
                        break
                    self.key("Return")
                    time.sleep(0.5)
                self.command("force-quit")
                self.proc.wait(timeout)
            except Exception:
                pass
        if self.alive():
            self._kill()
            self.notes.append("IlluGen did not quit cleanly and was terminated")
        self.proc = None
        if self.runtime is not None:
            time.sleep(0.5)
            _remove_runtime(self.runtime)  # private config.ini / recovery file go with it
            self.runtime = None

    def _kill(self) -> None:
        """Terminates this session's own IlluGen process tree (never another instance)."""
        subprocess.run(["taskkill", "/PID", str(self.proc.pid), "/T", "/F"], capture_output=True,
                       creationflags=0x08000000)
        try:
            self.proc.wait(10)
        except Exception:
            pass

    # ---- input ----
    def key(self, combo: str) -> None:
        vks = parse_key_combo(combo)
        for vk in vks:
            sc = user32.MapVirtualKeyW(vk, 0)
            user32.PostMessageW(self.hwnd, WM_KEYDOWN, vk, 1 | (sc << 16))
            time.sleep(0.04)
        for vk in reversed(vks):
            sc = user32.MapVirtualKeyW(vk, 0)
            user32.PostMessageW(self.hwnd, WM_KEYUP, vk, 1 | (sc << 16) | 0xC0000000)
            time.sleep(0.04)

    def command(self, name: str) -> None:
        combo = self.shortcuts.get(name)
        if not combo:
            raise IlluGenError(f"command {name!r} has no keyboard shortcut in config.ini [Shortcuts]")
        self.key(combo)

    # ---- operations ----
    def save(self, timeout: float = 20) -> None:
        """Saves the project (a sub-second operation: 'time to save project' is logged in ~1 ms). Fails as
        soon as IlluGen exits or a dialog is seen, instead of waiting the full timeout."""
        before = self.project.stat().st_mtime_ns
        saves = self.log.count("time to save project")
        self.command("project-save")
        t0 = time.monotonic()
        end, last_check, resent = t0 + timeout, t0, 0
        while time.monotonic() < end:
            if self.project.stat().st_mtime_ns != before and self.log.count("time to save project") > saves:
                time.sleep(0.3)
                return
            if not self.alive():
                raise IlluGenExited("IlluGen exited while saving")
            if time.monotonic() - last_check > 2.0:
                last_check = time.monotonic()
                img = self.capture()
                if self.dialog(img):
                    self.failure_png = _png(img)
                    raise IlluGenError("project save blocked by an IlluGen dialog (see screenshot)", png=img)
            if resent < 2 and time.monotonic() - t0 > 4 * (resent + 1):  # key lost (UI busy): send it again
                resent += 1
                self.command("project-save")
            time.sleep(0.25)
        img = self.capture()
        self.failure_png = _png(img)
        raise IlluGenError(f"project save did not happen within {timeout:.0f}s (see screenshot)", png=img)

    def export_all(self, timeout: float = 300, settle: float = 2.5) -> int:
        """Runs File > Export. Returns the number of items written according to the log."""
        start = self.log.count_re(EXPORT_WRITE)
        self.command("export-all")
        end = time.monotonic() + timeout
        last, last_change, last_check = start, time.monotonic(), 0.0
        modal_since = None
        while time.monotonic() < end:
            n = self.log.count_re(EXPORT_WRITE)
            if n != last:
                last, last_change, modal_since = n, time.monotonic(), None
            if n > start and time.monotonic() - last_change >= settle:
                return n - start
            if not self.alive():
                raise IlluGenExited("IlluGen exited during export")
            # "Export Failed" (graph warnings, write errors) is only shown in the UI
            if time.monotonic() - last_check > 1.0:
                last_check = time.monotonic()
                img = self.capture()
                kind = self.dialog(img)
                if kind == "error":
                    self.failure_png = _png(img)
                    self.key("Return")
                    raise ExportFailed("IlluGen refused to export: 'Nodes failed to export' (usually node "
                                       "warnings in the graph, e.g. a pin type mismatch). See screenshot.")
                # any other modal that stays up with no export progress blocks the export for good
                modal_since = (modal_since or time.monotonic()) if kind else None
                if modal_since and time.monotonic() - modal_since > 10:
                    self.failure_png = _png(img)
                    raise IlluGenError("export blocked by an IlluGen dialog (see screenshot)")
            time.sleep(0.25)
        if last > start:
            return last - start
        raise IlluGenError("export produced nothing before the timeout (are export nodes enabled and connected?)")

    def screenshot_png(self) -> bytes:
        """PNG of the (invisible) IlluGen window."""
        import io

        out = io.BytesIO()
        self.capture().save(out, "PNG")
        return out.getvalue()

    def dialog(self, img=None) -> str | None:
        """Classifies a modal IlluGen dialog: 'error' (red icon), 'warning' (yellow icon), 'modal' (a
        primary button but no icon found) or None. See find_dialog."""
        return find_dialog(img or self.capture())

    def capture(self):
        """PIL image of the (invisible) IlluGen window."""
        rect = wintypes.RECT()
        user32.GetWindowRect(self.hwnd, ctypes.byref(rect))
        w, h = rect.right - rect.left, rect.bottom - rect.top
        screen = user32.GetDC(None)
        mem = gdi32.CreateCompatibleDC(screen)
        bmp = gdi32.CreateCompatibleBitmap(screen, w, h)
        old = gdi32.SelectObject(mem, bmp)
        try:
            user32.PrintWindow(self.hwnd, mem, PW_RENDERFULLCONTENT)

            class BIH(ctypes.Structure):
                _fields_ = [("biSize", wintypes.DWORD), ("biWidth", ctypes.c_long), ("biHeight", ctypes.c_long),
                            ("biPlanes", wintypes.WORD), ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
                            ("biSizeImage", wintypes.DWORD), ("biXPelsPerMeter", ctypes.c_long),
                            ("biYPelsPerMeter", ctypes.c_long), ("biClrUsed", wintypes.DWORD), ("biClrImportant", wintypes.DWORD)]

            bih = BIH(ctypes.sizeof(BIH), w, -h, 1, 32, 0, 0, 0, 0, 0, 0)
            buf = ctypes.create_string_buffer(w * h * 4)
            gdi32.GetDIBits(mem, bmp, 0, h, buf, ctypes.byref(bih), 0)
        finally:
            gdi32.SelectObject(mem, old)
            gdi32.DeleteObject(bmp)
            gdi32.DeleteDC(mem)
            user32.ReleaseDC(None, screen)
        from PIL import Image

        return Image.frombuffer("RGBA", (w, h), buf.raw, "raw", "BGRA", 0, 1).convert("RGB")
