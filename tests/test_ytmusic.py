"""YouTube Music: the pasted sign-in, the health check, and reading the account, with a fake client."""
import importlib
import json
import stat
import time

import pytest

from app import config, db, library, profiles, settings, sync, ytmusic

# Built from pieces so no line here looks like a real cookie to the commit check.
COOKIE = "; ".join(f"{name}={'v' * 24}" for name in ("SID", "__Secure-1PSIDTS", "__Secure-3PAPISID"))
FIREFOX = f"Host: music.youtube.com\nUser-Agent: TestBrowser/1.0\nAccept: */*\nCookie: {COOKIE}\nX-Goog-AuthUser: 0\nAuthorization: SAPISIDHASH 1_abc\n"
CHROME = "\n".join([":authority", "music.youtube.com", ":method", "POST", ":path", "/youtubei/v1/browse?prettyPrint=false",
                    "accept", "*/*", "authorization", "SAPISIDHASH 1_abc", "content-length", "2271", "cookie", COOKIE,
                    "user-agent", "TestBrowser/1.0", "x-goog-authuser", "1", "x-goog-pageid", "123456789012345678901",
                    "x-youtube-client-name", "67"])


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("MUSIC_ROOT", str(tmp_path / "music"))
    base = config.load()
    db.init(base.db_path)
    settings.init(base)
    library._artist_cache.clear()
    ytmusic._checked.clear()
    ytmusic._signed_out.clear()
    return base


def track(vid, title, artist="Kyuss", kind="MUSIC_VIDEO_TYPE_ATV", secs=215, **extra):
    return {"videoId": vid, "title": title, "artists": [{"name": artist}], "album": {"name": "Blues for the Red Sun"},
            "duration_seconds": secs, "videoType": kind, "isAvailable": True, "isExplicit": False, **extra}


class FakeYT:
    """What ytmusicapi answers, for one account."""

    def __init__(self):
        self.signed_in, self.calls = True, []
        self.lists = {"PL1": {"title": "Road Trip", "tracks": [track("aaa", "Green Machine"), track("bbb", "Thumb")]}}
        self.liked = [track("aaa", "Green Machine"),
                      track("ep1", "An Episode", kind="MUSIC_VIDEO_TYPE_PODCAST_EPISODE"),
                      track("omv", "Demon Cleaner", kind="MUSIC_VIDEO_TYPE_OMV", secs=400),
                      track("gone", "Removed", isAvailable=False)]
        self.library = [track("ccc", "Freedom Run")]
        self.uploads = []
        self.saved = set()

    def get_account_info(self):
        self.calls.append("account")
        if not self.signed_in:
            raise ValueError("Expecting value")              # how a dead sign-in shows up
        return {"accountName": "Test Listener", "channelHandle": "@testlistener"}

    def get_library_playlists(self, limit=25):
        return [{"playlistId": "LM", "title": "Liked Music"}, {"playlistId": "SE", "title": "Episodes for Later"},
                {"playlistId": "PL1", "title": "Road Trip", "count": "2", "thumbnails": [{"url": "https://img/pl1"}]}]

    def get_playlist(self, pid, limit=100):
        if pid not in self.lists:
            raise KeyError(pid)
        return self.lists[pid]

    # --- what copies use
    catalog = [track("gm1", "Green Machine", secs=215), track("gm2", "Green Machine", secs=400),
               track("mis", "Misirlou", artist="Dick Dale & His Del-Tones", secs=135),
               track("ex1", "Dear Mama", artist="2Pac", secs=280, isExplicit=True),
               track("cl1", "Dear Mama", artist="2Pac", secs=280),
               track("tik", "TiK ToK", artist="Ke$ha", secs=200),
               track("bad", "Cursed Song", artist="Kyuss", secs=100)]

    def search(self, term, filter=None, limit=20):
        self.calls.append(("search", term))
        words = term.lower().split()
        return [t for t in self.catalog if all(w in f"{t['artists'][0]['name']} {t['title']}".lower().split() for w in words)]

    def create_playlist(self, title, description, privacy_status="PRIVATE"):
        self.lists["NEW"] = {"title": title, "privacy": privacy_status, "tracks": []}
        return "NEW"

    def add_playlist_items(self, pid, ids, duplicates=False):
        self.calls.append(("add", list(ids)))
        if "bad" in ids:
            return {"status": "STATUS_FAILED"}
        self.lists[pid]["tracks"] += [{"videoId": i, "setVideoId": "set-" + i} for i in ids]
        return {"status": "STATUS_SUCCEEDED"}

    def remove_playlist_items(self, pid, videos):
        gone = {v["videoId"] for v in videos} - self.sticky
        self.lists[pid]["tracks"] = [t for t in self.lists[pid]["tracks"] if t["videoId"] not in gone]
        return "STATUS_SUCCEEDED"

    sticky: set = set()

    # --- uploads
    def get_library_upload_songs(self, limit=25, order=None):
        return list(self.uploads)

    def upload_song(self, path):
        self.calls.append(("upload", path.rsplit("/", 1)[-1]))
        assert path.rsplit(".", 1)[-1].islower() and open(path, "rb").read(1)      # as ytmusicapi requires
        if self.busy:
            self.busy -= 1
            return type("R", (), {"status_code": 503})()
        if self.upload_answer != "STATUS_SUCCEEDED":
            return self.upload_answer
        if not self.slow:
            title = path.rsplit("/", 1)[-1].rsplit(".", 1)[0].split(" ", 1)[-1]
            self.uploads.append({"videoId": f"up{len(self.uploads)}", "title": title, "artists": [{"name": "Rjd2"}], "duration": "3:20"})
        return "STATUS_SUCCEEDED"

    upload_answer = "STATUS_SUCCEEDED"
    slow = False
    busy = 0                         # uploads that answer 503 before one works

    # --- the library
    def get_watch_playlist(self, video_id, limit=25):
        return {"tracks": [{"videoId": video_id, "inLibrary": video_id in self.saved,
                            "feedbackTokens": {"add": "add:" + video_id, "remove": "rm:" + video_id}}]}

    def edit_song_library_status(self, tokens):
        self.calls.append(("save", list(tokens)))
        self.saved |= {t[4:] for t in tokens if t.startswith("add:")}
        return {"feedbackResponses": [{"isProcessed": True} for _ in tokens]}

    def get_liked_songs(self, limit=100):
        return {"tracks": self.liked if self.signed_in else []}

    def get_library_songs(self, limit=25):
        return self.library


