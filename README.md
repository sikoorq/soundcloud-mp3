# SoundCloud na MP3

Prosta strona do użytku własnego: wklejasz link do utworu albo playlisty i zapisujesz MP3 z okładką, tytułem i autorem. Playlista zapisuje się jako jeden plik ZIP. Bez reklam. Działa na Twoim komputerze albo w prywatnym GitHub Codespaces.

Po pobraniu możesz wybrać **Zmień okładkę** i wstawić własne zdjęcie. Strona przytnie je do kwadratu. Przy playliście trafi ono do wszystkich utworów.

**Zmień nazwę** ustawia tytuł i autora jednocześnie w nazwie pliku i w tagach, które pokazują odtwarzacze (np. Spotify).

## Uruchomienie

Potrzebny jest [Python](https://www.python.org/downloads/) 3.10 lub nowszy.

- **Windows:** kliknij dwukrotnie `start.bat`.
- **macOS i Linux:** uruchom `./start.sh` w terminalu.

Za pierwszym razem program pobierze potrzebne biblioteki (także ffmpeg). Potem otworzy stronę http://127.0.0.1:8765. Zostaw okno programu otwarte, dopóki z niej korzystasz.

### iPad (GitHub Codespaces)

1. Zaloguj się na GitHubie w Safari i otwórz https://codespaces.new/sikoorq/soundcloud-mp3
2. Wybierz **Create codespace** i poczekaj, aż w terminalu pojawi się „Strona działa” z adresem.
3. Otwórz ten adres. Port zostaw prywatny, wtedy stronę widzisz tylko Ty.
4. Po skończeniu zatrzymaj codespace na https://github.com/codespaces, żeby nie zużywać darmowego limitu.

## Ograniczenia

- Obsługuje utwory, playlisty i albumy, nie całe profile.
- Utwory z playlisty, których nie da się pobrać, są pomijane i wypisane na końcu. Przycisk „Zatrzymaj” kończy wcześniej i zostawia to, co już pobrano.
- Nie pobierze utworów z DRM ani pełnych wersji utworów, dla których SoundCloud udostępnia tylko zapowiedź (Go+).
- MP3 nie będzie lepszej jakości niż dźwięk udostępniany przez SoundCloud.
- Gdy pobieranie przestanie działać po zmianach w SoundCloudzie, uruchom program ponownie. Przy starcie aktualizuje on yt-dlp.

Regulamin SoundClouda ogranicza pobieranie utworów, przy których autor go nie włączył. Zapisuj muzykę na własny użytek i nie rozpowszechniaj jej dalej.

## Testy

`.venv/bin/python -m unittest` (Windows: `.venv\Scripts\python.exe -m unittest`)
