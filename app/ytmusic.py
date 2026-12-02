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
import time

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
    return account(cfg)


def disconnect(cfg: Config) -> None:
    cfg.ytmusic_headers_file.unlink(missing_ok=True)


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
        return False
    _checked[key] = time.time()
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
