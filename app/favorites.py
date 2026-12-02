"""Keep the songs you favorite on Spotify, Apple Music and YouTube Music in step.

Each service has its own switch: "add what I favorite elsewhere to this one". The sync only adds. It links
the favorites that are the same song (favorite_links), and once a song has a link for a service it's never
added there again, so a favorite you remove on one service stays removed. A check works out what a sync
would add without changing anything except the match cache.

Matching reuses song_links, the same cache playlist copies use. Before searching, a song is compared with
the other services' favorites by ISRC and by normalized title and artist, so a song that's already a
favorite on two services under different versions isn't added twice.
"""
import functools
import json
import logging
import threading
import time

from . import apple, db, spotify, ytmusic
from .config import Config
from .match import norm, norm_title, primary_artist

log = logging.getLogger(__name__)
OPTIONS_KEY = "favorites_options"
STATUS_KEY = "favorites_status"
RECHECK_MISSING = 7 * 86400
PACE = {"spotify": 0.35, "apple": 0.15, "ytmusic": 0}    # seconds between searches; YouTube Music paces itself
LIST_MAX = 2000                              # names kept for the page's lists
# service -> (its name, what it calls favorites, the count's name in the status)
SERVICES = {"spotify": ("Spotify", "Liked Songs", "liked"), "apple": ("Apple Music", "Favorite Songs", "favorites"),
            "ytmusic": ("YouTube Music", "Liked Music", "ytmusic")}
_locks: dict[int, threading.Lock] = {}      # one sync at a time per profile


class Busy(Exception):
    pass


def _key(base: str, profile: int) -> str:
    """Each profile's options and status. The first profile keeps the keys from before profiles."""
    return base if profile == 1 else f"{base}:{profile}"


def kv_keys(profile: int) -> list[str]:
    return [_key(OPTIONS_KEY, profile), _key(STATUS_KEY, profile)]


def _lock(profile: int) -> threading.Lock:
    return _locks.setdefault(profile, threading.Lock())


def options(profile: int) -> dict:
    o = {"to_apple": False, "to_spotify": False, "to_ytmusic": False, "auto": False}
    o.update(json.loads(db.get_kv(_key(OPTIONS_KEY, profile)) or "{}"))
    return o


def save_options(profile: int, to_apple: bool, to_spotify: bool, auto: bool, to_ytmusic: bool = False) -> None:
    db.set_kv(_key(OPTIONS_KEY, profile), json.dumps({"to_apple": to_apple, "to_spotify": to_spotify,
                                                      "to_ytmusic": to_ytmusic, "auto": auto}))


def status(profile: int) -> dict:
    s = json.loads(db.get_kv(_key(STATUS_KEY, profile)) or "{}")
    if s.get("state") == "running" and not _lock(profile).locked():
        s["state"] = "stopped"          # the app restarted during a run
    return s


def _set_status(profile: int, **kw) -> None:
    s = json.loads(db.get_kv(_key(STATUS_KEY, profile)) or "{}")
    s.update(kw)
    db.set_kv(_key(STATUS_KEY, profile), json.dumps(s))


def running(profile: int) -> bool:
    return _lock(profile).locked()


def pair_count(profile: int) -> int:
    """Songs the sync has linked across services."""
    with db.connect() as c:
        return c.execute("SELECT COUNT(DISTINCT song) FROM favorite_links WHERE profile = ?", (profile,)).fetchone()[0]


def connected(cfg: Config) -> list[str]:
    """The services this profile has connected, in a fixed order."""
    return [n for n, ok in (("spotify", spotify.connected(cfg)), ("apple", bool(apple.user_token(cfg))),
                            ("ytmusic", ytmusic.connected(cfg))) if ok]


def _clients(cfg: Config):
    """(Spotify, Apple Music) clients, None for one that isn't connected."""
    return (spotify.Client(cfg) if spotify.connected(cfg) else None,
            apple.Client(cfg) if apple.user_token(cfg) else None)


def _ytmusic(cfg: Config):
    return ytmusic.Likes(cfg) if ytmusic.connected(cfg) else None


def _read(name: str, api) -> list[dict]:
    if name == "spotify":
        return api.playlist_tracks(spotify.LIKED)
    return api.favorite_songs() if name == "apple" else api.liked()


def _find(name: str, api, song: dict) -> str | None:
    """The song on a service, as the ID song_links remembers (a URI for Spotify)."""
    return api.find_track(song) if name == "spotify" else api.find_song(song)


def _add(name: str, api, ids: list[str], progress) -> set[str]:
    """Favorite songs on a service. Returns the IDs that took."""
    if name == "spotify":
        api.save_likes([f"spotify:track:{i}" for i in ids], progress=progress)
        return set(ids)
    if name == "apple":
        return set(api.add_favorites(ids, progress=progress))
    return set(api.like(ids, progress=progress))


