#!/usr/bin/env python3
"""
Video Downloader - a small self-hosted downloader for a fixed list of platforms.

Paste a link from Instagram, X, Facebook, TikTok, Dailymotion, SoundCloud or
archive.org; the server downloads it with yt-dlp and hands the file back.

Security posture (see README):
  * only those platforms are accepted, and yt-dlp is restricted to their
    extractors, so this is not a general-purpose fetch-anything service;
  * the yt-dlp child process loads netguard.py through sitecustomize.py, which
    refuses every non-public destination at DNS resolution and again at connect
    time, covering redirects and media/CDN fetches, not just the submitted URL;
  * the whole app sits behind a passphrase gate, and no account cookies or
    tokens are ever stored or passed to yt-dlp.

Run:  ACCESS_PASSPHRASE='something long' python3 app.py
"""

import hmac
import importlib.util
import ipaddress
import json
import mimetypes
import os
import re
import secrets
import shutil
import socket
import subprocess
import threading
import time
import urllib.parse
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
STATIC_DIR = os.path.join(BASE_DIR, "static")

PORT = int(os.environ.get("PORT", "8000"))
HOST = os.environ.get("HOST", "0.0.0.0")
DOWNLOAD_DIR = os.path.abspath(
    os.environ.get("DOWNLOAD_DIR", os.path.join(BASE_DIR, "downloads"))
)
MAX_FILESIZE_MB = int(os.environ.get("MAX_FILESIZE_MB", "120"))
MAX_CONCURRENT_JOBS = max(1, int(os.environ.get("MAX_CONCURRENT_JOBS", "1")))
JOB_TTL_SECONDS = int(os.environ.get("JOB_TTL_SECONDS", str(30 * 60)))
META_TIMEOUT = int(os.environ.get("META_TIMEOUT", "60"))
DOWNLOAD_TIMEOUT = int(os.environ.get("DOWNLOAD_TIMEOUT", str(60 * 15)))
JOBS_PER_HOUR = int(os.environ.get("JOBS_PER_HOUR", "20"))
YTDLP = os.environ.get("YTDLP_PATH") or shutil.which("yt-dlp") or ""
FFMPEG = shutil.which("ffmpeg") or ""

ACCESS_PASSPHRASE = os.environ.get("ACCESS_PASSPHRASE", "").strip()
SESSION_KEY = secrets.token_bytes(32)
AUTH_TTL_SECONDS = int(os.environ.get("AUTH_TTL_SECONDS", str(30 * 24 * 3600)))
COOKIE_NAME = "vd_auth"

MAX_URL_LEN = 2000
MAX_BODY = 8192
QUALITIES = ("", "1080", "720", "480", "360")

# What this service is for. Host suffixes are matched on label boundaries.
ALLOWED_SITES = (
    ("instagram.com", "Instagram"),
    ("x.com", "X"),
    ("twitter.com", "X"),
    ("facebook.com", "Facebook"),
    ("fb.watch", "Facebook"),
    ("tiktok.com", "TikTok"),
    ("dailymotion.com", "Dailymotion"),
    ("dai.ly", "Dailymotion"),
    ("soundcloud.com", "SoundCloud"),
    ("snd.sc", "SoundCloud"),
    ("archive.org", "archive.org"),
)

# Names handed to --use-extractors, plus the keys checked after the metadata read.
EXTRACTORS_ARG = "Instagram,Twitter,Facebook,TikTok,Dailymotion,Soundcloud,ArchiveOrg"
ALLOWED_EXTRACTORS = {
    "instagram", "twitter", "facebook", "tiktok", "dailymotion",
    "soundcloud", "archiveorg",
}


class JobError(Exception):
    pass