@pytest.fixture
def fake(cfg, monkeypatch):
    f = FakeYT()
    monkeypatch.setattr(ytmusic, "_api", lambda headers: f)
    monkeypatch.setattr(ytmusic, "_search_api", lambda: f)
    return f


def test_both_header_layouts_parse():
    ff = ytmusic.parse_headers(FIREFOX)
    assert ff["cookie"] == COOKIE and ff["x-goog-authuser"] == "0" and "x-goog-pageid" not in ff
    assert set(ff) <= set(ytmusic.KEEP) and "host" not in ff
    ch = ytmusic.parse_headers(CHROME)
    assert ch["cookie"] == COOKIE and ch["x-goog-authuser"] == "1" and ch["x-goog-pageid"] == "123456789012345678901"
    assert ch["authorization"].startswith("SAPISIDHASH") and ":method" not in ch and "content-length" not in ch
    with pytest.raises(ytmusic.BadPaste, match="cookie header"):
        ytmusic.parse_headers("accept: */*\nuser-agent: x\n")
    with pytest.raises(ytmusic.BadPaste, match="no Google sign-in"):
        ytmusic.parse_headers("cookie: PREF=abc; VISITOR=def\n")
    # Headers without an authorization line still count as a browser sign-in.
    assert ytmusic.parse_headers(f"cookie: {COOKIE}\n")["authorization"]


def test_connect_checks_first_and_saves_privately(cfg, fake):
    fake.signed_in = False
    with pytest.raises(ytmusic.BadPaste, match="didn't accept"):
        ytmusic.connect(cfg, FIREFOX)
    assert not ytmusic.connected(cfg)                                   # nothing saved
    fake.signed_in = True
    assert ytmusic.connect(cfg, CHROME) == {"name": "Test Listener", "handle": "@testlistener", "brand": True}
    f = cfg.ytmusic_headers_file
    assert stat.S_IMODE(f.stat().st_mode) == 0o600 and json.loads(f.read_text())["headers"]["cookie"] == COOKIE
    assert ytmusic.is_brand(cfg)
    ytmusic.connect(cfg, FIREFOX)
    assert not ytmusic.is_brand(cfg)
    ytmusic.disconnect(cfg)
    assert not ytmusic.connected(cfg) and ytmusic.account(cfg) == {}


def test_a_dead_sign_in_is_noticed(cfg, fake):
    ytmusic.connect(cfg, FIREFOX)
    fake.calls.clear()
    assert ytmusic.check(cfg) and fake.calls == []                      # just connected: trusted for a while
    assert ytmusic.check(cfg, force=True) and fake.calls == ["account"]
    fake.signed_in = False
    assert not ytmusic.check(cfg, force=True)
    with pytest.raises(ytmusic.SignedOut, match="signed you out"):
        ytmusic.require(cfg)
    # An empty playlist answer is checked, so a dead sign-in isn't read as "you have no liked songs".
    with ytmusic.Client(cfg) as api, pytest.raises(ytmusic.SignedOut):
        api.playlist_tracks(ytmusic.LIKED)


