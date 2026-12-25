"""Konwerter SoundCloud -> MP3 na własny użytek (komputer albo GitHub Codespaces)."""
import json
import os
import re
import shutil
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import uuid
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import quote, urlsplit

import imageio_ffmpeg
import yt_dlp

HOST, PORT = "127.0.0.1", 8765
INDEX = Path(__file__).with_name("index.html")
WORK = Path(tempfile.mkdtemp(prefix="soundcloud-mp3-"))
JOB_TTL = 3600
TRACK_HOSTS = {"soundcloud.com", "www.soundcloud.com", "m.soundcloud.com"}
NOT_TRACKS = {"sets", "tracks", "albums", "likes", "reposts", "popular-tracks",
              "followers", "following", "comments", "spotlight"}

jobs = {}
jobs_lock = threading.Lock()


def codespace_host(port):
    """Adres strony w GitHub Codespaces albo None na zwykłym komputerze."""
    name = os.environ.get("CODESPACE_NAME")
    domain = os.environ.get("GITHUB_CODESPACES_PORT_FORWARDING_DOMAIN", "app.github.dev")
    return f"{name}-{port}.{domain}" if name else None


class UserError(Exception):
    """Błąd, którego treść pokazujemy użytkownikowi."""


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def expand_short_link(url):
    """Zwraca cel przekierowania linku on.soundcloud.com."""
    try:
        urllib.request.build_opener(NoRedirect).open(url, timeout=15).close()
    except urllib.error.HTTPError as e:
        if e.code in (301, 302, 303, 307, 308) and e.headers.get("Location"):
            return e.headers["Location"]
    except OSError:
        raise UserError("Nie udało się otworzyć skróconego linku.") from None
    raise UserError("Ten skrócony link nie działa.")


def clean_url(raw):
    """Sprawdza link i zwraca czysty adres pojedynczego utworu."""
    raw = raw.strip() if isinstance(raw, str) else ""
    if not raw:
        raise UserError("Wklej link do utworu.")
    if "://" not in raw:
        raw = "https://" + raw
    try:
        parts = urlsplit(raw)
        host = parts.hostname
    except ValueError:
        raise UserError("To nie wygląda na poprawny link.") from None
    if host == "on.soundcloud.com":
        try:
            parts = urlsplit(expand_short_link("https://on.soundcloud.com" + quote(parts.path)))
            host = parts.hostname
        except ValueError:
            raise UserError("Ten skrócony link nie działa.") from None
    if parts.scheme not in ("http", "https") or host not in TRACK_HOSTS:
        raise UserError("To nie jest link z soundcloud.com.")
    path = [p for p in parts.path.split("/") if p]
    # autor/utwór albo autor/utwór/s-token (link prywatny)
    if (len(path) not in (2, 3) or path[1] in NOT_TRACKS
            or (len(path) == 3 and not path[2].startswith("s-"))):
        raise UserError("Podaj link do pojedynczego utworu, nie do profilu ani playlisty.")
    return "https://soundcloud.com/" + "/".join(path)


def base_options():
    return {
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "noplaylist": True,
        "allowed_extractors": ["soundcloud"],
        "ffmpeg_location": imageio_ffmpeg.get_ffmpeg_exe(),
        "socket_timeout": 20,
        "format": "bestaudio/best",
    }


def explain(error):
    text = re.sub(r"\x1b\[[0-9;]*m", "", str(error))
    low = text.lower()
    if "drm" in low:
        return "Ten utwór jest zabezpieczony (DRM) i nie da się go zapisać."
    if "404" in low:
        return "Nie znaleziono utworu. Mógł zostać usunięty albo jest prywatny."
    if "geo" in low or "not available in your country" in low:
        return "Ten utwór nie jest dostępny w Twoim kraju."
    if any(s in low for s in ("resolve", "timed out", "connection", "proxy", "tunnel")):
        return "Brak połączenia z SoundCloudem. Sprawdź internet i spróbuj ponownie."
    return ("Nie udało się pobrać utworu. Uruchom program ponownie, żeby zaktualizować "
            "yt-dlp. Szczegóły: " + text[:300])


def check_full(info):
    if "preview" in (info.get("format_id") or ""):
        raise UserError("SoundCloud udostępnia tylko 30-sekundową zapowiedź tego utworu (Go+).")


def track_info(url):
    with yt_dlp.YoutubeDL(base_options()) as ydl:
        info = ydl.extract_info(url, download=False)
    check_full(info)
    return {
        "title": info.get("title") or "Bez tytułu",
        "artist": info.get("uploader") or "",
        "duration": int(info.get("duration") or 0),
        "cover": info.get("thumbnail") or "",
    }


def safe_name(name):
    name = re.sub(r'[\x00-\x1f\x7f<>:"/\\|?*]', "_", name).strip(" .")
    return (name[:150] or "utwor") + ".mp3"


