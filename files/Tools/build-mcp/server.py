"""
Local build tool server for Open WebUI (OpenAPI tool server).
Exposes file tools and a command runner sandboxed to the Projects folder
of the local AI root (by default <AI root>\\Projects, normally C:\\AI\\Projects).
Listens on 0.0.0.0:8086. Auth is optional (no auth, or "Authorization: Bearer local").

Environment variables (optional):
  BUILD_MCP_ROOT  - workspace folder (default: <AI root>/Projects)
  BUILD_MCP_PORT  - port (default: 8086)
"""
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

# This file lives in <AI root>/Tools/build-mcp/server.py
AI_ROOT = Path(__file__).resolve().parents[2]
ROOT = Path(os.environ.get("BUILD_MCP_ROOT", str(AI_ROOT / "Projects"))).resolve()
ROOT.mkdir(parents=True, exist_ok=True)
ROOT_LABEL = str(ROOT)

MAX_READ_BYTES = 60_000        # ~60 KB of file text
MAX_OUTPUT_BYTES = 12_000      # ~12 KB of command output
MAX_LIST_ENTRIES = 1000
MAX_TIMEOUT = 1800

app = FastAPI(
    title=f"Local Build Tools ({ROOT_LABEL})",
    version="1.1.0",
    description=(
        f"Tools to create, read and delete files in the Windows workspace {ROOT_LABEL} "
        "and to run build commands (dotnet, python, pyinstaller, node, npm, git, ffmpeg, yt-dlp) there, "
        "for writing programs and building standalone .exe files."
    ),
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def optional_auth(request: Request, call_next):
    auth = request.headers.get("authorization")
    if auth:
        parts = auth.split(None, 1)
        token = parts[1].strip() if len(parts) == 2 else ""
        if token and token.lower() not in ("local", "none", "null", "undefined"):
            return JSONResponse(status_code=401, content={"detail": "Invalid API key. Use 'local' or no auth."})
    return await call_next(request)


def resolve(path: Optional[str], must_exist: bool = False) -> Path:
    raw = (path or "").strip().strip('"').strip("'")
    raw = raw.replace("/", "\\")
    # Accept absolute paths only if they are inside ROOT
    p = Path(raw) if raw else Path(".")
    if p.is_absolute() or (len(raw) >= 2 and raw[1] == ":"):
        full = Path(raw)
    else:
        full = ROOT / p
    try:
        full = full.resolve()
    except Exception:
        raise HTTPException(status_code=400, detail=f"Invalid path: {path}")
    root_s = str(ROOT).lower().rstrip("\\")
    full_s = str(full).lower().rstrip("\\")
    if full_s != root_s and not full_s.startswith(root_s + "\\"):
        raise HTTPException(status_code=400, detail=f"Path '{path}' is outside the workspace {ROOT_LABEL}. Use paths relative to {ROOT_LABEL}.")
    if must_exist and not full.exists():
        raise HTTPException(status_code=404, detail=f"Not found: {rel(full)}")
    return full


def rel(p: Path) -> str:
    try:
        r = str(p.resolve().relative_to(ROOT))
    except Exception:
        r = str(p)
    return "." if r == "." else r.replace("\\", "/")


def truncate(text: str, limit: int) -> tuple[str, bool]:
    b = text.encode("utf-8", errors="replace")
    if len(b) <= limit:
        return text, False
    head = b[: limit * 2 // 3].decode("utf-8", errors="ignore")
    tail = b[-(limit // 3):].decode("utf-8", errors="ignore")
    return head + "\n...[truncated]...\n" + tail, True


# ---------------- models ----------------

class ListFilesReq(BaseModel):
    path: str = Field("", description="Folder relative to {ROOT_LABEL}, e.g. 'myapp' or ''. Empty = workspace root.")

class ReadFileReq(BaseModel):
    path: str = Field(..., description=f"File path relative to {ROOT_LABEL}, e.g. 'myapp/Program.cs'.")

class WriteFileReq(BaseModel):
    path: str = Field(..., description=f"File path relative to {ROOT_LABEL}, e.g. 'myapp/Program.cs'. Parent folders are created automatically.")
    content: str = Field(..., description="Full text content to write (UTF-8). Overwrites the file if it exists.")

class DeletePathReq(BaseModel):
    path: str = Field(..., description=f"File or folder path relative to {ROOT_LABEL} to delete, e.g. 'myapp/bin'. Folders are deleted with all contents.")

class RunCommandReq(BaseModel):
    command: str = Field(..., description="Windows command to run in PowerShell, e.g. 'dotnet publish -c Release -r win-x64 --self-contained -o out' or 'pyinstaller --onefile --noconsole app.py'.")
    cwd: str = Field("", description="Working folder relative to {ROOT_LABEL}, e.g. 'myapp'. Empty = workspace root.")
    timeout_seconds: int = Field(180, description="Max seconds to wait (default 180, max 1800). Builds like pyinstaller can take 1-3 minutes.")


# ---------------- endpoints ----------------

@app.get("/health", operation_id="health", summary="Health check", include_in_schema=False)
def health():
    return {"status": "ok"}


@app.post(
    "/list_files",
    operation_id="list_files",
    summary="List files and folders in the workspace",
    description=f"Lists files and folders (recursively) inside {ROOT_LABEL} or a subfolder. Returns relative paths, type and size in bytes. Use it to see what projects and built .exe files exist.",
)
def list_files(req: ListFilesReq):
    base = resolve(req.path, must_exist=True)
    if not base.is_dir():
        raise HTTPException(status_code=400, detail=f"'{req.path}' is a file, not a folder. Use read_file.")
    entries = []
    truncated = False
    for dirpath, dirnames, filenames in os.walk(base):
        dirnames[:] = sorted(d for d in dirnames if d not in ("node_modules", ".git", "__pycache__", ".venv"))
        for d in dirnames:
            entries.append({"path": rel(Path(dirpath) / d), "type": "dir"})
        for f in sorted(filenames):
            fp = Path(dirpath) / f
            try:
                size = fp.stat().st_size
            except OSError:
                size = None
            entries.append({"path": rel(fp), "type": "file", "size": size})
        if len(entries) >= MAX_LIST_ENTRIES:
            entries = entries[:MAX_LIST_ENTRIES]
            truncated = True
            break
    return {"folder": rel(base), "count": len(entries), "truncated": truncated, "entries": entries}


@app.post(
    "/read_file",
    operation_id="read_file",
    summary="Read a text file",
    description=f"Reads a UTF-8 text file (source code, project file, build log) inside {ROOT_LABEL} and returns its content.",
)
def read_file(req: ReadFileReq):
    p = resolve(req.path, must_exist=True)
    if not p.is_file():
        raise HTTPException(status_code=400, detail=f"'{req.path}' is not a file.")
    data = p.read_bytes()
    if b"\x00" in data[:4096]:
        return {"path": rel(p), "size": len(data), "binary": True, "content": "[binary file, not shown]"}
    text = data.decode("utf-8-sig", errors="replace")
    text, tr = truncate(text, MAX_READ_BYTES)
    return {"path": rel(p), "size": len(data), "truncated": tr, "content": text}


@app.post(
    "/write_file",
    operation_id="write_file",
    summary="Create or overwrite a text file",
    description=f"Writes a UTF-8 text file inside {ROOT_LABEL}, creating parent folders if needed. Use it to create source code and project files before building.",
)
def write_file(req: WriteFileReq):
    p = resolve(req.path)
    if p == ROOT:
        raise HTTPException(status_code=400, detail="Path must be a file, not the workspace root.")
    if p.is_dir():
        raise HTTPException(status_code=400, detail=f"'{req.path}' is a folder.")
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(req.content, encoding="utf-8", newline="")
    return {"ok": True, "path": rel(p), "bytes": p.stat().st_size}


@app.post(
    "/delete_path",
    operation_id="delete_path",
    summary="Delete a file or folder",
    description=f"Deletes a file or a folder (with all its contents) inside {ROOT_LABEL}. The workspace root itself cannot be deleted.",
)
def delete_path(req: DeletePathReq):
    p = resolve(req.path, must_exist=True)
    if p == ROOT:
        raise HTTPException(status_code=400, detail=f"Refusing to delete the workspace root {ROOT_LABEL}.")
    r = rel(p)
    if p.is_dir():
        shutil.rmtree(p)
        kind = "dir"
    else:
        p.unlink()
        kind = "file"
    return {"ok": True, "deleted": r, "type": kind}


def _python_dirs() -> list[str]:
    """Folders of the system Python that runs this server's venv, plus common per-user installs."""
    dirs: list[str] = []
    try:
        base = Path(getattr(sys, "_base_executable", "") or sys.executable).resolve().parent
        # if the venv launcher points to the venv itself, use sys.base_prefix
        if ".venv" in str(base).lower():
            base = Path(sys.base_prefix)
        dirs += [str(base), str(base / "Scripts")]
    except Exception:
        pass
    local = os.environ.get("LOCALAPPDATA")
    if local:
        for v in ("Python313", "Python312", "Python311", "Python310"):
            dirs += [os.path.join(local, "Programs", "Python", v), os.path.join(local, "Programs", "Python", v, "Scripts")]
    for v in ("Python313", "Python312", "Python311", "Python310"):
        dirs += [os.path.join("C:\\", v), os.path.join("C:\\", v, "Scripts"),
                 os.path.join("C:\\Program Files", v), os.path.join("C:\\Program Files", v, "Scripts")]
    return dirs

def build_env() -> dict:
    env = dict(os.environ)
    extra = _python_dirs() + [
        r"C:\Program Files\dotnet",
        r"C:\Program Files\nodejs",
        r"C:\Program Files\Git\cmd",
        str(AI_ROOT / "Tools" / "media"),   # ffmpeg, ffprobe, yt-dlp (optional media module)
    ]
    path = env.get("PATH", "")
    # Refresh machine/user PATH from registry so tools installed later are visible
    try:
        import winreg
        for hive, key in ((winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment"),
                          (winreg.HKEY_CURRENT_USER, r"Environment")):
            try:
                with winreg.OpenKey(hive, key) as k:
                    v, _ = winreg.QueryValueEx(k, "Path")
                    path += ";" + os.path.expandvars(v)
            except OSError:
                pass
    except ImportError:
        pass
    for e in extra:
        if os.path.isdir(e) and e.lower() not in path.lower():
            path += ";" + e
    env["PATH"] = path
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    env["DOTNET_CLI_TELEMETRY_OPTOUT"] = "1"
    env["DOTNET_NOLOGO"] = "1"
    return env


@app.post(
    "/run_command",
    operation_id="run_command",
    summary="Run a build or shell command",
    description=(
        f"Runs a Windows PowerShell command inside {ROOT_LABEL} (or a subfolder given by cwd) and returns exit_code, stdout and stderr. "
        "Available tools: dotnet (.NET SDK, C#), python and pyinstaller (Python to .exe), node, npm, git, ffmpeg, ffprobe and yt-dlp (video/audio conversion, cutting, downloading). "
        "Use it to build .exe files, run programs and read compiler errors."
    ),
)
def run_command(req: RunCommandReq):
    wd = resolve(req.cwd)
    if not wd.exists():
        wd.mkdir(parents=True, exist_ok=True)
    if not wd.is_dir():
        raise HTTPException(status_code=400, detail=f"cwd '{req.cwd}' is not a folder.")
    timeout = max(1, min(int(req.timeout_seconds or 180), MAX_TIMEOUT))
    ps = shutil.which("powershell.exe") or "powershell.exe"
    prefix = "[Console]::OutputEncoding=[System.Text.Encoding]::UTF8; $OutputEncoding=[System.Text.Encoding]::UTF8; "
    started = time.time()
    proc = subprocess.Popen(
        [ps, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", prefix + req.command],
        cwd=str(wd),
        env=build_env(),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        stdin=subprocess.DEVNULL,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    timed_out = False
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True)
        out, err = proc.communicate()
    stdout = out.decode("utf-8", errors="replace").replace("\r\n", "\n")
    stderr = err.decode("utf-8", errors="replace").replace("\r\n", "\n")
    stdout, t1 = truncate(stdout, MAX_OUTPUT_BYTES)
    stderr, t2 = truncate(stderr, MAX_OUTPUT_BYTES // 2)
    result = {
        "exit_code": proc.returncode,
        "success": (proc.returncode == 0 and not timed_out),
        "cwd": rel(wd),
        "duration_seconds": round(time.time() - started, 2),
        "stdout": stdout,
        "stderr": stderr,
    }
    if timed_out:
        result["timed_out"] = True
        result["error"] = f"Command killed after {timeout} seconds."
    if t1 or t2:
        result["truncated"] = True
    return result



# ---------------- browser + media tools ----------------

MAX_PAGE_TEXT_BYTES = 12_000   # ~12 KB of visible page text
WHISPER_MODEL_SIZE = os.environ.get("BUILD_MCP_WHISPER_MODEL", "small")
_whisper_model = None
_whisper_lock = None


def _check_url(url: str) -> str:
    u = (url or "").strip()
    if not re.match(r"^https?://", u, re.I):
        if re.match(r"^[\w.-]+\.[a-z]{2,}(/.*)?$", u, re.I):
            u = "https://" + u
        else:
            raise HTTPException(status_code=400, detail="Only http:// or https:// URLs are supported.")
    return u


def _clean_text(text: str) -> str:
    lines = [re.sub(r"[ \t\u00a0]+", " ", ln).strip() for ln in (text or "").splitlines()]
    out, blank = [], 0
    for ln in lines:
        if not ln:
            blank += 1
            if blank > 1:
                continue
        else:
            blank = 0
        out.append(ln)
    return "\n".join(out).strip()


def _open_page(url: str, wait_ms: int):
    """Context manager-like helper: returns (playwright, browser, page, response)."""
    from playwright.sync_api import sync_playwright
    pw = sync_playwright().start()
    try:
        browser = pw.chromium.launch(headless=True)
        ctx = browser.new_context(
            viewport={"width": 1366, "height": 900},
            locale="ru-RU",
            user_agent=("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                        "(KHTML, like Gecko) Chrome/131.0 Safari/537.36"),
        )
        page = ctx.new_page()
        resp = page.goto(url, wait_until="domcontentloaded", timeout=45_000)
        try:
            page.wait_for_load_state("networkidle", timeout=8_000)
        except Exception:
            pass
        if wait_ms > 0:
            page.wait_for_timeout(wait_ms)
        return pw, browser, page, resp
    except Exception:
        pw.stop()
        raise


class BrowseUrlReq(BaseModel):
    url: str = Field(..., description="Full URL of the web page to open, e.g. 'https://example.com'.")
    wait_ms: int = Field(1500, description="Extra milliseconds to wait after loading so JavaScript can render (default 1500, max 15000).")


class ScreenshotUrlReq(BaseModel):
    url: str = Field(..., description=f"URL to render: 'https://...' web page, or a local file from {ROOT_LABEL} as 'file:///' + the full path of the file (only files inside {ROOT_LABEL} are allowed).")
    save_path: str = Field("screenshot.png", description="Where to save the PNG inside {ROOT_LABEL}, e.g. 'screens/site.png'.")
    full_page: bool = Field(False, description="True = capture the whole scrollable page, False = only the visible window (1366x900).")


class TranscribeMediaReq(BaseModel):
    path: str = Field(..., description=f"Audio or video file inside {ROOT_LABEL}, e.g. 'video.mp4' or 'lecture/audio.mp3'.")
    language: str = Field("ru", description="Language code of the speech, e.g. 'ru' or 'en'. Empty string = auto-detect.")


@app.post(
    "/browse_url",
    operation_id="browse_url",
    summary="Open a web page in a real browser and read its text",
    description=(
        "Opens a URL in a local headless Chromium browser (Playwright) on this Windows PC, waits for JavaScript to render, "
        "and returns the page title, the final URL (after redirects) and the visible text of the page (cleaned, up to ~12 KB). "
        "Use it to read websites, documentation or dynamic pages that need JavaScript."
    ),
)
def browse_url(req: BrowseUrlReq):
    url = _check_url(req.url)
    wait_ms = max(0, min(int(req.wait_ms if req.wait_ms is not None else 1500), 15_000))
    try:
        pw, browser, page, resp = _open_page(url, wait_ms)
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"Could not open {url}: {type(e).__name__}: {str(e)[:500]}")
    try:
        title = page.title()
        final_url = page.url
        try:
            text = page.inner_text("body", timeout=10_000)
        except Exception:
            text = page.content()
        status = resp.status if resp is not None else None
    finally:
        try:
            browser.close()
        finally:
            pw.stop()
    text, tr = truncate(_clean_text(text), MAX_PAGE_TEXT_BYTES)
    return {"url": url, "final_url": final_url, "status": status, "title": title, "truncated": tr, "text": text}


@app.post(
    "/screenshot_url",
    operation_id="screenshot_url",
    summary="Take a screenshot of a web page or local HTML file",
    description=(
        f"Renders a URL (or a local HTML file inside {ROOT_LABEL} via file:///<workspace>/...) in a local headless "
        f"Chromium browser and saves a PNG screenshot inside {ROOT_LABEL}. Use it to check how a website you built looks."
    ),
)
def screenshot_url(req: ScreenshotUrlReq):
    raw = (req.url or "").strip()
    if raw.lower().startswith("file:"):
        from urllib.parse import urlparse, unquote
        from urllib.request import url2pathname
        local = Path(url2pathname(unquote(urlparse(raw).path)))
        checked = resolve(str(local), must_exist=True)
        url = checked.as_uri()
    else:
        url = _check_url(raw)
    save = (req.save_path or "screenshot.png").strip() or "screenshot.png"
    if not save.lower().endswith(".png"):
        save += ".png"
    out = resolve(save)
    if out == ROOT or out.is_dir():
        raise HTTPException(status_code=400, detail="save_path must be a file name, e.g. 'screenshot.png'.")
    out.parent.mkdir(parents=True, exist_ok=True)
    try:
        pw, browser, page, resp = _open_page(url, 1500)
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"Could not open {url}: {type(e).__name__}: {str(e)[:500]}")
    try:
        title = page.title()
        final_url = page.url
        page.screenshot(path=str(out), full_page=bool(req.full_page), type="png")
    finally:
        try:
            browser.close()
        finally:
            pw.stop()
    return {"ok": True, "saved_to": rel(out), "full_path": str(out), "bytes": out.stat().st_size,
            "title": title, "final_url": final_url}


def _get_whisper():
    global _whisper_model, _whisper_lock
    import threading
    if _whisper_lock is None:
        _whisper_lock = threading.Lock()
    with _whisper_lock:
        if _whisper_model is None:
            from faster_whisper import WhisperModel
            # CPU + int8 on purpose: never takes GPU VRAM away from the LLM
            _whisper_model = WhisperModel(WHISPER_MODEL_SIZE, device="cpu", compute_type="int8")
        return _whisper_model


def _fmt_ts(sec: float) -> str:
    sec = int(sec)
    return f"{sec // 3600:02d}:{(sec % 3600) // 60:02d}:{sec % 60:02d}"


@app.post(
    "/transcribe_media",
    operation_id="transcribe_media",
    summary="Transcribe speech from an audio or video file to text",
    description=(
        f"Transcribes speech in an audio or video file (mp4, mkv, mp3, wav, m4a, webm, ...) inside {ROOT_LABEL} to text "
        "using local faster-whisper (model 'small', runs on the CPU). Returns the full text with timestamps and saves it "
        "as <name>.txt next to the media file. Default language is Russian ('ru')."
    ),
)
def transcribe_media(req: TranscribeMediaReq):
    p = resolve(req.path, must_exist=True)
    if not p.is_file():
        raise HTTPException(status_code=400, detail=f"'{req.path}' is not a file.")
    lang = (req.language or "").strip() or None
    started = time.time()
    try:
        model = _get_whisper()
        segments, info = model.transcribe(str(p), language=lang, vad_filter=True, beam_size=5)
        segs = []
        for s in segments:
            segs.append({"start": round(s.start, 2), "end": round(s.end, 2), "text": s.text.strip()})
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Transcription failed: {type(e).__name__}: {str(e)[:500]}")
    plain = " ".join(s["text"] for s in segs).strip()
    stamped = "\n".join(f"[{_fmt_ts(s['start'])} -> {_fmt_ts(s['end'])}] {s['text']}" for s in segs)
    txt_path = p.with_suffix(".txt") if p.suffix else p.with_name(p.name + ".txt")
    txt_path.write_text(stamped + "\n", encoding="utf-8")
    text_out, tr = truncate(plain, MAX_READ_BYTES)
    return {
        "file": rel(p),
        "saved_transcript": rel(txt_path),
        "language": info.language,
        "language_probability": round(info.language_probability, 3),
        "duration_seconds": round(info.duration, 1),
        "processing_seconds": round(time.time() - started, 1),
        "segments": len(segs),
        "truncated": tr,
        "text": text_out,
    }

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=int(os.environ.get("BUILD_MCP_PORT", "8086")), log_level="info")