def test_reading_the_account(cfg, fake):
    ytmusic.connect(cfg, FIREFOX)
    with ytmusic.Client(cfg) as api:
        lists = api.playlists()
        assert [p["remote_id"] for p in lists] == ["LM", "library", "PL1"]          # no Episodes for Later
        assert lists[2]["note"] == "2 songs" and lists[2]["image"] == "https://img/pl1"
        liked = api.playlist_tracks("LM")
        assert [s["title"] for s in liked] == ["Green Machine", "Demon Cleaner"] and api.skipped == 2
        assert liked[0]["key"] == "youtube:aaa" and liked[0]["duration_ms"] == 215000 and liked[0]["artist"] == "Kyuss"
        assert liked[0]["url"] == "https://www.youtube.com/watch?v=aaa"
        assert liked[1]["duration_ms"] is None                                   # a music video's length isn't the song's
        assert [s["title"] for s in api.playlist_tracks("library")] == ["Freedom Run"]
        assert api.playlist_name("PL1") == "Road Trip" and api.playlist_name("LM") == "Liked Music"


def test_tracking_a_ytmusic_playlist(cfg, fake):
    ytmusic.connect(cfg, FIREFOX)
    pid = sync.add_playlist(cfg, "ytmusic", "PL1", "Road Trip")
    sync.preview(cfg, pid)
    p = sync.playlist(pid)
    assert p["folder"] == "YouTubeMusic/Road Trip" and sync.song_count(pid) == 2
    # Signed out later: the check says so, names the person, and the playlist keeps its songs.
    fake.signed_in = False
    fake.lists["PL1"] = {"title": "Road Trip", "tracks": []}
    with pytest.raises(sync.NotConnected, match="signed Me out"):
        sync.fetch(cfg, pid)
    assert sync.song_count(pid) == 2
    # Another profile that never connected.
    two = cfg.for_profile(profiles.add("Ana"))
    pid2 = sync.add_playlist(two, "ytmusic", "PL1", "Road Trip")
    assert pid2 == "ytmusic:PL1@2"
    with pytest.raises(sync.NotConnected, match="isn't connected for Ana"):
        sync.fetch(two, pid2)


def test_pages_never_show_the_cookie(cfg, fake, monkeypatch):
    from fastapi.testclient import TestClient
    monkeypatch.setenv("WORKER", "0")
    monkeypatch.setenv("SLSKD_URL", "http://127.0.0.1:9")
    import app.web as web
    importlib.reload(web)
    with TestClient(web.app) as client:
        end = time.time() + 10
        while time.time() < end and not (db.get_kv("library_scan") or "").startswith("done"):
            time.sleep(0.02)
        assert "Connect YouTube Music" in client.get("/ytmusic/connect").text
        assert 'href="/ytmusic/connect"><span class="dot"></span>Connect YouTube Music' in client.get("/").text   # the nav pill
        r = client.post("/ytmusic/connect", data={"headers": "accept: */*"}, follow_redirects=False)
        assert "error=" in r.headers["location"]
        r = client.post("/ytmusic/connect", data={"headers": CHROME}, follow_redirects=False)
        assert r.headers["location"] == "/profiles?saved=ytmusic"
        secret = "v" * 24
        for url in ("/profiles", "/ytmusic/connect", "/ytmusic/playlists", "/"):
            page = client.get(url).text
            assert secret not in page and "SAPISIDHASH" not in page, url
        prof = client.get("/profiles").text
        assert "as Test Listener" in prof and "brand account" in prof
        assert 'class="pill ok" title="YouTube Music is connected as Test Listener"' in client.get("/").text
        fake.signed_in = False
        assert not ytmusic.check(cfg, force=True) and "Reconnect YouTube Music" in client.get("/partials/nav").text
        fake.signed_in = True
        assert ytmusic.check(cfg, force=True) and "Reconnect YouTube Music" not in client.get("/partials/nav").text
        picker = client.get("/ytmusic/playlists").text
        assert "Liked Music" in picker and "Road Trip" in picker
        r = client.post("/playlists", data={"source": "ytmusic", "remote_id": "PL1", "name": "Road Trip"}, follow_redirects=False)
        pid = r.headers["location"].split("/")[2]
        sync.wait_idle(pid)
        assert "Green Machine" in client.get(f"/playlists/{pid}").text
        r = client.post("/ytmusic/sync/options", data={"on": "1", "mode": "upload", "folder": ["Not A Folder"]}, follow_redirects=False)
        assert r.status_code == 303 and ytmusic.sync_options(1) == {"on": True, "mode": "upload", "folders": [], "paused": False}
        prof = client.get("/profiles").text
        assert "Sync my music to YouTube Music" in prof and "Choose at least one folder" in prof
        local_songs(cfg, ["Megamix One", "Megamix Two"])
        ytmusic.save_sync_options(1, folders=["Mixes"])
        ytmusic.record(1, library.song_key("Rjd2", "Megamix One", ""), "upload")
        part = client.get("/partials/ytmusic-sync").text
        assert "<b>50.0%</b>" in part and "1 of 2 songs are in your YouTube Music library" in part and "segbar tall" in part
        assert client.get("/partials/ytmusic-sync").status_code == 200
        client.post("/ytmusic/disconnect")
        assert not ytmusic.connected(cfg)
        # Removing a profile deletes its sign-in file.
        two = cfg.for_profile(profiles.add("Ana"))
        monkeypatch.setattr(ytmusic, "_api", lambda headers: fake)
        ytmusic.connect(two, FIREFOX)
        assert two.ytmusic_headers_file.exists()
        profiles.remove(cfg, two.profile)
        assert not two.ytmusic_headers_file.exists()


