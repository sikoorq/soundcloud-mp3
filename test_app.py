import functools
import http.client
import io
import json
import subprocess
import tempfile
import threading
import time
import unittest
import zipfile
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

import app


class Quiet(SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


def serve(handler):
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


class Links(unittest.TestCase):
    def test_good(self):
        want = "https://soundcloud.com/autor/utwor"
        for url in (want, "soundcloud.com/autor/utwor?in=x/sets/y", "http://m.soundcloud.com/autor/utwor/"):
            self.assertEqual(app.clean_url(url), want)
        self.assertEqual(app.clean_url(want + "/s-abc"), want + "/s-abc")
        playlist = "https://soundcloud.com/autor/sets/lista"
        for url in (playlist, playlist + "/s-abc"):
            self.assertEqual(app.clean_url(url + "?si=1"), url)

    def test_bad(self):
        for url in ("", None, "https://example.com/a/b", "https://soundcloud.com.evil.com/a/b",
                    "https://soundcloud.com@evil.com/a/b", "file:///etc/passwd", "http://[x",
                    "https://soundcloud.com/autor", "https://soundcloud.com/autor/sets",
                    "https://soundcloud.com/autor/sets/lista/cos",
                    "https://soundcloud.com/autor/likes"):
            with self.subTest(url), self.assertRaises(app.UserError):
                app.clean_url(url)

    def test_short(self):
        with mock.patch.object(app, "expand_short_link", return_value="https://soundcloud.com/a/b?x=1"):
            self.assertEqual(app.clean_url("https://on.soundcloud.com/abc"), "https://soundcloud.com/a/b")
        with mock.patch.object(app, "expand_short_link", return_value="https://evil.com/a/b"):
            with self.assertRaises(app.UserError):
                app.clean_url("https://on.soundcloud.com/abc")

    def test_preview(self):
        with self.assertRaises(app.UserError):
            app.check_full({"format_id": "http_mp3_preview"})


class Server(unittest.TestCase):
    def setUp(self):
        self.server = serve(app.Handler)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def call(self, method, path, body=None, headers=None, raw=None):
        c = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=30)
        c.request(method, path, json.dumps(body) if body is not None else raw, headers or {})
        r = c.getresponse()
        data = r.read()
        c.close()
        return r, data

    def test_foreign_site_blocked(self):
        for headers in ({"Host": "evil.com"}, {"Origin": "https://evil.com"}):
            self.assertEqual(self.call("POST", "/api/convert", {"url": "x"}, headers)[0].status, 403)

    def test_codespaces(self):
        port = self.server.server_port
        public = f"moj-kod-{port}.app.github.dev"
        env = {"CODESPACE_NAME": "moj-kod",
               "GITHUB_CODESPACES_PORT_FORWARDING_DOMAIN": "app.github.dev"}
        for host in (public, f"localhost:{port}"):
            headers = {"Host": host, "Origin": "https://" + public}
            self.assertEqual(self.call("POST", "/api/info", {}, headers)[0].status, 403)
            with mock.patch.dict(app.os.environ, env):
                self.assertEqual(self.call("POST", "/api/info", {}, headers)[0].status, 400)
                headers["Origin"] = "https://inny-8765.app.github.dev"
                self.assertEqual(self.call("POST", "/api/info", {}, headers)[0].status, 403)

    def test_bad_requests(self):
        for body in ([], {}, "x"):
            self.assertEqual(self.call("POST", "/api/info", body)[0].status, 400)

    def playlist_job(self, fetch):
        entries = [{"url": f"https://soundcloud.com/a/{n}"} for n in "123"]
        with mock.patch.object(app, "read_playlist", return_value={"title": "Lista", "entries": entries}), \
                mock.patch.object(app, "fetch_track", fetch), mock.patch("builtins.print"):
            job_id = "a" * 32
            job = app.jobs[job_id] = {"status": "downloading", "progress": 0, "skipped": []}
            self.addCleanup(app.shutil.rmtree, app.WORK / job_id, True)
            app.run_job(job_id, "https://soundcloud.com/a/sets/b")
        return job_id, job

    def test_playlist_skips_broken(self):
        def fetch(url, folder, job, extra):
            folder.mkdir()
            if url.endswith("2"):
                raise app.UserError("Zapowiedź")
            (folder / "audio.mp3").write_bytes(b"mp3")
            return {"title": "Ten sam tytuł", "artist": ""}
        job_id, job = self.playlist_job(fetch)
        self.assertEqual((job["status"], job["saved"], len(job["skipped"])), ("done", 2, 1), job)
        r, data = self.call("GET", "/api/file/" + job_id)
        self.assertEqual(r.getheader("Content-Type"), "application/zip")
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            self.assertEqual(z.namelist(), ["01 - Ten sam tytuł.mp3", "03 - Ten sam tytuł.mp3"])

    def test_playlist_stop(self):
        def fetch(url, folder, job, extra):
            folder.mkdir()
            (folder / "audio.mp3").write_bytes(b"mp3")
            self.assertEqual(self.call("POST", "/api/stop/" + "a" * 32, {"url": ""})[0].status, 200)
            return {"title": "Utwór", "artist": ""}
        _, job = self.playlist_job(fetch)
        self.assertEqual((job["status"], job["saved"]), ("done", 1), job)

    def test_playlist_all_broken(self):
        def fetch(url, folder, job, extra):
            raise app.UserError("Zapowiedź")
        _, job = self.playlist_job(fetch)
        self.assertEqual((job["status"], job["error"]), ("error", "Zapowiedź"))

    def test_conversion(self):
        """Prawdziwe yt-dlp i ffmpeg, ale plik źródłowy z lokalnego serwera."""
        with tempfile.TemporaryDirectory() as d:
            ffmpeg = app.imageio_ffmpeg.get_ffmpeg_exe()
            subprocess.run([ffmpeg, "-v", "error", "-f", "lavfi", "-i", "sine=duration=3",
                            str(Path(d, "tone.wav"))], check=True)
            subprocess.run([ffmpeg, "-v", "error", "-f", "lavfi", "-i", "color=red:s=200x200",
                            "-frames:v", "1", str(Path(d, "cover.jpg"))], check=True)
            files = serve(functools.partial(Quiet, directory=d))
            self.addCleanup(files.server_close)
            self.addCleanup(files.shutdown)
            root = f"http://127.0.0.1:{files.server_port}/"
            info = {"id": "1", "title": "Żółć / test", "uploader": "Autor", "ext": "wav",
                    "url": root + "tone.wav", "thumbnail": root + "cover.jpg",
                    "extractor": "soundcloud", "extractor_key": "Soundcloud"}

            def fake(ydl, url, download=True):
                return ydl.process_ie_result(dict(info), download=download)

            with mock.patch.object(app.yt_dlp.YoutubeDL, "extract_info", fake):
                _, data = self.call("POST", "/api/convert", {"url": "https://soundcloud.com/a/b"})
                job_id = json.loads(data)["id"]
                for _ in range(150):
                    job = json.loads(self.call("GET", "/api/job/" + job_id)[1])
                    if job["status"] in ("done", "error"):
                        break
                    time.sleep(0.2)
            self.assertEqual(job["status"], "done", job)
            r, mp3 = self.call("GET", "/api/file/" + job_id)
            self.assertEqual(r.getheader("Content-Type"), "audio/mpeg")
            self.assertIn("%C5%BB%C3%B3%C5%82%C4%87%20_%20test.mp3", r.getheader("Content-Disposition"))
            Path(d, "out.mp3").write_bytes(mp3)
            probe = subprocess.run([ffmpeg, "-i", str(Path(d, "out.mp3"))], capture_output=True).stderr.decode()
            for text in ("Audio: mp3", "attached pic", "Żółć / test", "Autor", "00:00:03"):
                self.assertIn(text, probe)
            self.check_covers(Path(d), ffmpeg, job_id, mp3)

    def change_cover(self, job_id, image):
        return self.edit("cover", job_id, raw=image)

    def edit(self, action, job_id, **kwargs):
        r, data = self.call("POST", f"/api/{action}/{job_id}", **kwargs)
        self.assertEqual(r.status, 200, data)
        for _ in range(100):
            if app.jobs[job_id]["status"] == "done":
                return app.jobs[job_id]["edit_error"]
            time.sleep(0.1)
        self.fail("Zmiana trwa za długo")

    def check_covers(self, d, ffmpeg, job_id, mp3):
        subprocess.run([ffmpeg, "-v", "error", "-f", "lavfi", "-i", "color=blue:s=320x320",
                        "-frames:v", "1", str(d / "new.jpg")], check=True)
        image = (d / "new.jpg").read_bytes()

        def probe(data):
            (d / "probe.mp3").write_bytes(data)
            return subprocess.run([ffmpeg, "-i", str(d / "probe.mp3")], capture_output=True).stderr.decode()

        self.assertEqual(self.call("POST", "/api/cover/" + job_id, raw=b"GIF89a")[0].status, 400)
        self.assertTrue(self.change_cover(job_id, b"\xff\xd8\xffzepsute"))
        self.assertEqual(self.call("GET", "/api/file/" + job_id)[1], mp3)
        self.assertFalse(self.change_cover(job_id, image))
        text = probe(self.call("GET", "/api/file/" + job_id)[1])
        for part in ("320x320", "attached pic", "Żółć / test", "Autor", "00:00:03"):
            self.assertIn(part, text)
        self.assertEqual(text.count("Video:"), 1)

        zip_id = "b" * 32
        (app.WORK / zip_id).mkdir()
        self.addCleanup(app.shutil.rmtree, app.WORK / zip_id, True)
        with zipfile.ZipFile(app.WORK / zip_id / "audio.zip", "w") as z:
            for name in ("01 - Żółć.mp3", "02 - B.mp3"):
                z.writestr(name, mp3)
        app.jobs[zip_id] = {"status": "done", "kind": "zip", "name": "x.zip",
                            "tracks": [{"title": "Żółć / test", "artist": "Autor"} for _ in "12"]}
        self.assertFalse(self.change_cover(zip_id, image))
        with zipfile.ZipFile(io.BytesIO(self.call("GET", "/api/file/" + zip_id)[1])) as z:
            self.assertEqual(z.namelist(), ["01 - Żółć.mp3", "02 - B.mp3"])
            for name in z.namelist():
                self.assertIn("320x320", probe(z.read(name)))
        self.check_names(probe, job_id, zip_id)

    def check_names(self, probe, job_id, zip_id):
        new = {"title": "Nowy = tytuł: ąę", "artist": "Ktoś / Inny"}
        for bad in ([], [new, new], [{"title": " ", "artist": ""}], [{}], "x"):
            self.assertEqual(self.call("POST", "/api/rename/" + job_id, {"tracks": bad})[0].status, 400)
        self.assertFalse(self.edit("rename", job_id, body={"tracks": [new]}))
        self.assertEqual(app.jobs[job_id]["name"], "Ktoś _ Inny - Nowy = tytuł_ ąę.mp3")
        text = probe(self.call("GET", "/api/file/" + job_id)[1])
        for part in (new["title"], new["artist"], "attached pic", "320x320", "Audio: mp3"):
            self.assertIn(part, text)
        self.assertNotIn("Żółć", text)

        same = app.jobs[zip_id]["tracks"][0]
        self.assertFalse(self.edit("rename", zip_id, body={"tracks": [same, new]}))
        with zipfile.ZipFile(io.BytesIO(self.call("GET", "/api/file/" + zip_id)[1])) as z:
            self.assertEqual(z.namelist(), ["01 - Autor - Żółć _ test.mp3",
                                            "02 - Ktoś _ Inny - Nowy = tytuł_ ąę.mp3"])
            self.assertIn("Żółć / test", probe(z.read(z.namelist()[0])))
            self.assertIn(new["title"], probe(z.read(z.namelist()[1])))


if __name__ == "__main__":
    unittest.main()