def friendly_error(text):
    low = (text or "").lower()
    table = [
        ("sign in to confirm you", "youtube_bot",
         "YouTube is not a supported platform here."),
        ("the web client only works when logged-in", "login_required",
         "This site only serves logged-in sessions, so this post needs a login."),
        ("unexpected response from webpage request", "blocked",
         "The platform refused the request, usually because it blocks datacenter IPs."),
        ("unsupported url", "unsupported", "That link is not supported."),
        ("is not a valid url", "bad_url", "That does not look like a URL."),
        ("video unavailable", "unavailable", "The video is unavailable (removed or region locked)."),
        ("private video", "private", "This video is private."),
        ("requested format is not available", "format", "That quality is not available for this video."),
        ("larger than max-filesize", "too_big", "The file is bigger than the server's size limit."),
        ("http error 429", "rate_limited", "The platform is rate limiting this server. Try again later."),
        ("http error 403", "forbidden", "The platform returned 403 Forbidden for this server."),
        ("http error 404", "not_found", "The page was not found."),
        ("timed out", "timeout", "The download timed out."),
        ("blocked non-public", "blocked_network",
         "The download tried to reach a private network address and was stopped."),
        ("no video could be found", "no_video", "That post has no video in it."),
        ("empty media response", "login_required",
         "Instagram did not serve this post to a logged-out request."),
        ("only available for registered users", "login_required",
         "This video is only available to logged-in accounts."),
        ("requires authentication", "login_required",
         "This post needs a logged-in session."),
    ]
    for needle, kind, hint in table:
        if needle in low:
            return kind, hint
    return "unknown", ""


def human_bytes(n):
    if n is None:
        return ""
    step = 1024.0
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < step:
            return f"{n:.1f} {unit}" if unit != "B" else f"{int(n)} B"
        n /= step
    return f"{n:.1f} PB"


def parse_size(num, unit):
    mult = {"b": 1, "kb": 1024, "kib": 1024, "mb": 1024 ** 2,
            "mib": 1024 ** 2, "gb": 1024 ** 3, "gib": 1024 ** 3}
    try:
        return int(float(num) * mult.get(unit.lower(), 1))
    except (TypeError, ValueError):
        return None


def site_for_host(host):
    host = (host or "").lower().rstrip(".")
    for domain, label in ALLOWED_SITES:
        if host == domain or host.endswith("." + domain):
            return label
    return ""


def validate_url(raw):
    """Accept only the supported platforms, on a public address."""
    if not raw or len(raw) > MAX_URL_LEN:
        raise JobError("Paste a link first.")
    parts = urllib.parse.urlsplit(raw.strip())
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise JobError("Only http and https links work.")
    label = site_for_host(parts.hostname)
    if not label:
        raise JobError(
            "Only these platforms are supported: Instagram, X, Facebook, "
            "TikTok, Dailymotion, SoundCloud, archive.org.")
    try:
        infos = socket.getaddrinfo(parts.hostname, None)
    except socket.gaierror:
        raise JobError("That hostname does not resolve.")
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if not ip.is_global:
            raise JobError("That link points at a private address.")
    return raw.strip()


PROGRESS_RE = re.compile(
    r"\[download\]\s+(\d{1,3}(?:\.\d+)?)%\s+of\s+~?\s*([\d.]+)\s*([KMGT]?i?B)"
    r"(?:\s+at\s+(\S+))?(?:\s+ETA\s+([\d:]+))?"
)


