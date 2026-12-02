"""YouTube Music as a connected service: a profile's own playlists, Liked Music and library.

YouTube Music has no official API, so this goes through the unofficial ytmusicapi library, signed in with the
request headers of a browser tab that's signed in to music.youtube.com. Those headers hold the person's whole
Google session cookie, so they're kept like the Apple Music key: one file per profile, readable only by the
app, never in the database, a page, or a log.

Everything that talks to YouTube Music goes through call(), which turns the library's errors into three the
rest of the app can act on: SignedOut (paste fresh headers), Temporary (try again later) and Refused.
"""
import json
import logging
import os
import re
import threading
import time

from . import db
from .config import Config

log = logging.getLogger(__name__)

LIKED = "LM"                       # YouTube Music's own ID for Liked Music
LIBRARY = "library"                # every song saved to the library, as one playlist
ORIGIN = "https://music.youtube.com"
KEEP = ("cookie", "authorization", "x-goog-authuser", "x-goog-pageid", "user-agent")
NEEDED_COOKIE = "__Secure-3PAPISID"
CHECK_EVERY = 600                  # seconds a passed sign-in check is trusted
# Entries that are music: catalog songs, official music videos, and the person's own uploads.
SONG_TYPES = {"MUSIC_VIDEO_TYPE_ATV", "MUSIC_VIDEO_TYPE_OMV", "MUSIC_VIDEO_TYPE_PRIVATELY_OWNED_TRACK"}

_checked: dict[tuple, float] = {}
_signed_out: set[int] = set()      # profiles whose saved sign-in YouTube Music last refused


class YTMusicError(Exception):
    pass


class BadPaste(YTMusicError):
    """What was pasted isn't a usable sign-in."""


class SignedOut(YTMusicError):
    """YouTube Music no longer accepts the saved sign-in."""


class Temporary(YTMusicError):
    """YouTube Music didn't answer properly; trying again later may work."""


class Refused(YTMusicError):
    """YouTube Music understood the request and said no."""


SIGNED_OUT = "YouTube Music signed you out. Paste fresh headers on your Profiles page."


# ------------------------------------------------------------------ the pasted headers

_ONE_LINE = re.compile(r"^(:?[A-Za-z][A-Za-z0-9-]*):\s+(\S.*)$")
_NAME = re.compile(r"^:?[a-z][a-z0-9-]*:?$")


def parse_headers(text: str) -> dict:
    """The headers worth keeping from a browser's "copy request headers".

    Firefox copies "name: value" lines. Chrome copies each name and its value on separate lines, with
    pseudo-headers such as ":method" first. Both are read. Raises BadPaste when there's no session cookie."""
    lines = [l.strip() for l in (text or "").splitlines()]
    found: dict[str, str] = {}
    i = 0
    while i < len(lines):
        line = lines[i]
        m = _ONE_LINE.match(line)
        if m:
            found[m.group(1).lower()] = m.group(2).strip()
            i += 1
        elif _NAME.match(line.lower()) and i + 1 < len(lines):
            found[line.lower().rstrip(":")] = lines[i + 1]
            i += 2
        else:
            i += 1
    kept = {k: found[k] for k in KEEP if found.get(k)}
    if "cookie" not in kept:
        raise BadPaste("That doesn't include a cookie header. Copy the request headers of a request to "
                       "music.youtube.com while you're signed in.")
    if NEEDED_COOKIE not in kept["cookie"]:
        raise BadPaste("The cookie has no Google sign-in in it. Sign in to music.youtube.com in that browser, "
                       "then copy the headers again.")
    kept.setdefault("x-goog-authuser", "0")
    # ytmusicapi works out a fresh authorization for each request, but only treats the headers as a browser
    # sign-in when one is present.
    kept.setdefault("authorization", "SAPISIDHASH 0_0")
    return kept


def _saved(cfg: Config) -> dict | None:
    try:
        return json.loads(cfg.ytmusic_headers_file.read_text())
    except (OSError, ValueError):
        return None


def connected(cfg: Config) -> bool:
    return cfg.ytmusic_headers_file.exists()


def account(cfg: Config) -> dict:
    """The connected account as it was when it connected: {"name", "handle", "brand"}; {} when not connected."""
    s = _saved(cfg) or {}
    return {"name": s.get("account"), "handle": s.get("handle"), "brand": "x-goog-pageid" in (s.get("headers") or {})} if s else {}