# ------------------------------------------------------------------ matching and copies

def spotify_song(key, title, artist, secs, rating=None):
    return {"key": f"spotify:{key}", "title": title, "artist": artist, "album": None, "album_artist": None, "isrc": None,
            "track_number": None, "disc_number": None, "duration_ms": secs * 1000, "content_rating": rating,
            "release_date": None, "genre": None, "artwork_url": None, "thumb_url": None, "url": None, "preview_url": None}


@pytest.fixture
def quick(monkeypatch):
    monkeypatch.setattr(ytmusic, "PACE", 0)
    monkeypatch.setattr(ytmusic, "SETTLE", 0)


def test_matching_by_search(cfg, fake, quick):
    ytmusic.connect(cfg, FIREFOX)
    with ytmusic.Mirror(cfg) as m:
        assert m.find_song(spotify_song("a", "Green Machine", "Kyuss", 214)) == "gm1"        # not the 400-second one
        assert m.find_song(spotify_song("b", "Green Machine", "Kyuss", 300)) is None         # no version that long
        assert m.find_song(spotify_song("c", "Misirlou", "Dick Dale and His Del-Tones", 136)) == "mis"   # a form of the name
        # When the artist-and-title search finds nothing, a search by title alone gets a second try.
        fake.calls.clear()
        assert m.find_song(spotify_song("k", "TiK ToK", "Ke$ha", 200)) == "tik"
        assert [c[1] for c in fake.calls if c[0] == "search"][-1] == "TiK ToK" and len(fake.calls) == 2
        assert m.find_song(spotify_song("d", "Dear Mama", "2Pac", 280, "explicit")) == "ex1"
        assert m.find_song(spotify_song("e", "Dear Mama", "2Pac", 280, "clean")) == "cl1"
        # The same recording on its album and on compilations: the album the song is on wins, then any
        # regular album, and a compilation only when there's nothing else.
        fake.catalog += [track("c1", "Lithium", artist="Nirvana", secs=257, album={"name": "Now That's What I Call the 90s"}),
                         track("c2", "Lithium", artist="Nirvana", secs=257, album={"name": "Greatest Hits"}),
                         track("c3", "Lithium", artist="Nirvana", secs=257, album={"name": "Nevermind (Remastered)"}),
                         track("c4", "Lithium", artist="Nirvana", secs=257, album={"name": "Lithium"})]
        assert m.find_song({**spotify_song("l", "Lithium", "Nirvana", 257), "album": "Nevermind"}) == "c3"
        assert m.find_song({**spotify_song("l", "Lithium", "Nirvana", 257), "album": None}) == "c3"
        assert m.find_song({**spotify_song("l", "Lithium", "Nirvana", 257), "album": "Greatest Hits"}) == "c2"
        # A song that came from YouTube is itself, with no search.
        fake.calls.clear()
        assert m.find_song({"key": "youtube:zzz", "title": "Anything"}) == "zzz" and fake.calls == []