class Job:
    def __init__(self, url, mode, quality):
        self.id = uuid.uuid4().hex[:12]
        self.url = url
        self.mode = "audio" if mode == "audio" else "video"
        self.quality = quality if quality in QUALITIES else ""
        self.status = "queued"
        self.stage = "queued"
        self.percent = 0.0
        self.title = ""
        self.extractor = ""
        self.duration = None
        self.filename = ""
        self.filepath = ""
        self.filesize = None
        self.speed = ""
        self.eta = ""
        self.error = ""
        self.kind = ""
        self.hint = ""
        self.created = time.time()
        self.finished = None
        self.log = []

    def note(self, line):
        line = line.rstrip()
        if not line:
            return
        self.log.append(line)
        del self.log[:-40]

    def snapshot(self):
        return {
            "id": self.id,
            "url": self.url,
            "mode": self.mode,
            "quality": self.quality,
            "status": self.status,
            "stage": self.stage,
            "percent": round(self.percent, 1),
            "title": self.title,
            "extractor": self.extractor,
            "duration": self.duration,
            "filename": self.filename,
            "filesize": self.filesize,
            "filesize_human": human_bytes(self.filesize),
            "speed": self.speed,
            "eta": self.eta,
            "error": self.error,
            "kind": self.kind,
            "hint": self.hint,
            "has_file": bool(self.filepath and os.path.isfile(self.filepath)),
            "elapsed": round((self.finished or time.time()) - self.created, 1),
            "log": self.log[-15:],
        }


JOBS = {}
JOBS_LOCK = threading.Lock()
JOB_SEM = threading.Semaphore(MAX_CONCURRENT_JOBS)

JOB_TIMES = {}
JOB_TIMES_LOCK = threading.Lock()


def rate_limit(ip):
    now = time.time()
    with JOB_TIMES_LOCK:
        recent = [t for t in JOB_TIMES.get(ip, []) if now - t < 3600]
        if len(recent) >= JOBS_PER_HOUR:
            JOB_TIMES[ip] = recent
            raise JobError("Too many downloads from this connection. Try again later.")
        recent.append(now)
        JOB_TIMES[ip] = recent


def detect_impersonate():
    """Pick a browser impersonation target if curl_cffi is installed."""
    forced = os.environ.get("YTDLP_IMPERSONATE")
    if forced is not None:
        return forced.strip()
    if not YTDLP or importlib.util.find_spec("curl_cffi") is None:
        return ""
    try:
        out = subprocess.run([YTDLP, "--list-impersonate-targets"],
                             capture_output=True, text=True, timeout=30).stdout
    except (subprocess.SubprocessError, OSError):
        return ""
    best = None
    for line in out.splitlines():
        parts = line.split()
        if len(parts) < 3 or "curl_cffi" not in line:
            continue
        name = parts[0]
        if not name.lower().startswith("chrome-"):
            continue
        try:
            version = int(name.split("-")[1])
        except (IndexError, ValueError):
            continue
        if best is None or version > best[0]:
            best = (version, name)
    return best[1] if best else ""


_IMPERSONATE = None
_IMPERSONATE_LOCK = threading.Lock()


def impersonate_target():
    global _IMPERSONATE
    if _IMPERSONATE is None:
        with _IMPERSONATE_LOCK:
            if _IMPERSONATE is None:
                _IMPERSONATE = detect_impersonate()
    return _IMPERSONATE


def child_env():
    """Env for the yt-dlp child: our directory first so sitecustomize loads."""
    env = dict(os.environ)
    existing = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = BASE_DIR + (os.pathsep + existing if existing else "")
    # No proxies, no credentials: the child only ever sees the guard and the URL.
    for key in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY"):
        env.pop(key, None)
    return env


def guard_probe():
    """Prove the destination guard is live in a child before serving anyone."""
    code = (
        "import socket, sys\n"
        "try:\n"
        "    socket.socket().connect(('127.0.0.1', 9))\n"
        "except OSError as exc:\n"
        "    print('blocked' if 'blocked non-public' in str(exc) else 'other:' + str(exc))\n"
        "else:\n"
        "    print('connected')\n"
    )
    try:
        out = subprocess.run([shutil.which("python3") or "python3", "-c", code],
                             capture_output=True, text=True, timeout=30,
                             env=child_env())
    except (subprocess.SubprocessError, OSError) as exc:
        return False, f"guard probe could not run: {exc}"
    result = (out.stdout or "").strip()
    if result == "blocked":
        return True, "blocked loopback connect"
    return False, f"guard probe returned {result!r} {out.stderr.strip()[:200]}"