def _label(s: dict) -> str:
    return f"{s.get('artist') or '?'} - {s.get('title') or '?'}"


def _id(s: dict) -> str:
    return s["key"].split(":", 1)[1]


def _same_key(s: dict) -> tuple[str, str]:
    return norm_title(s.get("title")), norm(primary_artist(s.get("artist")))


class _Side:
    """One service's favorites, indexed for spotting the same song on another service."""

    def __init__(self, songs: list[dict]):
        self.songs = songs
        self.ids = {_id(s) for s in songs}
        self.by_isrc = {s["isrc"].upper(): _id(s) for s in songs if s.get("isrc")}
        self.by_name = {_same_key(s): _id(s) for s in songs}

    def same(self, s: dict) -> str | None:
        if s.get("isrc") and s["isrc"].upper() in self.by_isrc:
            return self.by_isrc[s["isrc"].upper()]
        return self.by_name.get(_same_key(s))


class _Links:
    """Which favorites are the same song. Changes are kept in memory until save()."""

    def __init__(self, profile: int):
        self.profile = profile
        with db.connect() as c:
            rows = c.execute("SELECT song, service, remote_id FROM favorite_links WHERE profile = ?", (profile,)).fetchall()
            self.next = c.execute("SELECT COALESCE(MAX(song), 0) FROM favorite_links").fetchone()[0] + 1
        self.of = {(r["service"], r["remote_id"]): r["song"] for r in rows}
        self.members: dict[int, set] = {}
        for k, g in self.of.items():
            self.members.setdefault(g, set()).add(k)
        self.new: dict[tuple, str | None] = {}       # (service, id) -> the service the app added it on, or None
        self.merged: list[tuple[int, int]] = []

    def has(self, a: tuple, service: str) -> bool:
        """Whether the song this favorite is has a link for a service already."""
        g = self.of.get(a)
        return bool(g) and any(s == service for s, _ in self.members[g])

    def link(self, a: tuple, b: tuple, added: str | None = None) -> None:
        """Record that two favorites are the same song. added: the service of b, when the app is adding it."""
        ga, gb = self.of.get(a), self.of.get(b)
        if ga and gb and ga != gb:
            for k in self.members.pop(gb):
                self.of[k] = ga
                self.members[ga].add(k)
            self.merged.append((gb, ga))
        g = ga or gb
        if not g:
            g, self.next = self.next, self.next + 1
            self.members[g] = set()
        for k in (a, b):
            if k not in self.of:
                self.of[k] = g
                self.members[g].add(k)
                self.new[k] = added if k == b else None

    def drop(self, k: tuple) -> None:
        """Forget a link the app planned but couldn't make."""
        g = self.of.pop(k, None)
        if g:
            self.members[g].discard(k)
        self.new.pop(k, None)

    def both(self, sides: dict) -> int:
        """Songs that are favorites on two or more services right now."""
        return sum(1 for ks in self.members.values() if len({s for s, i in ks if s in sides and i in sides[s].ids}) >= 2)

    def save(self) -> None:
        t = time.time()
        with db.connect() as c:
            c.executemany("UPDATE favorite_links SET song = ? WHERE profile = ? AND song = ?",
                          [(to, self.profile, old) for old, to in self.merged])
            c.executemany("INSERT OR IGNORE INTO favorite_links (profile, song, service, remote_id, added_by_app, at) "
                          "VALUES (?, ?, ?, ?, ?, ?)",
                          [(self.profile, self.of[k], k[0], k[1], 1 if added else 0, t) for k, added in self.new.items()
                           if k in self.of])


def run(cfg: Config, apply: bool) -> dict:
    """Check (apply=False) or sync (apply=True) the directions that are switched on."""
    lock = _lock(cfg.profile)
    if not lock.acquire(blocking=False):
        raise Busy("A favorites sync is already running")
    try:
        return _run(cfg, apply)
    except Exception as e:
        log.exception("favorites sync failed")
        _set_status(cfg.profile, state="error", error=str(e)[:500], finished=time.time())
        raise
    finally:
        lock.release()