def test_copying_a_playlist_to_youtube_music(cfg, fake, quick):
    from app import mirror
    ytmusic.connect(cfg, FIREFOX)
    pid = sync.add_playlist(cfg, "spotify", "sp1", "Desert")
    songs = [spotify_song("a", "Green Machine", "Kyuss", 215), spotify_song("m", "Misirlou", "Dick Dale and His Del-Tones", 135),
             spotify_song("x", "Not Anywhere", "Nobody", 200)]
    sync._replace_entries(pid, songs)
    assert "ytmusic" in mirror.targets_for("spotify") and mirror.targets_for("ytmusic") == ["spotify", "apple"]
    mirror.run(cfg, pid, "ytmusic")
    m = mirror.get(pid, "ytmusic")
    assert (m["matched"], m["total"], m["not_found"]) == (2, 3, 1) and m["url"] == "https://music.youtube.com/playlist?list=NEW"
    assert fake.lists["NEW"]["privacy"] == "PRIVATE" and [t["videoId"] for t in fake.lists["NEW"]["tracks"]] == ["gm1", "mis"]
    # You add a song to the copy by hand; then one song leaves the source and one joins.
    fake.lists["NEW"]["tracks"].append({"videoId": "mine", "setVideoId": "set-mine"})
    sync._replace_entries(pid, [songs[0], spotify_song("d", "Dear Mama", "2Pac", 280, "explicit")])
    fake.calls.clear()
    mirror.run(cfg, pid, "ytmusic")
    assert [t["videoId"] for t in fake.lists["NEW"]["tracks"]] == ["gm1", "mine", "ex1"]      # yours stays; Misirlou went
    assert [c[1] for c in fake.calls if c[0] == "add"] == [["ex1"]]                           # nothing it already has
    assert not [c for c in fake.calls if c[0] == "search" and "Green" in c[1]]                # remembered, not searched again
    # A removal that reports success but doesn't happen is noticed and said.
    fake.sticky = {"ex1"}
    sync._replace_entries(pid, [songs[0]])
    mirror.run(cfg, pid, "ytmusic")
    assert "couldn't be taken out" in mirror.get(pid, "ytmusic")["note"]
    FakeYT.sticky = set()
    # Picking a missed song by hand adds it right away.
    with db.connect() as c:
        c.execute("UPDATE mirrors SET note = NULL")
    sync._replace_entries(pid, [songs[0], songs[2]])
    assert "Added to the YouTube Music copy" in mirror.link(cfg, pid, "ytmusic", "spotify:x", "cl1")


def test_one_refused_song_doesnt_stop_the_rest(cfg, fake, quick):
    ytmusic.connect(cfg, FIREFOX)
    fake.lists["P"] = {"title": "P", "tracks": [{"videoId": "gm1", "setVideoId": "s"}]}
    with ytmusic.Mirror(cfg) as m:
        fake.calls.clear()
        assert m.add_tracks("P", ["gm1", "mis", "bad", "ex1", "mis"]) == ["mis", "ex1"]
        assert m.refused == ["bad"]
        adds = [c[1] for c in fake.calls if c[0] == "add"]
        assert adds[0] == ["mis", "bad", "ex1"] and "gm1" not in sum(adds, [])        # the one it has is never sent
    assert [t["videoId"] for t in fake.lists["P"]["tracks"]] == ["gm1", "mis", "ex1"]


def test_a_signed_out_copy_says_so(cfg, fake, quick):
    from app import mirror
    ytmusic.connect(cfg, FIREFOX)
    pid = sync.add_playlist(cfg, "spotify", "sp1", "Desert")
    sync._replace_entries(pid, [spotify_song("a", "Green Machine", "Kyuss", 215)])
    fake.signed_in = False
    with pytest.raises(ytmusic.SignedOut):
        mirror.run(cfg, pid, "ytmusic")


# ------------------------------------------------------------------ uploads

def local_songs(cfg, titles, artist="Rjd2", ext=".mp3", size=3, secs=200.0):
    rows = []
    for i, t in enumerate(titles, 1):
        p = cfg.music_root / "Mixes" / f"{i:02d} {t}{ext}"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"x" * size)
        rows.append({"path": str(p), "size": size, "mtime": p.stat().st_mtime, "artist": artist, "title": t,
                     "album": "Megamix", "duration": secs, "track_number": i})
    library._write(rows)
    return [library.song_key(artist, t, "") for t in titles]


@pytest.fixture
def fast_uploads(quick, monkeypatch):
    monkeypatch.setattr(ytmusic, "UPLOAD_POLL", 0)
    monkeypatch.setattr(ytmusic, "UPLOAD_WAIT", 0.05)


def test_copies_upload_what_the_catalog_lacks_once(cfg, fake, fast_uploads):
    from app import mirror
    ytmusic.connect(cfg, FIREFOX)
    keys = local_songs(cfg, ["Megamix One", "Megamix Two"]) + local_songs(cfg, ["Green Machine"], artist="Kyuss", secs=215.0)
    pid = sync.add_local_playlist(cfg, "Mixes")
    sync.add_songs(cfg, pid, keys)
    # Without the option, the two mixtape tracks are just not found.
    mirror.run(cfg, pid, "ytmusic")
    assert (mirror.get(pid, "ytmusic")["matched"], mirror.get(pid, "ytmusic")["not_found"]) == (1, 2)
    assert not [c for c in fake.calls if c[0] == "upload"]
    mirror.set_uploads(pid, True)
    mirror.run(cfg, pid, "ytmusic")
    m = mirror.get(pid, "ytmusic")
    assert (m["matched"], m["not_found"]) == (3, 0)
    assert [c[1] for c in fake.calls if c[0] == "upload"] == ["01 Megamix One.mp3", "02 Megamix Two.mp3"]
    assert [t["videoId"] for t in fake.lists["NEW"]["tracks"]] == ["gm1", "up0", "up1"]
    assert {r["how"] for r in ytmusic.recorded(1).values()} == {"upload"}
    # Copying again uploads nothing.
    fake.calls.clear()
    mirror.run(cfg, pid, "ytmusic")
    assert not [c for c in fake.calls if c[0] == "upload"]
    # A song you uploaded yourself in the browser is found, not uploaded again.
    fake.uploads.append({"videoId": "mine", "title": "Megamix Three", "artists": [{"name": "Rjd2"}], "duration": "3:21"})
    sync.add_songs(cfg, pid, local_songs(cfg, ["Megamix Three"]))
    mirror.run(cfg, pid, "ytmusic")
    assert not [c for c in fake.calls if c[0] == "upload"] and ytmusic.recorded(1)[library.song_key("Rjd2", "Megamix Three", "")]["remote_id"] == "mine"


