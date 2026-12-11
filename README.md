# Drive Media

Shows the PNG, GIF, JPEG and MP4 files from a public Google Drive folder at http://localhost:3067.

## Run

    docker compose up -d --build

- http://localhost:3067: gallery (click any item to start the slideshow from it)
- http://localhost:3067/slideshow: starts the full-screen slideshow right away (good for a wall screen)
  - Every item stays on screen for at least 10 seconds. `?secs=15` raises that (values under 10 are ignored). Short videos replay until the time is up; longer videos play to the end. Items cross-fade over 1 second (`FADE_MS` in `app/static/index.html`).
  - Keys: ← → to move, Esc to exit. Click the left or right half of the screen to go back or forward.

## How it works

- Re-reads the Drive folder every `REFRESH_SECONDS` (default 60) using Drive's public folder view. No API key needed; the folder must be shared as "Anyone with the link".
- Downloads files into a Docker volume cache and serves them locally. Files deleted from Drive are removed from the cache.
- The page checks for new files every 30 s and updates itself.

Settings are in `docker-compose.yml` (`DRIVE_FOLDER_ID`, `REFRESH_SECONDS`, `RECURSIVE`).

Note: the cache is keyed by file ID. If a file is replaced in place in Drive (a new version under the same ID), run `docker compose down -v && docker compose up -d` to clear the cache.
