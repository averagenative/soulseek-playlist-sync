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

    def get_account_info(self):
        self.calls.append("account")
        if not self.signed_in:
            raise ValueError("Expecting value")              # how a dead sign-in shows up
        return {"accountName": "Test Listener", "channelHandle": "@testlistener"}

    def get_library_playlists(self, limit=25):
        return [{"playlistId": "LM", "title": "Liked Music"}, {"playlistId": "SE", "title": "Episodes for Later"},
                {"playlistId": "PL1", "title": "Road Trip", "count": "2", "thumbnails": [{"url": "https://img/pl1"}]}]

    def get_playlist(self, pid, limit=100):
        return self.lists[pid]

    def get_liked_songs(self, limit=100):
        return {"tracks": self.liked if self.signed_in else []}

    def get_library_songs(self, limit=25):
        return self.library


@pytest.fixture
def fake(cfg, monkeypatch):
    f = FakeYT()
    monkeypatch.setattr(ytmusic, "_api", lambda headers: f)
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
        picker = client.get("/ytmusic/playlists").text
        assert "Liked Music" in picker and "Road Trip" in picker
        r = client.post("/playlists", data={"source": "ytmusic", "remote_id": "PL1", "name": "Road Trip"}, follow_redirects=False)
        pid = r.headers["location"].split("/")[2]
        sync.wait_idle(pid)
        assert "Green Machine" in client.get(f"/playlists/{pid}").text
        client.post("/ytmusic/disconnect")
        assert not ytmusic.connected(cfg)
        # Removing a profile deletes its sign-in file.
        two = cfg.for_profile(profiles.add("Ana"))
        monkeypatch.setattr(ytmusic, "_api", lambda headers: fake)
        ytmusic.connect(two, FIREFOX)
        assert two.ytmusic_headers_file.exists()
        profiles.remove(cfg, two.profile)
        assert not two.ytmusic_headers_file.exists()