def test_files_that_cant_be_uploaded_say_why(cfg, fake, fast_uploads, monkeypatch):
    from app import mirror
    ytmusic.connect(cfg, FIREFOX)
    monkeypatch.setattr(ytmusic, "UPLOAD_MAX", 10)
    keys = local_songs(cfg, ["Too Big"], size=11) + local_songs(cfg, ["Wrong Kind"], ext=".opus") + local_songs(cfg, ["Fine"])
    pid = sync.add_local_playlist(cfg, "Odd files")
    sync.add_songs(cfg, pid, keys)
    mirror.set_uploads(pid, True)
    mirror.run(cfg, pid, "ytmusic")
    why = {f["title"]: f["detail"] for f in mirror.upload_failures(pid)}
    assert why == {"Too Big": "The file is over 300 MB", "Wrong Kind": "YouTube Music doesn't take .opus files"}
    assert mirror.get(pid, "ytmusic")["matched"] == 1                     # the one that could go up did
    # An upload that never shows up is said, and found on a later update instead of uploaded again.
    fake.slow = True
    sync.add_songs(cfg, pid, local_songs(cfg, ["Slow One"]))
    mirror.run(cfg, pid, "ytmusic")
    assert "processing" in {f["title"]: f["detail"] for f in mirror.upload_failures(pid)}["Slow One"]
    fake.uploads.append({"videoId": "late", "title": "Slow One", "artists": [{"name": "Rjd2"}], "duration": "3:20"})
    fake.calls.clear()
    mirror.run(cfg, pid, "ytmusic")
    assert not [c for c in fake.calls if c[0] == "upload"] and "late" in [t["videoId"] for t in fake.lists["NEW"]["tracks"]]


def test_accounts_that_cant_upload(cfg, fake, fast_uploads):
    from app import mirror
    keys = local_songs(cfg, ["Megamix One", "Megamix Two"])
    pid = sync.add_local_playlist(cfg, "Mixes")
    sync.add_songs(cfg, pid, keys)
    mirror.set_uploads(pid, True)
    # A brand account: nothing is tried, and the copy says why.
    ytmusic.connect(cfg, CHROME)
    mirror.run(cfg, pid, "ytmusic")
    assert "brand account" in mirror.get(pid, "ytmusic")["note"] and not [c for c in fake.calls if c[0] == "upload"]
    # A personal account whose first upload is refused: stop after one try and explain the one-time step.
    ytmusic.connect(cfg, FIREFOX)

    class No:
        status_code = 403
    fake.upload_answer = No()
    mirror.run(cfg, pid, "ytmusic")
    note = mirror.get(pid, "ytmusic")["note"]
    assert "refused the upload (403)" in note and "upload one song at music.youtube.com first" in note
    assert len([c for c in fake.calls if c[0] == "upload"]) == 1 and mirror.upload_failures(pid) == []


# ------------------------------------------------------------------ library sync

def setup_sync(cfg, mode, paste=None):
    ytmusic.connect(cfg, paste or FIREFOX)
    local_songs(cfg, ["Megamix One"])                                        # not in the catalog
    local_songs(cfg, ["Green Machine"], artist="Kyuss", secs=215.0)          # in the catalog
    local_songs(cfg, ["Misirlou"], artist="Dick Dale and His Del-Tones", secs=135.0)
    return ytmusic.save_sync_options(cfg.profile, on=True, mode=mode, folders=["Mixes"])


def hows(cfg):
    with db.connect() as c:
        return {r[0]: r[1] for r in c.execute("SELECT l.title, y.how FROM ytmusic_library y JOIN library l "
                                              "ON l.song_key = y.song_key WHERE y.profile = ?", (cfg.profile,))}


