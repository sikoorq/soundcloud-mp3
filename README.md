# SoundCloud na MP3

Prosta strona do użytku własnego: wklejasz link do utworu i zapisujesz plik MP3 z okładką, tytułem i autorem. Bez reklam. Działa tylko na Twoim komputerze.

## Uruchomienie

Potrzebny jest [Python](https://www.python.org/downloads/) 3.10 lub nowszy.

- **Windows:** kliknij dwukrotnie `start.bat`.
- **macOS i Linux:** uruchom `./start.sh` w terminalu.

Za pierwszym razem program pobierze potrzebne biblioteki (także ffmpeg). Potem otworzy stronę http://127.0.0.1:8765. Zostaw okno programu otwarte, dopóki z niej korzystasz.

## Ograniczenia

- Obsługuje pojedyncze utwory, nie playlisty ani profile.
- Nie pobierze utworów z DRM ani pełnych wersji utworów, dla których SoundCloud udostępnia tylko zapowiedź (Go+).
- MP3 nie będzie lepszej jakości niż dźwięk udostępniany przez SoundCloud.
- Gdy pobieranie przestanie działać po zmianach w SoundCloudzie, uruchom program ponownie. Przy starcie aktualizuje on yt-dlp.

Regulamin SoundClouda ogranicza pobieranie utworów, przy których autor go nie włączył. Zapisuj muzykę na własny użytek i nie rozpowszechniaj jej dalej.

## Testy

`.venv/bin/python -m unittest` (Windows: `.venv\Scripts\python.exe -m unittest`)