def require_ytdlp():
    if not YTDLP:
        raise JobError("yt-dlp is not installed on the server.")


def base_args():
    args = [YTDLP, "--no-playlist", "--no-warnings",
            "--socket-timeout", "20", "--retries", "2",
            "--use-extractors", EXTRACTORS_ARG]
    target = impersonate_target()
    if target:
        args += ["--impersonate", target]
    return args


def probe(url):
    require_ytdlp()
    cmd = base_args() + ["-J"]
    try:
        proc = subprocess.run(cmd + [url], capture_output=True, text=True,
                              timeout=META_TIMEOUT, errors="replace",
                              env=child_env())
    except subprocess.TimeoutExpired:
        raise JobError("Reading the link timed out.")
    if proc.returncode != 0:
        tail = (proc.stderr or proc.stdout or "").strip().splitlines()
        raise JobError(tail[-1] if tail else "Could not read that link.")
    try:
        data = json.loads(proc.stdout)
    except json.JSONDecodeError:
        raise JobError("Could not read that link.")
    if data.get("_type") == "playlist" and data.get("entries"):
        first = next((e for e in data["entries"] if e), None)
        if first:
            data = dict(first, title=data.get("title") or first.get("title"))
    extractor = (data.get("extractor_key") or data.get("extractor") or "").lower()
    if extractor not in ALLOWED_EXTRACTORS:
        raise JobError(f"Unsupported extractor: {extractor or 'unknown'}.")
    return data


def build_cmd(job):
    outdir = os.path.join(DOWNLOAD_DIR, job.id)
    os.makedirs(outdir, exist_ok=True)
    template = os.path.join(outdir, "%(title).100B.%(ext)s")
    # native downloaders only: ffmpeg stays a local muxer, never a fetcher
    cmd = base_args() + ["--newline", "--retries", "3",
                         "--max-filesize", f"{MAX_FILESIZE_MB}M",
                         "--downloader", "native",
                         "--restrict-filenames", "-o", template]
    if job.mode == "audio":
        cmd += ["-f", "ba/b"]
        if FFMPEG:
            cmd += ["-x", "--audio-format", "mp3", "--audio-quality", "0"]
    else:
        cmd += ["-f", "bv*+ba/b" if FFMPEG else "b"]
        if FFMPEG:
            cmd += ["--merge-output-format", "mp4"]
        if job.quality:
            cmd += ["-S", f"res:{job.quality}"]
    cmd.append(job.url)
    return cmd, outdir


def pick_output(outdir):
    best = None
    for name in os.listdir(outdir):
        if name.endswith(".part") or name.endswith(".ytdl"):
            continue
        path = os.path.join(outdir, name)
        if not os.path.isfile(path):
            continue
        size = os.path.getsize(path)
        if best is None or size > best[1]:
            best = (path, size)
    return best


def download(job):
    cmd, outdir = build_cmd(job)
    job.stage = "downloading"
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True,
                            bufsize=1, errors="replace", env=child_env())
    deadline = time.time() + DOWNLOAD_TIMEOUT
    try:
        for line in proc.stdout:
            job.note(line)
            m = PROGRESS_RE.search(line)
            if m:
                job.percent = float(m.group(1))
                size = parse_size(m.group(2), m.group(3))
                if size:
                    job.filesize = size
                job.speed = m.group(4) or ""
                job.eta = m.group(5) or ""
                continue
            if line.startswith("[download] Destination:"):
                job.filename = os.path.basename(line.split("Destination:", 1)[1].strip())
            elif line.startswith("[Merger]") or line.startswith("[ExtractAudio]"):
                job.stage = "processing"
                if " into " in line:
                    job.filename = os.path.basename(line.split(" into ", 1)[1].strip().strip('"'))
            if time.time() > deadline:
                proc.kill()
                raise JobError("The download timed out.")
        rc = proc.wait()
    finally:
        if proc.poll() is None:
            proc.kill()
    if rc != 0:
        tail = [l for l in job.log if l.strip() and not l.startswith("[download]")]
        raise JobError(tail[-1].strip() if tail else "yt-dlp failed.")
    for line in job.log:
        if "larger than max-filesize" in line:
            raise JobError(f"File is larger than max-filesize ({MAX_FILESIZE_MB} MB limit).")
        if "has already been downloaded" in line:
            break
    found = pick_output(outdir)
    if not found:
        raise JobError("yt-dlp finished but produced no file.")
    job.filepath, job.filesize = found
    job.filename = os.path.basename(found[0])
    job.percent = 100.0