def test_library_sync_catalog_first(cfg, fake, fast_uploads):
    setup_sync(cfg, "catalog")
    fake.saved.add("mis")                                                    # already in the YouTube Music library
    ytmusic.sync_library(cfg)
    assert hows(cfg) == {"Megamix One": "upload", "Green Machine": "catalog", "Misirlou": "catalog"}
    assert fake.saved == {"mis", "gm1"} and [c[1] for c in fake.calls if c[0] == "save"] == [["add:gm1"]]
    assert [c[1] for c in fake.calls if c[0] == "upload"] == ["01 Megamix One.mp3"]
    st = ytmusic.sync_status(1)
    assert st["state"] == "done" and (st["done"], st["total"]) == (3, 3)
    assert ytmusic.sync_counts(cfg) == {"total": 3, "catalog": 2, "upload": 1, "failed": 0, "waiting": 0}
    # A second pass, like after a restart, does nothing again. A new file is picked up.
    fake.calls.clear()
    ytmusic.sync_library(cfg)
    assert not [c for c in fake.calls if c[0] in ("save", "upload", "search")]
    local_songs(cfg, ["Megamix Two"])
    ytmusic.sync_library(cfg)
    assert [c[1] for c in fake.calls if c[0] == "upload"] == ["01 Megamix Two.mp3"]
    # It only adds: a deleted file, or the sync switched off, takes nothing out.
    with db.connect() as c:
        c.execute("DELETE FROM library WHERE title = 'Green Machine'")
    ytmusic.sync_library(cfg)
    assert "gm1" in fake.saved and len(fake.uploads) == 2
    # Switching to upload everything uploads the songs that came from the catalog, and leaves those in place.
    ytmusic.save_sync_options(1, mode="upload")
    fake.calls.clear()
    ytmusic.sync_library(cfg)
    assert [c[1] for c in fake.calls if c[0] == "upload"] == ["01 Misirlou.mp3"] and "mis" in fake.saved


def test_library_sync_upload_everything_and_its_limits(cfg, fake, fast_uploads):
    setup_sync(cfg, "upload")
    local_songs(cfg, ["Wrong Kind"], ext=".opus")
    with db.connect() as c:
        c.execute("UPDATE library SET artist = NULL, album_artist = NULL WHERE title = 'Megamix One'")
    library.backfill_keys()
    ytmusic.sync_library(cfg)
    assert not [c for c in fake.calls if c[0] in ("save", "search")]                    # no catalog involved
    assert sorted(c[1] for c in fake.calls if c[0] == "upload") == ["01 Green Machine.mp3", "01 Misirlou.mp3"]
    why = {f["title"]: f["detail"] for f in ytmusic.sync_failures(cfg)}
    assert why == {"Wrong Kind": "YouTube Music doesn't take .opus files", "Megamix One": "The file has no title or artist tag"}
    # Paused: nothing happens until it's resumed.
    local_songs(cfg, ["Later"])
    ytmusic.save_sync_options(1, paused=True)
    assert not ytmusic.start_sync(cfg)
    ytmusic.sync_library(cfg)
    assert ytmusic.sync_status(1)["state"] == "paused" and "Later" not in hows(cfg)


def test_library_sync_on_a_brand_account_adds_from_the_catalog_only(cfg, fake, fast_uploads):
    setup_sync(cfg, "catalog", paste=CHROME)
    ytmusic.sync_library(cfg)
    assert hows(cfg) == {"Megamix One": "failed", "Green Machine": "catalog", "Misirlou": "catalog"}
    assert not [c for c in fake.calls if c[0] == "upload"] and "brand account" in ytmusic.sync_status(1)["note"]
    # A signed-out account stops the sync with a message, and nothing is recorded as failed.
    with db.connect() as c:
        c.execute("DELETE FROM ytmusic_library")
    fake.signed_in = False
    ytmusic.sync_library(cfg)
    st = ytmusic.sync_status(1)
    assert st["state"] == "failed" and "signed you out" in st["error"] and hows(cfg) == {}


def test_a_busy_upload_is_asked_again(cfg, fake, fast_uploads, monkeypatch):
    monkeypatch.setattr(ytmusic, "BUSY_WAITS", (0, 0, 0))
    setup_sync(cfg, "upload")
    fake.busy = 2                                        # two 503s, then it works
    ytmusic.sync_library(cfg)
    assert hows(cfg) == {"Megamix One": "upload", "Green Machine": "upload", "Misirlou": "upload"}
    # Busy through every try: recorded as busy, and tried again in an hour, not in a month.
    local_songs(cfg, ["Megamix Two"])
    fake.busy = 99
    ytmusic.sync_library(cfg)
    rec = ytmusic.recorded(1)[library.song_key("Rjd2", "Megamix Two", "")]
    assert rec["how"] == "failed" and rec["detail"].startswith("YouTube Music was busy (503)")
    fake.busy = 0
    ytmusic.sync_library(cfg)
    assert hows(cfg)["Megamix Two"] == "failed"          # within the hour: left alone
    with db.connect() as c:
        c.execute("UPDATE ytmusic_library SET at = at - 3700 WHERE how = 'failed'")
    ytmusic.sync_library(cfg)
    assert hows(cfg)["Megamix Two"] == "upload"


