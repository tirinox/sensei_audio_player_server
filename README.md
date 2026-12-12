# Sensei Audio Player — server

Django backend of a phrase-by-phrase Japanese listening player.
Students log in with an access code and get the textbooks and tracks granted to them.

Content: textbook → chapter → track (MP3) → segments (phrase start/end in ms, text with `[漢字](かんじ)` furigana).
The database and the audio live in `DATA_DIR` (default `./data`), never in git.

## Run locally

```bash
uv sync
export DEBUG=1
uv run python manage.py migrate
uv run python manage.py createsuperuser
uv run python manage.py runserver
```

- API and its docs: http://127.0.0.1:8000/api/docs
- Admin (temporary, to create students and their codes): http://127.0.0.1:8000/admin/
- Tests: `DEBUG=1 uv run python manage.py test`

## Import the old audio DB

The old pipeline keeps the DB as folders: `<CODE>/lb_*.mp3` + `lb_*.mp3_segments.json`.

```bash
uv run python manage.py audio_mapping /path/to/audio_db data/mapping.csv
# edit data/mapping.csv: textbook, chapter, title; row order = display order; delete a row to skip the file
uv run python manage.py import_audio /path/to/audio_db data/mapping.csv
```

Re-running the import updates tracks by their source file and rewrites their segments.

## API

| | |
|---|---|
| `POST /api/login {"code": "..."}` | session cookie |
| `POST /api/logout` | |
| `GET /api/me` | |
| `GET /api/library` | textbooks → chapters → tracks available to the student |
| `GET /api/tracks/{id}` | track with segments and `audio_url` |
| `GET /api/tracks/{id}/audio` | MP3 |

The session is a cookie, so the client must be served from the same domain as the API.

## Environment

| Variable | |
|---|---|
| `DEBUG` | `1` for development |
| `SECRET_KEY` | required without `DEBUG` |
| `ALLOWED_HOSTS` | comma-separated, default `localhost,127.0.0.1` |
| `DATA_DIR` | database and media, default `./data` |
| `AUDIO_X_ACCEL` | `1`: nginx sends the MP3 (`X-Accel-Redirect` to `/protected-media/`) |

nginx for `AUDIO_X_ACCEL=1`:

```nginx
location /protected-media/ {
    internal;
    alias /path/to/data/media/;
}
```