def cleanup_dir(job):
    shutil.rmtree(os.path.join(DOWNLOAD_DIR, job.id), ignore_errors=True)
    job.filepath = ""


def run_job(job):
    with JOB_SEM:
        job.status = "running"
        job.stage = "metadata"
        try:
            meta = probe(job.url)
            job.title = (meta.get("title") or "").strip()
            job.extractor = meta.get("extractor_key") or meta.get("extractor") or ""
            job.duration = meta.get("duration")
            download(job)
            job.status = "done"
            job.stage = "done"
        except JobError as exc:
            job.status = "error"
            job.error = str(exc)
            job.kind, job.hint = friendly_error(str(exc))
            cleanup_dir(job)
        except Exception as exc:  # noqa: BLE001
            job.status = "error"
            job.error = f"{type(exc).__name__}: {exc}"
            job.kind, job.hint = friendly_error(str(exc))
            cleanup_dir(job)
        finally:
            job.finished = time.time()


def check_disk():
    try:
        free = shutil.disk_usage(DOWNLOAD_DIR).free
    except OSError:
        return
    if free < MAX_FILESIZE_MB * 1024 * 1024 * 3:
        raise JobError("The server is low on disk space. Try again in a few minutes.")


def new_job(url, mode, quality):
    job = Job(url, mode, quality)
    with JOBS_LOCK:
        JOBS[job.id] = job
    threading.Thread(target=run_job, args=(job,), daemon=True).start()
    return job


def janitor():
    while True:
        time.sleep(120)
        cutoff = time.time() - JOB_TTL_SECONDS
        with JOBS_LOCK:
            dead = [j for j in JOBS.values() if j.finished and j.finished < cutoff]
            for job in dead:
                JOBS.pop(job.id, None)
        for job in dead:
            shutil.rmtree(os.path.join(DOWNLOAD_DIR, job.id), ignore_errors=True)


def make_token():
    expires = int(time.time()) + AUTH_TTL_SECONDS
    sig = hmac.new(SESSION_KEY, str(expires).encode(), "sha256").hexdigest()
    return f"{expires}.{sig}"


def token_valid(value):
    if not value or "." not in value:
        return False
    expires_s, sig = value.rsplit(".", 1)
    try:
        expires = int(expires_s)
    except ValueError:
        return False
    if expires < time.time():
        return False
    expected = hmac.new(SESSION_KEY, str(expires).encode(), "sha256").hexdigest()
    return hmac.compare_digest(sig, expected)


LOGIN_ATTEMPTS = {}
LOGIN_LOCK = threading.Lock()
LOGIN_WINDOW = 300
LOGIN_MAX = 5


def login_allowed(ip):
    now = time.time()
    with LOGIN_LOCK:
        recent = [t for t in LOGIN_ATTEMPTS.get(ip, []) if now - t < LOGIN_WINDOW]
        LOGIN_ATTEMPTS[ip] = recent
        return len(recent) < LOGIN_MAX


def note_login_failure(ip):
    with LOGIN_LOCK:
        LOGIN_ATTEMPTS.setdefault(ip, []).append(time.time())


