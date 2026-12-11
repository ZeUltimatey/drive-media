"""Serve PNG/GIF/JPEG/MP4 files from a public Google Drive folder.

No API key needed: the folder listing comes from Drive's public
"embeddedfolderview" page, and files are downloaded via the public
download endpoint, cached on disk and served locally (with Range support,
so video seeking works).
"""
import html
import json
import mimetypes
import os
import re
import shutil
import threading
import time
import urllib.request
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

FOLDER_ID = os.environ.get("DRIVE_FOLDER_ID", "10lkfzxhE-JJ7BayJDr6eAb4_y1MMw_8-")
PORT = int(os.environ.get("PORT", "3067"))
REFRESH_SECONDS = int(os.environ.get("REFRESH_SECONDS", "60"))
CACHE_DIR = os.environ.get("CACHE_DIR", "/data/cache")
RECURSIVE = os.environ.get("RECURSIVE", "true").lower() == "true"
STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")

TYPES = {
    ".png": "image/png",
    ".gif": "image/gif",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".mp4": "video/mp4",
}
UA = "Mozilla/5.0 (X11; Linux x86_64) drive-media/1.0"
ID_RE = re.compile(r"^[A-Za-z0-9_-]{10,}$")

ENTRY_RE = re.compile(
    r'<div class="flip-entry" id="entry-([A-Za-z0-9_-]+)".*?'
    r'<a href="([^"]+)".*?'
    r'<div class="flip-entry-title">([^<]*)</div>.*?'
    r'<div class="flip-entry-last-modified"><div>([^<]*)</div>',
    re.S,
)

state = {"files": [], "updated": 0, "error": None}
state_lock = threading.Lock()
download_locks = {}
download_locks_guard = threading.Lock()


def http_get(url, timeout=60):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    return urllib.request.urlopen(req, timeout=timeout)


def list_folder(folder_id, path="", seen=None):
    seen = seen if seen is not None else set()
    if folder_id in seen:
        return []
    seen.add(folder_id)
    with http_get(f"https://drive.google.com/embeddedfolderview?id={folder_id}") as r:
        page = r.read().decode("utf-8", "replace")
    files = []
    for fid, href, title, modified in ENTRY_RE.findall(page):
        name = html.unescape(title).strip()
        if "/drive/folders/" in href:
            if RECURSIVE:
                files += list_folder(fid, f"{path}{name}/", seen)
            continue
        ext = os.path.splitext(name)[1].lower()
        if ext in TYPES:
            files.append({
                "id": fid,
                "name": name,
                "path": path + name,
                "type": "video" if ext == ".mp4" else "image",
                "mime": TYPES[ext],
                "modified": modified,
                "url": f"/media/{fid}{ext}",
            })
    return files


def cache_path(fid):
    return os.path.join(CACHE_DIR, fid)


def ensure_cached(fid):
    """Download a file into the cache once; concurrent callers wait."""
    target = cache_path(fid)
    if os.path.exists(target):
        return target
    with download_locks_guard:
        lock = download_locks.setdefault(fid, threading.Lock())
    with lock:
        if os.path.exists(target):
            return target
        tmp = target + ".part"
        url = f"https://drive.usercontent.google.com/download?id={fid}&export=download&confirm=t"
        with http_get(url, timeout=300) as r, open(tmp, "wb") as f:
            ctype = r.headers.get("Content-Type", "")
            if ctype.startswith("text/html"):
                raise RuntimeError(f"Drive returned HTML instead of the file {fid} (not public?)")
            shutil.copyfileobj(r, f, 1024 * 1024)
        os.replace(tmp, target)
        return target


def refresh_loop():
    while True:
        try:
            files = list_folder(FOLDER_ID)
            with state_lock:
                state.update(files=files, updated=time.time(), error=None)
            print(f"[sync] {len(files)} media files", flush=True)
            # Prefetch so the first view is instant; drop files removed from Drive.
            keep = {f["id"] for f in files}
            for f in files:
                try:
                    ensure_cached(f["id"])
                except Exception as e:
                    print(f"[sync] download failed {f['name']}: {e}", flush=True)
            for name in os.listdir(CACHE_DIR):
                if name.split(".")[0] not in keep:
                    os.remove(os.path.join(CACHE_DIR, name))
        except Exception as e:
            with state_lock:
                state["error"] = str(e)
            print(f"[sync] error: {e}", flush=True)
        time.sleep(REFRESH_SECONDS)


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *a, **kw):
        super().__init__(*a, directory=STATIC_DIR, **kw)

    def log_message(self, fmt, *args):
        pass

    def end_headers(self):
        self.send_header("Accept-Ranges", "bytes")
        super().end_headers()

    def do_GET(self):
        path = urlparse(self.path).path
        if path == "/api/files":
            return self.send_json()
        if path.startswith("/media/"):
            return self.send_media(path[len("/media/"):])
        if path in ("/", "/slideshow"):
            self.path = "/index.html"
        return super().do_GET()

    def send_json(self):
        with state_lock:
            body = json.dumps({**state, "folder": FOLDER_ID}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def send_media(self, name):
        fid, ext = os.path.splitext(name)
        with state_lock:
            known = any(f["id"] == fid for f in state["files"])
        if not ID_RE.match(fid) or ext.lower() not in TYPES or not known:
            return self.send_error(404)
        try:
            fpath = ensure_cached(fid)
        except Exception as e:
            return self.send_error(502, str(e))

        size = os.path.getsize(fpath)
        start, end = 0, size - 1
        rng = self.headers.get("Range")
        m = re.match(r"bytes=(\d*)-(\d*)", rng or "")
        if m and (m.group(1) or m.group(2)):
            if m.group(1):
                start = int(m.group(1))
                end = int(m.group(2)) if m.group(2) else size - 1
            else:
                start = max(0, size - int(m.group(2)))
            end = min(end, size - 1)
            if start > end:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{size}")
                self.end_headers()
                return
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        else:
            self.send_response(200)
        self.send_header("Content-Type", TYPES[ext.lower()])
        self.send_header("Content-Length", str(end - start + 1))
        self.send_header("Cache-Control", "public, max-age=3600")
        self.end_headers()
        try:
            with open(fpath, "rb") as f:
                f.seek(start)
                remaining = end - start + 1
                while remaining > 0:
                    chunk = f.read(min(1024 * 1024, remaining))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    remaining -= len(chunk)
        except (BrokenPipeError, ConnectionResetError):
            pass


if __name__ == "__main__":
    os.makedirs(CACHE_DIR, exist_ok=True)
    mimetypes.init()
    threading.Thread(target=refresh_loop, daemon=True).start()
    print(f"Serving Drive folder {FOLDER_ID} on http://0.0.0.0:{PORT}", flush=True)
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