def _run(cfg: Config, apply: bool) -> dict:
    me = cfg.profile
    _status = functools.partial(_set_status, me)
    opts = options(me)
    sp, am = _clients(cfg)
    apis = {n: a for n, a in (("spotify", sp), ("apple", am), ("ytmusic", _ytmusic(cfg))) if a is not None}
    targets = [n for n in apis if opts.get(f"to_{n}")]
    if not any(opts.get(f"to_{n}") for n in SERVICES):
        raise ValueError("Choose at least one direction to sync")
    if len(apis) < 2:
        raise ValueError("Connect at least two services to sync favorites between them")
    if apply and "spotify" in targets and not spotify.can_save_likes(cfg):
        raise ValueError("Reconnect Spotify so the app can add songs to your Liked Songs")
    db.set_kv(_key(STATUS_KEY, me), json.dumps({"state": "running", "mode": "sync" if apply else "check",
                                                "started": time.time(), "step": "Starting"}))
    out: dict = {"services": list(apis)}
    for n in SERVICES:
        out.update({f"to_{n}": [], f"missing_{n}": [], f"added_{n}": 0})
    opened = []
    try:
        for a in apis.values():
            a.__enter__()
            opened.append(a)
        sides: dict[str, _Side] = {}
        for n, a in apis.items():
            _status(step=f"Reading your {SERVICES[n][0]} {SERVICES[n][1]}")
            sides[n] = _Side(_read(n, a))
            out[SERVICES[n][2]] = len(sides[n].songs)
        links = _Links(me)
        with db.connect() as c:
            cache = {(r["song_key"], r["target"]): dict(r) for r in c.execute("SELECT * FROM song_links")}

        def match(song: dict, target: str, n: int) -> str | None:
            key = song["key"]
            link = cache.get((key, target))
            now = db.now()
            if not (link and (link["remote_id"] or now - (link["checked_at"] or 0) < RECHECK_MISSING)):
                if n > 100:
                    time.sleep(PACE[target])
                found = _find(target, apis[target], song)
                link = cache[(key, target)] = {"remote_id": found or "", "checked_at": now}
                with db.connect() as c:
                    c.execute("INSERT OR REPLACE INTO song_links (song_key, target, remote_id, checked_at) "
                              "VALUES (?, ?, ?, ?)", (key, target, found or "", now))
            rid = link["remote_id"]
            return (rid.rsplit(":", 1)[1] if target == "spotify" else rid) if rid else None

        # Favorites that are already the same song on two services, spotted without searching.
        for n, side in sides.items():
            for s in side.songs:
                for other, oside in sides.items():
                    if other != n and not links.has((n, _id(s)), other):
                        same = oside.same(s)
                        if same:
                            links.link((n, _id(s)), (other, same))
        out["in_sync"] = links.both(sides)

        plan: dict[str, list[str]] = {t: [] for t in targets}
        for t in targets:
            todo = [(n, s) for n, side in sides.items() if n != t for s in side.songs if not links.has((n, _id(s)), t)]
            for i, (n, s) in enumerate(todo, 1):
                if i % 25 == 0:
                    _status(step=f"Matching your favorites on {SERVICES[t][0]} ({i:,}/{len(todo):,})")
                a = (n, _id(s))
                if links.has(a, t):
                    continue                    # linked a moment ago, through the same song on another service
                tid = sides[t].same(s) or match(s, t, len(todo))
                if not tid:
                    out[f"missing_{t}"].append(_label(s))
                elif tid in sides[t].ids or (t, tid) in links.of:
                    links.link(a, (t, tid))
                else:
                    links.link(a, (t, tid), added=t)
                    plan[t].append(tid)
                    out[f"to_{t}"].append(_label(s))
        out["in_sync"] = max(out["in_sync"], links.both(sides))

        if apply:
            for t, ids in plan.items():
                if not ids:
                    continue
                what = f"{SERVICES[t][0]} {SERVICES[t][1]}"
                _status(step=f"Adding {len(ids):,} songs to {what}")
                done = _add(t, apis[t], ids, lambda n, what=what, total=len(ids): _status(
                    step=f"Adding to {what} ({n:,}/{total:,})"))
                for tid in ids:
                    if tid not in done:
                        links.drop((t, tid))    # it didn't take: the next sync tries again
                out[f"added_{t}"] = len(done)
            links.save()
    finally:
        for a in opened:
            a.__exit__(None, None, None)
    for n in SERVICES:
        for k in (f"to_{n}", f"missing_{n}"):
            out[f"{k}_count"] = len(out[k])
            out[k] = sorted(out[k], key=str.casefold)[:LIST_MAX]
    out.update(state="done", finished=time.time(), step=None, error=None)
    _status(**out)
    log.info("favorites %s: %s", "sync" if apply else "check",
             {k: v for k, v in out.items() if not isinstance(v, list)})
    return out


def start(cfg: Config, apply: bool) -> None:
    """Run in the background; the page shows progress from the status."""
    if running(cfg.profile):
        raise Busy("A favorites sync is already running")

    def go():
        try:
            run(cfg, apply)
        except Busy:
            pass
        except Exception:
            pass                       # recorded in the status
    threading.Thread(target=go, daemon=True, name="favorites").start()


def scheduled(cfg: Config) -> None:
    """The worker's periodic run: sync each profile that asked for it to run on its own, one after another."""
    from . import profiles
    for p in profiles.all_profiles():
        pcfg = cfg.for_profile(p["id"])
        o = options(p["id"])
        if o["auto"] and any(o.get(f"to_{n}") for n in SERVICES) and len(connected(pcfg)) >= 2:
            try:
                run(pcfg, apply=True)
            except Exception:
                pass
