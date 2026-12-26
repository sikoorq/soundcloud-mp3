"""Konwerter SoundCloud -> MP3 na własny użytek (komputer albo GitHub Codespaces)."""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import uuid
import webbrowser
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import quote, urlsplit

import imageio_ffmpeg
import yt_dlp

HOST, PORT = "127.0.0.1", 8765
INDEX = Path(__file__).with_name("index.html")
WORK = Path(tempfile.mkdtemp(prefix="soundcloud-mp3-"))
JOB_TTL = 3600
MAX_COVER = 10_000_000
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


class Stopped(Exception):
    """Użytkownik zatrzymał pobieranie playlisty."""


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
    """Sprawdza link i zwraca czysty adres utworu lub playlisty."""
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
    # autor/utwór albo autor/sets/playlista, z opcjonalnym s-tokenem (link prywatny)
    size = 3 if len(path) > 2 and path[1] == "sets" else 2
    if (len(path) not in (size, size + 1) or (size == 2 and path[1] in NOT_TRACKS)
            or (len(path) > size and not path[size].startswith("s-"))):
        raise UserError("Podaj link do utworu albo playlisty, nie do profilu.")
    return "https://soundcloud.com/" + "/".join(path)


def base_options():
    return {
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "noplaylist": True,
        "allowed_extractors": ["soundcloud", "soundcloud:set"],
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


def is_playlist(url):
    return "/sets/" in url


def read_playlist(url):
    """Zwraca dane playlisty i listę utworów, bez pobierania."""
    with yt_dlp.YoutubeDL(base_options() | {"extract_flat": True}) as ydl:
        info = ydl.extract_info(url, download=False)
    info["entries"] = [e for e in info.get("entries") or [] if e]
    if not info["entries"]:
        raise UserError("Ta playlista jest pusta albo prywatna.")
    return info


def link_info(url):
    """Dane utworu lub playlisty pokazywane na stronie."""
    playlist = is_playlist(url)
    if playlist:
        info = read_playlist(url)
    else:
        with yt_dlp.YoutubeDL(base_options()) as ydl:
            info = ydl.extract_info(url, download=False)
        check_full(info)
    covers = info.get("thumbnails") or [{}]
    return {
        "title": info.get("title") or "Bez tytułu",
        "artist": info.get("uploader") or "",
        "duration": int(info.get("duration") or 0),
        "cover": info.get("thumbnail") or covers[-1].get("url") or "",
        "count": len(info["entries"]) if playlist else 0,
    }


def safe_name(name):
    name = re.sub(r'[\x00-\x1f\x7f<>:"/\\|?*]', "_", name).strip(" .")
    return name[:150] or "utwor"


def track_name(track):
    return safe_name(" - ".join(filter(None, [track["artist"], track["title"]])))


def fetch_track(url, folder, job, extra=None):
    """Pobiera utwór do folder/audio.mp3 i zwraca jego tytuł i autora."""
    def on_progress(d):
        if job.get("stop"):
            raise Stopped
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
    folder.mkdir()
    with yt_dlp.YoutubeDL(options) as ydl:
        info = ydl.extract_info(url, download=False)
        check_full(info)
        for key, value in (extra or {}).items():
            info[key] = info.get(key) or value
        ydl.process_ie_result(info, download=True)
    if not (folder / "audio.mp3").is_file():
        raise UserError("Konwersja nie utworzyła pliku MP3.")
    # Te same pola, które yt-dlp zapisuje w tagach pliku.
    return {
        "title": info.get("track") or info.get("title") or "Bez tytułu",
        "artist": info.get("artist") or ", ".join(info.get("artists") or []) or info.get("uploader") or "",
    }


def fetch_playlist(url, folder, job):
    """Pobiera utwory po kolei do jednego pliku ZIP. Nieudane pomija."""
    info = read_playlist(url)
    entries = info["entries"]
    width = max(2, len(str(len(entries))))
    job.update(total=len(entries), tracks=[])
    folder.mkdir()
    partial, saved, last_error = folder / "partial.zip", 0, ""
    # MP3 są już skompresowane, więc ZIP tylko je łączy.
    with zipfile.ZipFile(partial, "w", zipfile.ZIP_STORED) as archive:
        for number, entry in enumerate(entries, 1):
            if job.get("stop"):
                break
            job.update(status="downloading", progress=0, current=number)
            track = folder / str(number)
            try:
                names = fetch_track(entry["url"], track, job,
                                    {"album": info.get("title"), "track_number": number})
                name = track_name(names)
                archive.write(track / "audio.mp3", f"{number:0{width}} - {name}.mp3")
                saved += 1
                job["tracks"].append(names)
                print(f"[{number}/{len(entries)}] {name}", flush=True)
            except Stopped:
                break
            except Exception as e:
                last_error = str(e) if isinstance(e, UserError) else explain(e)
                label = entry.get("title") or urlsplit(entry["url"]).path.strip("/")
                job["skipped"] = job["skipped"] + [{"name": f"{number}. {label}", "error": last_error}]
                print(f"[{number}/{len(entries)}] pominięto: {label}", flush=True)
            finally:
                shutil.rmtree(track, ignore_errors=True)
    if not saved:
        raise UserError(last_error or "Zatrzymano, zanim zapisał się pierwszy utwór.")
    partial.rename(folder / "audio.zip")
    job["saved"] = saved
    return safe_name(info.get("title") or "playlista")


def run_job(job_id, url):
    job, folder = jobs[job_id], WORK / job_id
    try:
        if is_playlist(url):
            name, kind = fetch_playlist(url, folder, job), "zip"
        else:
            job["tracks"] = [fetch_track(url, folder, job)]
            name, kind = track_name(job["tracks"][0]), "mp3"
        size = (folder / f"audio.{kind}").stat().st_size
        job.update(status="done", name=f"{name}.{kind}", kind=kind, size=size)
    except UserError as e:
        job.update(status="error", error=str(e))
    except Exception as e:
        job.update(status="error", error=explain(e))
    job["finished"] = time.time()


def ffmpeg_copy(arguments, target, error):
    """Przepisuje MP3 bez ponownej kompresji dźwięku."""
    result = subprocess.run(
        [imageio_ffmpeg.get_ffmpeg_exe(), "-y", "-v", "error", *arguments, "-c", "copy",
         "-map_metadata", "0", "-id3v2_version", "3", "-f", "mp3", str(target)],
        stdin=subprocess.DEVNULL, capture_output=True, timeout=120)
    if result.returncode or not target.is_file():
        raise UserError(error)


def set_cover(mp3, cover, target):
    ffmpeg_copy(["-i", str(mp3), "-f", "mjpeg", "-i", str(cover), "-map", "0:a", "-map", "1:v",
                 "-metadata:s:v", "title=Album cover", "-metadata:s:v", "comment=Cover (front)"],
                target, "Nie udało się wstawić tej okładki. Spróbuj z innym zdjęciem.")


def set_names(mp3, track, target):
    ffmpeg_copy(["-i", str(mp3), "-map", "0", "-metadata", "title=" + track["title"],
                 "-metadata", "artist=" + track["artist"]],
                target, "Nie udało się zapisać nowej nazwy.")


def run_edit(job_id, image=None, tracks=None):
    """Zmienia okładkę albo nazwy w gotowym pliku. Przy błędzie zostaje stary plik."""
    job = jobs[job_id]
    ready = WORK / job_id / f"audio.{job['kind']}"
    temp = WORK / job_id / "edit"
    cover, old, new, result = (temp / n for n in ("cover.jpg", "old.mp3", "new.mp3", "result"))

    def edit(source, number, target):
        if image:
            set_cover(source, cover, target)
        elif tracks[number] != job["tracks"][number]:
            set_names(source, tracks[number], target)
        else:
            shutil.copyfile(source, target)

    try:
        temp.mkdir()
        if image:
            cover.write_bytes(image)
        if job["kind"] == "mp3":
            edit(ready, 0, result)
        else:
            with zipfile.ZipFile(ready) as source, \
                    zipfile.ZipFile(result, "w", zipfile.ZIP_STORED) as archive:
                names = source.namelist()
                for number, name in enumerate(names):
                    with source.open(name) as src, old.open("wb") as dst:
                        shutil.copyfileobj(src, dst)
                    edit(old, number, new)
                    if tracks:
                        name = f"{name.split(' - ')[0]} - {track_name(tracks[number])}.mp3"
                    archive.write(new, name)
                    job["progress"] = int(100 * (number + 1) / len(names))
        result.replace(ready)
        job["size"] = ready.stat().st_size
        if tracks:
            job["tracks"] = tracks
            if job["kind"] == "mp3":
                job["name"] = track_name(tracks[0]) + ".mp3"
    except UserError as e:
        job["edit_error"] = str(e)
    except Exception as e:
        job["edit_error"] = f"Nie udało się zmienić pliku. Szczegóły: {e}"[:300]
    finally:
        shutil.rmtree(temp, ignore_errors=True)
        job.update(status="done", finished=time.time())


def start_edit(job_id, image=None, tracks=None):
    if image is not None and not image.startswith(b"\xff\xd8\xff"):
        raise UserError("Okładka musi być zdjęciem JPG.")
    with jobs_lock:
        job = jobs.get(job_id)
        if not job or job["status"] != "done":
            raise UserError("Plik nie jest gotowy. Pobierz utwór jeszcze raz.")
        if tracks is not None:
            tracks = clean_tracks(tracks, len(job["tracks"]))
        job.pop("finished", None)
        job.update(status="edit", progress=0, edit_error="",
                   step="Zmiana okładki" if image else "Zmiana nazwy")
    threading.Thread(target=run_edit, args=(job_id, image, tracks), daemon=True).start()


def clean_tracks(tracks, count):
    """Sprawdza nazwy wpisane na stronie."""
    if not isinstance(tracks, list) or len(tracks) != count:
        raise UserError("Lista utworów się nie zgadza. Odśwież stronę.")
    result = []
    for track in tracks:
        title, artist = (re.sub(r"[\x00-\x1f\x7f]+", " ", str(track[k])).strip()[:200]
                         for k in ("title", "artist"))
        if not title:
            raise UserError("Tytuł nie może być pusty.")
        result.append({"title": title, "artist": artist})
    return result


def start_job(url):
    now = time.time()
    with jobs_lock:
        for old in [k for k, j in jobs.items()
                    if now - j.get("finished", now) > JOB_TTL]:
            del jobs[old]
            shutil.rmtree(WORK / old, ignore_errors=True)
        job_id = uuid.uuid4().hex
        jobs[job_id] = {"status": "downloading", "progress": 0, "skipped": []}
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
            return self.reply(200, dict(job))
        kind = job.get("kind")
        file = WORK / match[2] / f"audio.{kind}"
        if job["status"] != "done" or not file.is_file():
            return self.reply(404, {"error": "Plik nie jest gotowy."})
        self.send_response(200)
        self.send_header("Content-Type", "audio/mpeg" if kind == "mp3" else "application/zip")
        self.send_header("Content-Length", str(file.stat().st_size))
        self.send_header("Content-Disposition",
                         f"attachment; filename=\"soundcloud.{kind}\"; filename*=UTF-8''"
                         + quote(job["name"], safe=""))
        self.end_headers()
        with file.open("rb") as f:
            shutil.copyfileobj(f, self.wfile)

    def do_POST(self):
        if not self.allowed():
            return self.reply(403, {"error": "Niedozwolone żądanie."})
        try:
            size = int(self.headers.get("Content-Length", 0))
            cover = re.fullmatch(r"/api/cover/([0-9a-f]{32})", self.path)
            rename = re.fullmatch(r"/api/rename/([0-9a-f]{32})", self.path)
            if not 0 < size <= (MAX_COVER if cover or rename else 10_000):
                raise ValueError
            if cover:
                start_edit(cover[1], image=self.rfile.read(size))
                return self.reply(200, {})
            data = json.loads(self.rfile.read(size))
            if rename:
                start_edit(rename[1], tracks=data["tracks"])
                return self.reply(200, {})
            raw = data["url"]
        except UserError as e:
            return self.reply(400, {"error": str(e)})
        except (ValueError, KeyError, TypeError):
            return self.reply(400, {"error": "Niepoprawne żądanie."})
        stop = re.fullmatch(r"/api/stop/([0-9a-f]{32})", self.path)
        if stop and stop[1] in jobs:
            jobs[stop[1]]["stop"] = True
            return self.reply(200, {})
        try:
            if self.path == "/api/info":
                return self.reply(200, link_info(clean_url(raw)))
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