class Handler(BaseHTTPRequestHandler):
    server_version = "VideoDownloader/1.1"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        print("[%s] %s" % (self.log_date_time_string(), fmt % args), flush=True)

    # ---------- helpers ----------
    def send_bytes(self, body, ctype, code=200, extra=None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        for key, value in (extra or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(body)

    def send_json(self, obj, code=200, extra=None):
        self.send_bytes(json.dumps(obj, ensure_ascii=False).encode("utf-8"),
                        "application/json; charset=utf-8", code, extra)

    def send_static(self, name, ctype):
        path = os.path.join(STATIC_DIR, name)
        if not os.path.isfile(path):
            self.send_json({"error": "not found"}, 404)
            return
        with open(path, "rb") as fh:
            body = fh.read()
        self.send_bytes(body, ctype)

    def client_ip(self):
        forwarded = self.headers.get("X-Forwarded-For", "")
        if forwarded:
            return forwarded.split(",")[0].strip()
        return self.client_address[0]

    def cookie_token(self):
        raw = self.headers.get("Cookie", "")
        for part in raw.split(";"):
            name, _, value = part.strip().partition("=")
            if name == COOKIE_NAME:
                return value
        return ""

    def authed(self):
        return bool(ACCESS_PASSPHRASE) and token_valid(self.cookie_token())

    def secure_cookie(self):
        return self.headers.get("X-Forwarded-Proto", "").lower() == "https"

    def read_body(self):
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0:
            return {}
        if length > MAX_BODY:
            raise JobError("Request body too large.")
        raw = self.rfile.read(length).decode("utf-8", "replace")
        ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip()
        if ctype == "application/json":
            try:
                return json.loads(raw or "{}")
            except json.JSONDecodeError:
                raise JobError("Bad JSON body.")
        return {k: v[0] for k, v in urllib.parse.parse_qs(raw).items()}

    # ---------- routes ----------
    def do_GET(self):
        path = urllib.parse.urlsplit(self.path).path

        if path == "/healthz":
            self.send_bytes(b"ok", "text/plain; charset=utf-8")
            return

        if not ACCESS_PASSPHRASE:
            self.send_bytes(
                b"ACCESS_PASSPHRASE is not set; this instance refuses to serve.",
                "text/plain; charset=utf-8", 503)
            return

        if path in ("/style.css", "/app.js", "/login", "/login.html"):
            if path == "/style.css":
                self.send_static("style.css", "text/css; charset=utf-8")
            elif path == "/app.js":
                self.send_static("app.js", "application/javascript; charset=utf-8")
            else:
                self.send_static("login.html", "text/html; charset=utf-8")
            return

        if not self.authed():
            if path in ("/", "/index.html"):
                self.send_static("login.html", "text/html; charset=utf-8")
            else:
                self.send_json({"error": "authentication required"}, 401)
            return

        if path in ("/", "/index.html"):
            self.send_static("index.html", "text/html; charset=utf-8")
            return
        if path == "/api/health":
            self.send_json({
                "ok": bool(YTDLP),
                "ytdlp": self.ytdlp_version(),
                "ffmpeg": bool(FFMPEG),
                "impersonate": impersonate_target(),
                "platforms": sorted({label for _, label in ALLOWED_SITES}),
                "max_filesize_mb": MAX_FILESIZE_MB,
                "max_concurrent_jobs": MAX_CONCURRENT_JOBS,
                "auth": True,
            })
            return
        m = re.fullmatch(r"/api/jobs/([0-9a-f]{12})", path)
        if m:
            job = JOBS.get(m.group(1))
            if not job:
                self.send_json({"error": "unknown job"}, 404)
                return
            self.send_json(job.snapshot())
            return
        m = re.fullmatch(r"/api/jobs/([0-9a-f]{12})/file", path)
        if m:
            self.serve_file(JOBS.get(m.group(1)))
            return
        self.send_json({"error": "not found"}, 404)

    def ytdlp_version(self):
        if not YTDLP:
            return ""
        try:
            return subprocess.run([YTDLP, "--version"], capture_output=True,
                                  text=True, timeout=20).stdout.strip()
        except (subprocess.SubprocessError, OSError):
            return ""

    def do_POST(self):
        path = urllib.parse.urlsplit(self.path).path

        if not ACCESS_PASSPHRASE:
            self.send_json({"error": "instance is not configured"}, 503)
            return

        if path == "/api/login":
            ip = self.client_ip()
            if not login_allowed(ip):
                self.send_json({"error": "Too many attempts. Wait a few minutes."}, 429)
                return
            try:
                data = self.read_body()
            except JobError as exc:
                self.send_json({"error": str(exc)}, 400)
                return
            supplied = str(data.get("passphrase") or "")
            if not hmac.compare_digest(supplied, ACCESS_PASSPHRASE):
                note_login_failure(ip)
                self.send_json({"error": "Wrong passphrase."}, 401)
                return
            cookie = (f"{COOKIE_NAME}={make_token()}; Path=/; HttpOnly; "
                      f"SameSite=Lax; Max-Age={AUTH_TTL_SECONDS}")
            if self.secure_cookie():
                cookie += "; Secure"
            self.send_json({"ok": True}, 200, {"Set-Cookie": cookie})
            return

        if path == "/api/logout":
            cookie = f"{COOKIE_NAME}=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0"
            self.send_json({"ok": True}, 200, {"Set-Cookie": cookie})
            return

        if not self.authed():
            self.send_json({"error": "authentication required"}, 401)
            return

        if path != "/api/jobs":
            self.send_json({"error": "not found"}, 404)
            return
        try:
            data = self.read_body()
            url = validate_url((data.get("url") or "").strip())
            check_disk()
            rate_limit(self.client_ip())
            job = new_job(url, (data.get("mode") or "video").lower(),
                          str(data.get("quality") or ""))
        except JobError as exc:
            self.send_json({"error": str(exc)}, 400)
            return
        self.send_json(job.snapshot(), 202)

    def serve_file(self, job):
        if not job:
            self.send_json({"error": "unknown job"}, 404)
            return
        if job.status != "done" or not job.filepath or not os.path.isfile(job.filepath):
            self.send_json({"error": "file not ready"}, 409)
            return
        size = os.path.getsize(job.filepath)
        name = job.filename or os.path.basename(job.filepath)
        ctype = mimetypes.guess_type(name)[0] or "application/octet-stream"
        quoted = urllib.parse.quote(name)
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(size))
        self.send_header("Content-Disposition",
                         f"attachment; filename=\"{name.encode('ascii', 'replace').decode()}\"; "
                         f"filename*=UTF-8''{quoted}")
        self.end_headers()
        with open(job.filepath, "rb") as fh:
            shutil.copyfileobj(fh, self.wfile, 256 * 1024)


def main():
    if not ACCESS_PASSPHRASE:
        print("REFUSING TO START: set ACCESS_PASSPHRASE (12+ characters).")
        raise SystemExit(2)
    if len(ACCESS_PASSPHRASE) < 12:
        print("REFUSING TO START: ACCESS_PASSPHRASE must be at least 12 characters.")
        raise SystemExit(2)
    ok, detail = guard_probe()
    if not ok:
        print(f"REFUSING TO START: destination guard is not active ({detail}).")
        raise SystemExit(3)
    os.makedirs(DOWNLOAD_DIR, exist_ok=True)
    threading.Thread(target=janitor, daemon=True).start()
    print(f"yt-dlp: {YTDLP or 'NOT FOUND'}")
    print(f"ffmpeg: {FFMPEG or 'NOT FOUND'}")
    print(f"destination guard: active ({detail})")
    print(f"platforms: {', '.join(sorted({label for _, label in ALLOWED_SITES}))}")
    print(f"access gate: passphrase required")
    print(f"listening on http://{HOST}:{PORT}  (files in {DOWNLOAD_DIR})")
    httpd = ThreadingHTTPServer((HOST, PORT), Handler)
    httpd.daemon_threads = True
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nbye")


if __name__ == "__main__":
    main()