def is_brand(cfg: Config) -> bool:
    """A brand account (a channel separate from the person's Google profile). Google doesn't allow music
    uploads on these."""
    return bool(account(cfg).get("brand"))


def _api(headers: dict):
    """A ytmusicapi client for these headers. One per job: the library's clients aren't made to be shared."""
    from ytmusicapi import YTMusic
    full = {**headers, "origin": ORIGIN, "x-origin": ORIGIN, "content-type": "application/json", "accept": "*/*"}
    return YTMusic(json.dumps(full))


def _search_api():
    """A client with no sign-in, for searching. Signed-in search is ranked by the account's taste and often
    leaves the exact song out: on 2026-12-02 the same four queries found the song first signed out, and not
    at all signed in. So the app searches signed out and uses the sign-in only to act."""
    from ytmusicapi import YTMusic
    return YTMusic()


def call(fn, *args, **kw):
    """Run one ytmusicapi call, turning its errors into SignedOut, Temporary or Refused."""
    import requests
    from ytmusicapi.exceptions import YTMusicError as LibError, YTMusicServerError, YTMusicUserError
    try:
        return fn(*args, **kw)
    except YTMusicServerError as e:
        msg = str(e)
        if re.search(r"HTTP 40[13]\b", msg):
            raise SignedOut(SIGNED_OUT) from e
        if re.search(r"HTTP (429|5\d\d)\b", msg):
            raise Temporary(f"YouTube Music didn't answer ({msg[:80]}). Try again in a while.") from e
        raise Refused(f"YouTube Music refused the request: {msg[:160]}") from e
    except YTMusicUserError as e:
        raise Refused(str(e)[:200]) from e
    except (ValueError, KeyError, IndexError, TypeError) as e:
        # A sign-in YouTube Music doesn't accept often shows as an answer the library can't read.
        raise Temporary(f"YouTube Music sent an answer the app couldn't read ({type(e).__name__}).") from e
    except LibError as e:
        raise Temporary(str(e)[:200]) from e
    except requests.RequestException as e:
        raise Temporary(f"Couldn't reach YouTube Music: {type(e).__name__}") from e


def _who(api) -> dict:
    """The signed-in account, or SignedOut when the sign-in isn't accepted."""
    try:
        info = call(api.get_account_info) or {}
    except Temporary as e:
        raise SignedOut(SIGNED_OUT) from e      # this call answers for any working sign-in
    if not info.get("accountName"):
        raise SignedOut(SIGNED_OUT)
    return info