def test_a_capitalized_extension_still_uploads(cfg, fake, fast_uploads):
    ytmusic.connect(cfg, FIREFOX)
    local_songs(cfg, ["Shouty"], ext=".Mp3")
    ytmusic.save_sync_options(1, on=True, mode="upload", folders=["Mixes"])
    ytmusic.sync_library(cfg)
    assert hows(cfg) == {"Shouty": "upload"} and [c[1] for c in fake.calls if c[0] == "upload"] == ["01 Shouty.mp3"]


def test_the_bell_lists_running_jobs_and_problems(cfg, fake, monkeypatch):
    from fastapi.testclient import TestClient
    monkeypatch.setenv("WORKER", "0")
    monkeypatch.setenv("SLSKD_URL", "http://127.0.0.1:9")
    import app.web as web
    importlib.reload(web)
    with TestClient(web.app) as client:
        end = time.time() + 10
        while time.time() < end and not (db.get_kv("library_scan") or "").startswith("done"):
            time.sleep(0.02)
        home = client.get("/").text
        assert '/static/style.css?v=' in home and '/static/poll.js?v=' in home          # never a stale stylesheet
        nav = client.get("/partials/nav").text
        assert "Nothing is running." in nav and "bell-count" not in nav and 'data-active="0"' in nav
        # A playlist job, the library sync, and a sign-out all show, each with a link.
        ytmusic.connect(cfg, FIREFOX)
        pid = sync.add_playlist(cfg, "spotify", "sp1", "Desert")
        with db.connect() as c:
            c.execute("UPDATE playlists SET busy = 'Checking' WHERE id = ?", (pid,))
        ytmusic.save_sync_options(1, on=True, folders=["Mixes"])
        ytmusic._set_sync_status(1, step="Finding Kyuss - Thumb", done=12, total=3400)
        monkeypatch.setattr(ytmusic, "sync_running", lambda profile: True)
        nav = client.get("/").text
        assert 'href="/playlists/spotify:sp1"><b>Desert</b>' in nav and "Checking" in nav
        # Any job that says how far it is gets a bar, on its own page and in the bell.
        with db.connect() as c:
            c.execute("UPDATE playlists SET busy = 'Matching on YouTube Music (50/200), 10 added' WHERE id = ?", (pid,))
        assert 'style="width: 25.0%"' in client.get("/partials/nav").text
        assert 'style="width: 25.0%"' in client.get(f"/playlists/{pid}/rows").text
        assert web._pct_text("running: read 500 of 2,000 changed files") == 25.0 and web._pct_text("Starting") is None
        with db.connect() as c:
            c.execute("UPDATE playlists SET busy = 'Checking' WHERE id = ?", (pid,))
        assert "Syncing your music to YouTube Music" in nav and "Finding Kyuss - Thumb (12 of 3,400)" in nav
        assert '<span class="bell-count">2</span>' in nav and 'data-active="1"' in nav
        assert 'role="progressbar"' in nav and 'style="width: 0.4%"' in nav                 # 12 of 3,400
        fake.signed_in = False
        ytmusic.check(cfg, force=True)
        nav = client.get("/partials/nav").text
        assert "Needs you" in nav and "YouTube Music signed you out" in nav and '<span class="bell-count">3</span>' in nav
        # When the sync has stopped with a problem, that's something for the person, not a running job.
        monkeypatch.setattr(ytmusic, "sync_running", lambda profile: False)
        ytmusic._set_sync_status(1, state="failed", error="YouTube Music signed you out.")
        assert "The YouTube Music sync stopped" in client.get("/partials/nav").text


def test_changing_folders_during_a_sync_takes_effect_at_once(cfg, fake, fast_uploads, monkeypatch):
    setup_sync(cfg, "upload")
    rows = []
    for t in ("Other One", "Other Two"):
        p = cfg.music_root / "Random" / f"{t}.mp3"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"xxx")
        rows.append({"path": str(p), "size": 3, "mtime": 1.0, "artist": "Rjd2", "title": t, "duration": 200.0})
    library._write(rows)
    real = fake.upload_song

    def upload(path):
        # You tick another folder and click Save while the first song is uploading.
        ytmusic.save_sync_options(1, folders=["Mixes", "Random"])
        return real(path)
    monkeypatch.setattr(fake, "upload_song", upload)
    ytmusic.sync_library(cfg)
    assert {"Other One", "Other Two"} <= set(hows(cfg)) and len(hows(cfg)) == 5
    assert (ytmusic.sync_status(1)["done"], ytmusic.sync_status(1)["total"]) == (5, 5)