def run_job(job_id, url):
    job, folder = jobs[job_id], WORK / job_id

    def on_progress(d):
        total = d.get("total_bytes") or d.get("total_bytes_estimate")
        if d["status"] == "downloading" and total:
            job["progress"] = min(99, int(100 * d.get("downloaded_bytes", 0) / total))
        elif d["status"] == "finished":
            job.update(status="converting", progress=100)

    options = base_options() | {
        "outtmpl": str(folder / "audio.%(ext)s"),
        "progress_hooks": [on_progress],
        "writethumbnail": True,
        "postprocessors": [
            {"key": "FFmpegExtractAudio", "preferredcodec": "mp3", "preferredquality": "192"},
            {"key": "FFmpegMetadata"},
            {"key": "EmbedThumbnail"},
        ],
    }
    try:
        folder.mkdir()
        with yt_dlp.YoutubeDL(options) as ydl:
            info = ydl.extract_info(url, download=False)
            check_full(info)
            ydl.process_ie_result(info, download=True)
        file = folder / "audio.mp3"
        if not file.is_file():
            raise UserError("Konwersja nie utworzyła pliku MP3.")
        name = " - ".join(filter(None, [info.get("uploader"), info.get("title")]))
        job.update(status="done", name=safe_name(name), size=file.stat().st_size)
    except UserError as e:
        job.update(status="error", error=str(e))
    except Exception as e:
        job.update(status="error", error=explain(e))


def start_job(url):
    now = time.time()
    with jobs_lock:
        for old in [k for k, j in jobs.items()
                    if now - j["created"] > JOB_TTL and j["status"] in ("done", "error")]:
            del jobs[old]
            shutil.rmtree(WORK / old, ignore_errors=True)
        job_id = uuid.uuid4().hex
        jobs[job_id] = {"status": "downloading", "progress": 0, "created": now}
    threading.Thread(target=run_job, args=(job_id, url), daemon=True).start()
    return job_id


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def allowed(self):
        # Chroni przed wywołaniami z innych stron otwartych w przeglądarce.
        port = self.server.server_port
        hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
        origins = {"http://" + h for h in hosts}
        public = codespace_host(port)
        if public:
            hosts.add(public)
            origins |= {"https://" + h for h in hosts}
        origin = self.headers.get("Origin")
        return self.headers.get("Host") in hosts and (origin is None or origin in origins)

    def reply(self, code, body, kind="application/json"):
        if not isinstance(body, bytes):
            body = json.dumps(body, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", kind + "; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if not self.allowed():
            return self.reply(403, {"error": "Niedozwolone żądanie."})
        path = urlsplit(self.path).path
        if path == "/":
            return self.reply(200, INDEX.read_bytes(), "text/html")
        match = re.fullmatch(r"/api/(job|file)/([0-9a-f]{32})", path)
        job = jobs.get(match[2]) if match else None
        if not job:
            return self.reply(404, {"error": "Nie znaleziono."})
        if match[1] == "job":
            return self.reply(200, job)
        file = WORK / match[2] / "audio.mp3"
        if job["status"] != "done" or not file.is_file():
            return self.reply(404, {"error": "Plik nie jest gotowy."})
        self.send_response(200)
        self.send_header("Content-Type", "audio/mpeg")
        self.send_header("Content-Length", str(file.stat().st_size))
        self.send_header("Content-Disposition",
                         "attachment; filename=\"utwor.mp3\"; filename*=UTF-8''"
                         + quote(job["name"], safe=""))
        self.end_headers()
        with file.open("rb") as f:
            shutil.copyfileobj(f, self.wfile)

    def do_POST(self):
        if not self.allowed():
            return self.reply(403, {"error": "Niedozwolone żądanie."})
        try:
            size = int(self.headers.get("Content-Length", 0))
            if not 0 < size <= 10_000:
                raise ValueError
            raw = json.loads(self.rfile.read(size))["url"]
        except (ValueError, KeyError, TypeError):
            return self.reply(400, {"error": "Niepoprawne żądanie."})
        try:
            if self.path == "/api/info":
                return self.reply(200, track_info(clean_url(raw)))
            if self.path == "/api/convert":
                return self.reply(200, {"id": start_job(clean_url(raw))})
        except UserError as e:
            return self.reply(400, {"error": str(e)})
        except Exception as e:
            return self.reply(502, {"error": explain(e)})
        self.reply(404, {"error": "Nie znaleziono."})


def main():
    public = codespace_host(PORT)
    address = f"https://{public}" if public else f"http://{HOST}:{PORT}"
    try:
        server = ThreadingHTTPServer((HOST, PORT), Handler)
    except OSError:
        sys.exit(f"Port {PORT} jest zajęty. Program może już działać: {address}")
    print(f"Strona działa: {address}\nZostaw to okno otwarte. Ctrl+C kończy program.")
    if not public:
        webbrowser.open(address)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        shutil.rmtree(WORK, ignore_errors=True)


if __name__ == "__main__":
    main()