def connect(cfg: Config, text: str) -> dict:
    """Check pasted headers with YouTube Music and, only when they work, save them for this profile.
    Returns the account: {"name", "handle", "brand"}."""
    headers = parse_headers(text)
    try:
        info = _who(_api(headers))
    except SignedOut as e:
        raise BadPaste("YouTube Music didn't accept that sign-in. Make sure you're signed in to music.youtube.com "
                       "in that browser, reload the page, and copy the headers of a new request.") from e
    cfg.profile_dir.mkdir(parents=True, exist_ok=True)
    fd = os.open(cfg.ytmusic_headers_file, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump({"headers": headers, "account": info.get("accountName"), "handle": info.get("channelHandle"),
                   "connected_at": time.time()}, f)
    os.chmod(cfg.ytmusic_headers_file, 0o600)
    _checked[(cfg.profile, cfg.ytmusic_headers_file.stat().st_mtime)] = time.time()
    _signed_out.discard(cfg.profile)
    return account(cfg)


def disconnect(cfg: Config) -> None:
    cfg.ytmusic_headers_file.unlink(missing_ok=True)
    _signed_out.discard(cfg.profile)


def needs_reconnect(cfg: Config) -> bool:
    """Whether the last check found the saved sign-in refused. Costs no request, so every page can ask."""
    return cfg.profile in _signed_out and connected(cfg)


def api(cfg: Config):
    """A client for the profile's saved sign-in. Raises SignedOut when the profile isn't connected."""
    s = _saved(cfg)
    if not s or not s.get("headers"):
        raise SignedOut("YouTube Music isn't connected. Connect it on your Profiles page.")
    return _api(s["headers"])


def check(cfg: Config, force: bool = False) -> bool:
    """Whether the saved sign-in still works. A pass is trusted for CHECK_EVERY seconds; a failure isn't
    remembered, so reconnecting shows at once."""
    if not connected(cfg):
        return False
    key = (cfg.profile, cfg.ytmusic_headers_file.stat().st_mtime)
    if not force and time.time() - _checked.get(key, 0) < CHECK_EVERY:
        return True
    try:
        _who(api(cfg))
    except SignedOut:
        _checked.pop(key, None)
        _signed_out.add(cfg.profile)
        return False
    _checked[key] = time.time()
    _signed_out.discard(cfg.profile)
    return True


def require(cfg: Config) -> None:
    """Before a job: stop with SignedOut when the sign-in is gone."""
    if not check(cfg, force=True):
        raise SignedOut(SIGNED_OUT if connected(cfg) else "YouTube Music isn't connected. Connect it on your Profiles page.")


# ------------------------------------------------------------------ reading

def _thumb(item: dict) -> str | None:
    thumbs = item.get("thumbnails") or []
    return thumbs[-1].get("url") if thumbs else None


def track_song(t: dict) -> dict | None:
    """A playlist or library entry as a song, in the shape and with the key of songs from YouTube playlist
    links, so one song is one song wherever it came from. None for podcast episodes, other videos, and
    entries that can't be played."""
    vid = t.get("videoId")
    if not vid or t.get("isAvailable") is False or (t.get("videoType") or "MUSIC_VIDEO_TYPE_ATV") not in SONG_TYPES:
        return None
    names = [a.get("name") for a in t.get("artists") or [] if a.get("name")]
    secs = t.get("duration_seconds")
    album = (t.get("album") or {}).get("name") if isinstance(t.get("album"), dict) else None
    return {
        "key": f"youtube:{vid}", "title": (t.get("title") or "").strip(), "artist": ", ".join(names) or None,
        "album": album, "album_artist": None, "isrc": None,
        "content_rating": "explicit" if t.get("isExplicit") else None,
        # An official music video often runs longer than the song, so its length can't pick the right file.
        "duration_ms": int(secs * 1000) if secs and t.get("videoType") != "MUSIC_VIDEO_TYPE_OMV" else None,
        "artwork_url": _thumb(t) or f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg",
        "url": f"https://www.youtube.com/watch?v={vid}",
    }


class Client:
    """A playlist source like apple.Client and spotify.Client, for the profile's YouTube Music account."""

    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.skipped = 0             # entries of the last playlist read that aren't songs

    def __enter__(self):
        self.yt = api(self.cfg)
        return self

    def __exit__(self, *exc):
        pass

    def playlists(self) -> list[dict]:
        out = [{"remote_id": LIKED, "name": "Liked Music", "readable": True, "note": "Songs you gave a thumbs up"},
               {"remote_id": LIBRARY, "name": "YouTube Music library", "readable": True,
                "note": "Every song saved to your library"}]
        rest = []
        for p in call(self.yt.get_library_playlists, limit=None) or []:
            pid = p.get("playlistId")
            if not pid or pid in (LIKED, "SE"):          # SE: Episodes for Later
                continue
            count = p.get("count")
            rest.append({"remote_id": pid, "name": p.get("title") or "?", "readable": True,
                         "note": f"{count} songs" if count not in (None, "") else "", "image": _thumb(p)})
        return out + sorted(rest, key=lambda p: p["name"].casefold())

    def playlist_name(self, remote_id: str) -> str:
        if remote_id == LIKED:
            return "Liked Music"
        if remote_id == LIBRARY:
            return "YouTube Music library"
        return (call(self.yt.get_playlist, remote_id, limit=1) or {}).get("title") or remote_id

    def playlist_tracks(self, remote_id: str) -> list[dict]:
        if remote_id == LIBRARY:
            tracks = call(self.yt.get_library_songs, limit=None) or []
        elif remote_id == LIKED:
            tracks = (call(self.yt.get_liked_songs, limit=None) or {}).get("tracks") or []
        else:
            tracks = (call(self.yt.get_playlist, remote_id, limit=None) or {}).get("tracks") or []
        songs = [track_song(t) for t in tracks if t]
        self.skipped = sum(1 for s in songs if s is None)
        if not tracks:
            # An empty answer can be a dead sign-in rather than an empty playlist.
            require(self.cfg)
        return [s for s in songs if s]


# ------------------------------------------------------------------ matching and copies

PACE = 0.4                         # seconds between searches; the spike ran 250 at this pace with no refusals
ADD_BATCH = 100
SETTLE = 2.0                       # seconds before reading a playlist back after changing it


def _result(r: dict) -> dict:
    """A search result in the shape the copy pages use for every service."""
    secs = r.get("duration_seconds")
    return {"id": r.get("videoId"), "title": r.get("title"),
            "artist": ", ".join(a.get("name") for a in r.get("artists") or [] if a.get("name")),
            "album": (r.get("album") or {}).get("name") if isinstance(r.get("album"), dict) else None,
            "duration_ms": int(secs * 1000) if secs else None, "explicit": bool(r.get("isExplicit")),
            "art": _thumb(r), "preview": None, "url": f"https://music.youtube.com/watch?v={r.get('videoId')}"}


UPLOAD_TYPES = (".mp3", ".m4a", ".flac", ".ogg", ".wma")
UPLOAD_MAX = 300 * 1024 * 1024
UPLOAD_WAIT = 120                  # seconds to wait for an uploaded song to show up in the account
UPLOAD_POLL = 5
RETRY_FAILED = 30 * 86400          # a song that couldn't be added is tried again after this
RETRY_BUSY = 3600                  # ... or after this, when YouTube Music was only busy
BUSY = "YouTube Music was busy"    # how a temporary refusal is recorded
BUSY_WAITS = (5, 20, 60)           # seconds before asking again after a 5xx answer to an upload
FIRST_UPLOAD = ("If this account has never uploaded music, upload one song at music.youtube.com first "
                "(your picture, then Upload music) to accept Google's upload policy, then try again.")
NO_BRAND_UPLOADS = "Google doesn't allow music uploads on this kind of account (a brand account)."


def recorded(profile: int) -> dict[str, dict]:
    """What the profile's account already has of the local library, by song key."""
    with db.connect() as c:
        return {r["song_key"]: dict(r) for r in c.execute("SELECT * FROM ytmusic_library WHERE profile = ?", (profile,))}


def record(profile: int, key: str, how: str, remote_id: str | None = None, detail: str | None = None) -> None:
    with db.connect() as c:
        c.execute("INSERT OR REPLACE INTO ytmusic_library (profile, song_key, how, remote_id, at, detail) "
                  "VALUES (?, ?, ?, ?, ?, ?)", (profile, key, how, remote_id, time.time(), detail))


def _retry_after(rec: dict) -> float:
    return RETRY_BUSY if (rec.get("detail") or "").startswith(BUSY) else RETRY_FAILED


def upload_problem(path) -> str | None:
    """Why a file can't be uploaded, or None when it can."""
    from pathlib import Path
    if not path or not Path(path).is_file():
        return "The file isn't on disk"
    p = Path(path)
    if p.suffix.lower() not in UPLOAD_TYPES:
        return f"YouTube Music doesn't take {p.suffix.lower() or 'this kind of'} files"
    if p.stat().st_size >= UPLOAD_MAX:
        return "The file is over 300 MB"
    return None


class Mirror:
    """The profile's YouTube Music account as somewhere to copy a playlist to: the calls app/mirror.py makes
    on Apple Music, for YouTube Music. Copies are private playlists."""

    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.refused: list[str] = []         # songs YouTube Music wouldn't take in the last add
        self.upload_stopped: str | None = None   # why uploads stopped for this run, when they did
        self.uploaded = 0
        self._last = 0.0
        self._ups: list[dict] | None = None

    def __enter__(self):
        require(self.cfg)
        self.yt = api(self.cfg)
        self.anon = _search_api()
        return self

    def __exit__(self, *exc):
        pass

    def search_songs(self, term: str, limit: int = 15) -> list[dict]:
        wait = self._last + PACE - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        self._last = time.monotonic()
        found = call(self.anon.search, term, filter="songs", limit=limit) or []
        return [_result(r) for r in found if r.get("videoId")]

    def find(self, song: dict) -> dict | None:
        """The catalog song that is this song: same title, a matching artist, and a length within 5 seconds
        (a little more for your own files, which are often older rips). Of several, the one on the song's
        own album, then on a regular release, before one on a compilation. Searched by artist and title, then by
        title alone, which finds a song the catalog credits under another form of the artist's name."""
        from .match import album_rank, artist_matches, core_title, search_artist, title_matches
        title = core_title(song.get("title"))
        if not title:
            return None
        want = (song.get("duration_ms") or 0) / 1000
        slack = max(10, want * 0.03) if (song.get("key") or "").startswith("local:") else 5
        want_explicit = song.get("content_rating") in ("explicit", "unknown")
        for term in dict.fromkeys((f"{search_artist(song.get('artist'))} {title}".strip(), title)):
            ok = [r for r in self.search_songs(term)
                  if title_matches(song.get("title"), r["title"]) and artist_matches(song.get("artist"), r["artist"])
                  and (not want or not r["duration_ms"] or abs(r["duration_ms"] / 1000 - want) <= slack)]
            if ok:
                # The song's own album first, then a regular release, and a compilation last.
                ok.sort(key=lambda r: (r["explicit"] != want_explicit, album_rank(song.get("album"), r["album"]),
                                       abs((r["duration_ms"] or 0) / 1000 - want) if want and r["duration_ms"] else 0))
                return ok[0]
        return None

    def find_song(self, song: dict) -> str | None:
        """The YouTube Music ID to use for a song. A song that came from YouTube is itself."""
        key = song.get("key") or ""
        if key.startswith("youtube:"):
            return key[8:]
        r = self.find(song)
        return r["id"] if r else None

    def _tracks(self, playlist_id: str) -> list[dict]:
        return (call(self.yt.get_playlist, playlist_id, limit=None) or {}).get("tracks") or []

    def playlist_exists(self, playlist_id: str) -> bool:
        try:
            call(self.yt.get_playlist, playlist_id, limit=1)
            return True
        except SignedOut:
            raise
        except YTMusicError:
            return False

    def playlist_song_ids(self, playlist_id: str) -> set[str]:
        return {t["videoId"] for t in self._tracks(playlist_id) if t.get("videoId")}

    def create_playlist(self, name: str, description: str, ids: list[str]) -> str:
        title = re.sub(r"[<>]", "", name).strip() or "Playlist"          # YouTube Music refuses angle brackets
        made = call(self.yt.create_playlist, title, description, privacy_status="PRIVATE")
        if not isinstance(made, str):
            raise Refused("YouTube Music didn't create the playlist.")
        self.add_tracks(made, ids, have=set())
        return made

    def _add(self, playlist_id: str, ids: list[str]) -> bool:
        r = call(self.yt.add_playlist_items, playlist_id, ids, duplicates=True)
        return isinstance(r, dict) and r.get("status") == "STATUS_SUCCEEDED"

    def add_tracks(self, playlist_id: str, ids: list[str], have: set[str] | None = None) -> list[str]:
        """Add songs the playlist doesn't have. One song the service won't take fails a whole request, so a
        refused batch is sent again one song at a time. Returns what was added; the rest are in .refused."""
        have = self.playlist_song_ids(playlist_id) if have is None else have
        todo = [i for i in dict.fromkeys(ids) if i and i not in have]
        added, self.refused = [], []
        for i in range(0, len(todo), ADD_BATCH):
            batch = todo[i:i + ADD_BATCH]
            if self._add(playlist_id, batch):
                added += batch
                continue
            for one in batch if len(batch) > 1 else []:
                (added if self._add(playlist_id, [one]) else self.refused).append(one)
            if len(batch) == 1:
                self.refused.append(batch[0])
        return added

    def remove_tracks(self, playlist_id: str, ids: set[str]) -> set[str]:
        """Take songs out of a playlist. Returns the ones still there after checking again: a removal can
        report success and not happen."""
        gone = [t for t in self._tracks(playlist_id) if t.get("videoId") in ids and t.get("setVideoId")]
        if not gone:
            return set()
        call(self.yt.remove_playlist_items, playlist_id, gone)
        time.sleep(SETTLE)
        return {t["videoId"] for t in self._tracks(playlist_id) if t.get("videoId") in ids}

    def add_to_library(self, video_id: str) -> bool:
        """Save a catalog song to the account's library. False when it was there already. The token that
        saves a song comes from the song's own page, read with the sign-in."""
        tracks = (call(self.yt.get_watch_playlist, video_id, limit=1) or {}).get("tracks") or []
        t = next((x for x in tracks if x.get("videoId") == video_id), None)
        if t is None:
            raise Refused("YouTube Music didn't show this song to the account")
        if t.get("inLibrary"):
            return False
        token = (t.get("feedbackTokens") or {}).get("add")
        if not token:
            raise Refused("YouTube Music didn't offer to save this song to the library")
        r = call(self.yt.edit_song_library_status, [token]) or {}
        if not any(f.get("isProcessed") for f in r.get("feedbackResponses") or []):
            raise Refused("YouTube Music didn't save the song to the library")
        return True

    # ------------------------------------------------------------- uploads

    def _uploads(self, fresh: bool = False) -> list[dict]:
        if self._ups is None or fresh:
            self._ups = call(self.yt.get_library_upload_songs, limit=None) or []
        return self._ups

    def find_upload(self, song: dict) -> str | None:
        """An upload already in the account that is this song, so no file goes up twice."""
        from .match import artist_matches, title_matches
        want = (song.get("duration_ms") or 0) / 1000
        for u in self._uploads():
            names = ", ".join(a.get("name") for a in u.get("artists") or [] if a.get("name"))
            secs = _seconds(u.get("duration"))
            if u.get("videoId") and title_matches(song.get("title"), u.get("title")) \
                    and (not names or artist_matches(song.get("artist"), names)) \
                    and (not want or not secs or abs(secs - want) <= 5):
                return u["videoId"]
        return None

    def upload(self, path, song: dict, wait: bool = True) -> str | None:
        """Upload one file. With wait, stay until YouTube Music has processed it and return its ID, which a
        playlist needs. Without, return None as soon as the file is sent: the library sync needs no ID."""
        before = {u.get("videoId") for u in self._uploads(fresh=wait)}
        for pause in (*BUSY_WAITS, None):
            r = self._send_file(path)
            code = getattr(r, "status_code", None)
            if not (isinstance(code, int) and code >= 500 and pause is not None):
                break
            time.sleep(pause)               # several uploads in a row can get a 503: it passes
        if str(r) != "STATUS_SUCCEEDED" and getattr(r, "value", None) != "STATUS_SUCCEEDED":
            code = getattr(r, "status_code", "no answer")
            if isinstance(code, int) and code >= 500:
                raise Temporary(f"{BUSY} ({code}). The next sync tries this song again.")
            raise Refused(f"YouTube Music refused the upload ({code}). " + ("" if before - {None} else FIRST_UPLOAD))
        if not wait:
            return None
        end = time.monotonic() + UPLOAD_WAIT
        while time.monotonic() < end:
            time.sleep(UPLOAD_POLL)
            new = [u for u in self._uploads(fresh=True) if u.get("videoId") and u["videoId"] not in before]
            if len(new) == 1:
                return new[0]["videoId"]
            found = self.find_upload(song)
            if found and found not in before:
                return found
        raise Temporary("The file was uploaded, but YouTube Music hasn't finished processing it. "
                        "The next update picks it up.")

    def _send_file(self, path):
        """Hand one file to ytmusicapi. It only takes lowercase extensions, so "Song.Mp3" goes up through a
        link with a lowercase one."""
        import tempfile
        from pathlib import Path
        p = Path(path)
        if p.suffix == p.suffix.lower():
            return call(self.yt.upload_song, str(p))
        with tempfile.TemporaryDirectory() as d:
            link = Path(d) / (p.stem + p.suffix.lower())
            os.symlink(p.resolve(), link)
            return call(self.yt.upload_song, str(link))

    def upload_for(self, key: str, song: dict, path, wait: bool = True) -> str | None:
        """The YouTube Music ID of this song's upload, uploading its file when the account doesn't have it.
        None when it can't be uploaded; why is recorded for the page. Each file goes up once per account.
        wait=False (the library sync) doesn't wait for the ID: the upload is recorded without one, and a
        later copy finds it among the account's uploads."""
        profile = self.cfg.profile
        rec = recorded(profile).get(key)
        if rec and rec["how"] == "upload" and (rec["remote_id"] or not wait):
            return rec["remote_id"] or None
        if rec and rec["how"] == "failed" and time.time() - rec["at"] < _retry_after(rec) and "processing" not in (rec["detail"] or ""):
            return None
        if is_brand(self.cfg):
            self.upload_stopped = NO_BRAND_UPLOADS
            return None
        problem = upload_problem(path)
        if problem:
            record(profile, key, "failed", detail=problem)
            return None
        try:
            vid = self.find_upload(song) or self.upload(path, song, wait)
        except SignedOut:
            raise
        except Refused as e:
            if not self.uploaded:
                self.upload_stopped = str(e)         # nothing has gone up: the account can't upload right now
            else:
                record(profile, key, "failed", detail=str(e)[:200])
            return None
        except YTMusicError as e:
            record(profile, key, "failed", detail=str(e)[:200])
            return None
        record(profile, key, "upload", vid)
        self.uploaded += 1
        return vid


def _seconds(text) -> float | None:
    """'3:33' -> 213."""
    try:
        parts = [int(x) for x in str(text).split(":")]
    except (TypeError, ValueError):
        return None
    return sum(v * 60 ** i for i, v in enumerate(reversed(parts))) if parts else None


# ------------------------------------------------------------------ library sync


MODES = {"catalog": "Catalog first", "upload": "Upload everything"}
_sync_locks: dict[int, threading.Lock] = {}


def sync_options(profile: int) -> dict:
    """{"on", "mode", "folders", "paused"}: whether and how the profile's local music goes to its library."""
    try:
        o = json.loads(db.get_kv(f"ytmusic_sync:{profile}") or "{}")
    except ValueError:
        o = {}
    return {"on": bool(o.get("on")), "mode": o.get("mode") if o.get("mode") in MODES else "catalog",
            "folders": [f for f in o.get("folders") or [] if isinstance(f, str)], "paused": bool(o.get("paused"))}


def save_sync_options(profile: int, **changes) -> dict:
    o = {**sync_options(profile), **changes}
    db.set_kv(f"ytmusic_sync:{profile}", json.dumps(o))
    return sync_options(profile)


def sync_status(profile: int) -> dict:
    try:
        return json.loads(db.get_kv(f"ytmusic_sync_status:{profile}") or "{}")
    except ValueError:
        return {}


def _set_sync_status(profile: int, **kw) -> None:
    s = sync_status(profile)
    s.update(kw)
    db.set_kv(f"ytmusic_sync_status:{profile}", json.dumps(s))


def sync_running(profile: int) -> bool:
    lock = _sync_locks.get(profile)
    return bool(lock and lock.locked())


def _sync_songs(cfg: Config, folders: list[str]) -> dict[str, dict]:
    """Each song in the chosen library folders once, with a file for it (an MP3 when there is one)."""
    from . import library
    if not folders:
        return {}
    sql, args = library.where(cfg, {"folders": folders})
    out: dict[str, dict] = {}
    with db.connect() as c:
        for r in c.execute(f"SELECT song_key, title, artist, album, duration, path FROM library{sql} "
                           f"ORDER BY (lower(path) NOT LIKE '%.mp3'), path", args):
            if r["song_key"] and r["song_key"] not in out:
                out[r["song_key"]] = dict(r)
    return out


def sync_counts(cfg: Config) -> dict:
    """How the chosen folders' songs stand: from the catalog, uploaded, failed, and still waiting."""
    o = sync_options(cfg.profile)
    songs = _sync_songs(cfg, o["folders"])
    rec = recorded(cfg.profile)
    n = {"total": len(songs), "catalog": 0, "upload": 0, "failed": 0}
    for k in songs:
        how = (rec.get(k) or {}).get("how")
        if how in n:
            n[how] += 1
    n["waiting"] = len(_sync_todo(songs, rec, o["mode"]))
    return n


def _sync_todo(songs: dict, rec: dict, mode: str) -> list[str]:
    now, todo = time.time(), []
    for k in songs:
        r = rec.get(k)
        if r is None or (r["how"] == "failed" and now - r["at"] >= _retry_after(r)) or (mode == "upload" and r["how"] == "catalog"):
            todo.append(k)
    return todo


def sync_failures(cfg: Config, limit: int = 300) -> list[dict]:
    songs = _sync_songs(cfg, sync_options(cfg.profile)["folders"])
    rec = recorded(cfg.profile)
    out = [{"artist": songs[k]["artist"], "title": songs[k]["title"], "detail": rec[k]["detail"]}
           for k in songs if k in rec and rec[k]["how"] == "failed"]
    return sorted(out, key=lambda x: ((x["artist"] or "").casefold(), (x["title"] or "").casefold()))[:limit]


def start_sync(cfg: Config) -> bool:
    """Sync the profile's local music into its YouTube Music library, in the background. False when it's off,
    paused, not connected, or already running."""
    o = sync_options(cfg.profile)
    if not o["on"] or o["paused"] or not connected(cfg):
        return False
    lock = _sync_locks.setdefault(cfg.profile, threading.Lock())
    if not lock.acquire(blocking=False):
        return False

    def target():
        try:
            sync_library(cfg)
        finally:
            lock.release()

    threading.Thread(target=target, daemon=True, name=f"ytmusic-sync-{cfg.profile}").start()
    return True


def sync_scheduled(cfg: Config) -> None:
    """After the scheduled library scan: every profile that switched the sync on."""
    from . import profiles
    for p in profiles.all_profiles():
        try:
            start_sync(cfg.for_profile(p["id"]))
        except Exception:
            log.exception("ytmusic: couldn't start the library sync for profile %s", p["id"])


def sync_library(cfg: Config) -> None:
    """One pass: each song of the chosen folders that the account doesn't have yet is added from the catalog
    or uploaded, by the profile's mode, one at a time. It only adds, records every outcome so nothing is done
    twice, and stops when it's paused, signed out, or the account can't upload."""
    me = cfg.profile
    o = sync_options(me)
    songs = _sync_songs(cfg, o["folders"])
    todo = _sync_todo(songs, recorded(me), o["mode"])
    # Progress counts every song in the chosen folders, so it reads the same after a restart.
    done = len(songs) - len(todo)
    changed = False
    _set_sync_status(me, state="running", started=time.time(), finished=None, error=None, note=None, done=done,
                     total=len(songs), step="Starting")
    try:
        with Mirror(cfg) as m:
            for key in todo:
                now = sync_options(me)
                if now["paused"] or not now["on"]:
                    _set_sync_status(me, state="paused", finished=time.time(), step=None, done=done)
                    return
                if (now["folders"], now["mode"]) != (o["folders"], o["mode"]):
                    changed = True              # the folders or the mode changed: start over with the new choices
                    break
                s = songs[key]
                _set_sync_status(me, done=done)
                song = {"key": key, "title": s["title"], "artist": s["artist"], "album": s["album"], "content_rating": "unknown",
                        "duration_ms": int(s["duration"] * 1000) if s["duration"] else None}
                label = f"{s['artist'] or 'Unknown artist'} - {s['title'] or 'Untitled'}"
                if not s["title"] or not s["artist"]:
                    record(me, key, "failed", detail="The file has no title or artist tag")
                elif o["mode"] == "catalog" and _sync_catalog(m, me, key, song, label):
                    pass
                elif m.upload_stopped:
                    # The catalog doesn't have it and this account can't upload: say so once, and go on with
                    # catalog adds. In upload mode there's nothing left to do.
                    record(me, key, "failed", detail="Not in YouTube Music's catalog, and uploads aren't available")
                    if o["mode"] == "upload":
                        break
                else:
                    _set_sync_status(me, step=f"Uploading {label}", done=done)
                    m.upload_for(key, song, s["path"], wait=False)
                    if m.upload_stopped and o["mode"] == "upload":
                        break
                    if m.upload_stopped:
                        record(me, key, "failed", detail="Not in YouTube Music's catalog, and uploads aren't available")
                done += 1
            if changed:
                return sync_library(cfg)
            _set_sync_status(me, state="stopped" if m.upload_stopped and o["mode"] == "upload" else "done",
                             finished=time.time(), step=None, done=done,
                             note=("Uploads stopped: " + m.upload_stopped) if m.upload_stopped else None)
    except SignedOut as e:
        _set_sync_status(me, state="failed", finished=time.time(), step=None, done=done, error=str(e))
    except Exception as e:
        log.exception("ytmusic: library sync failed for profile %s", me)
        _set_sync_status(me, state="failed", finished=time.time(), step=None, done=done, error=str(e)[:300])


def _sync_catalog(m: "Mirror", profile: int, key: str, song: dict, label: str) -> bool:
    """Add the catalog's version of a song to the library. False when the catalog doesn't have it."""
    _set_sync_status(profile, step=f"Finding {label}")
    try:
        r = m.find(song)
        if not r:
            return False
        m.add_to_library(r["id"])
    except SignedOut:
        raise
    except YTMusicError as e:
        record(profile, key, "failed", detail=str(e)[:200])
        return True
    record(profile, key, "catalog", r["id"])
    return True


class Likes(Mirror):
    """The account's Liked Music, for favorites sync."""

    def liked(self) -> list[dict]:
        tracks = (call(self.yt.get_liked_songs, limit=None) or {}).get("tracks") or []
        return [s for s in (track_song(t) for t in tracks if t) if s]

    def like(self, ids: list[str], progress=None) -> set[str]:
        """Give songs a thumbs up. Returns the ones that took."""
        done: set[str] = set()
        for n, vid in enumerate(ids, 1):
            try:
                call(self.yt.rate_song, vid, "LIKE")
                done.add(vid)
            except SignedOut:
                raise
            except YTMusicError as e:
                log.warning("ytmusic: couldn't like %s: %s", vid, e)
            if progress and n % 10 == 0:
                progress(n)
            time.sleep(PACE)
        return done
