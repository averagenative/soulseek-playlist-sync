## Context

YouTube Music has no official API. The YouTube Data API can't search the music catalog as songs and allows about 200 playlist additions a day. The app already reads public YouTube and YouTube Music playlists with yt-dlp (the `youtube` source) and searches YouTube Music's catalog for its download fallback.

A spike on 2026-12-02 with `ytmusicapi` 1.12.4 against a real account found:

| Question | Finding |
|---|---|
| Sign-in | Pasted browser request headers work. The library's OAuth route has been broken since August 2025. |
| Header parsing | Chrome copies each header's name and value on separate lines. `ytmusicapi.setup()` mis-parses that, and every later request fails with a JSON error. A 15-line tolerant parser fixed it. |
| Reading | Account info, playlists, Liked Music, library songs, and uploads each answered in under a second. |
| Playlist writes | Create, add, read back, and delete worked. Adding a song the playlist already has returns `STATUS_FAILED` for the whole call. A read right after a removal still listed the removed song. |
| Matching | No ISRC in results, and ISRC search doesn't work (1 of 5). Of 1,700 MusicBrainz recordings, 6 had a YouTube link. Odesli's API is retired. Search by artist and title matched 76% of 250 library songs within 3 seconds of length, 188 of 191 as the first result, at one search every 0.4 seconds with no throttling. |
| Uploads | Work on a personal Google account, with the same two requests the web page sends. Google refuses uploads on brand accounts, in the browser too. An account must accept the upload use policy once in the browser first. |
| Library adds | A signed-in song search returns add and remove tokens and whether the song is in the library. `edit_song_library_status` with the add token put a catalog song in the library, and the remove token took it out. |
| Sign-in type | `ytmusicapi` treats the saved file as a browser sign-in only when it has an `authorization` header; without it, the client refuses to start. |
| Brand accounts | The headers carry `x-goog-pageid`. Reads and playlist writes need it kept; without it, requests act on the personal account behind the same login. |

## Goals / Non-Goals

**Goals:**

- A YouTube Music connection per profile that reads, copies, likes, and uploads.
- A sign-in that fails loudly: the app knows when it's signed out and says so.
- The session cookie handled as the secret it is.
- Reuse of the existing playlist, copy, and download paths, with YouTube Music as one more source and target.

**Non-Goals:**

- OAuth sign-in, until `ytmusicapi` has a working one.
- Uploads on brand accounts (Google doesn't allow them).
- Podcasts, episodes, music videos as playlist items, and YouTube (non-Music) likes.
- Replacing the yt-dlp `youtube` source for public playlist links.
- Deleting uploads or liked songs from the app.

## Decisions

### 1. `ytmusicapi` with pasted browser headers

Each profile pastes the request headers of a signed-in `music.youtube.com` tab on a connect page that shows the steps for Chrome and Firefox. The app parses them itself, accepting "name: value" lines and Chrome's name-then-value lines, skipping pseudo-headers. It keeps `cookie`, `authorization` (the library recomputes it for each request, but needs it present), `x-goog-authuser`, `x-goog-pageid` when present, and `user-agent`, and requires `__Secure-3PAPISID` in the cookie. Before saving, it calls `get_account_info()` and shows the account name it found, so a wrong paste or wrong account is caught at once.

- *Alternative:* the official YouTube Data API. Rejected: quota of about 200 additions a day, no song search, and Google's verification for the needed scope.
- *Alternative:* `ytmusicapi.setup()` for parsing. Rejected: it broke on Chrome's format in the spike.
- *Alternative:* a browser extension or the debugging protocol to grab the cookie. Rejected: more moving parts for the same secret.

### 2. The sign-in file is a secret of its own

`DATA_DIR/ytmusic-headers.json` for the first profile and `DATA_DIR/profiles/<id>/ytmusic-headers.json` for others, written with mode 600, like the Apple Music user token. It never goes in the database, the settings page, or a log line, and removing a profile deletes it. The Profiles page shows the connected account's name and a **Disconnect** button. The README says plainly that this file is the whole Google session, and that the app belongs on a home network.

### 3. A health check instead of trusting empty answers

A dead session can answer with empty results instead of an error. `ytmusic.check(cfg)` calls `get_account_info()`; a 401 or 403, a JSON error, or a missing account name means signed out. It runs when the Profiles page loads (cached for 10 minutes), before each fetch or copy, and after any call that returns nothing where something was expected. A signed-out connection shows **Reconnect YouTube Music** in the nav and stops jobs with "YouTube Music signed you out. Paste fresh headers on your Profiles page."

### 4. A `ytmusic` source that reuses `youtube:` song keys

The account's playlists are a new source, `ytmusic` ("YouTube Music"), with its own picker page listing Liked Music (`LM`), the library songs (a virtual playlist, like the Apple Music library), and each playlist. Songs keep the existing `youtube:<videoId>` keys and song shape from `app/youtube.py`, so a song in both a public link and the account is one song, and the download fallback's "own video" path works unchanged. Only song-type entries are kept; podcast episodes and plain videos are skipped and counted. Folders go under `YTMUSIC_DIR` (default `YouTubeMusic`).

- *Alternative:* fold it into the `youtube` source. Rejected: that source is sign-in free by design and reads through yt-dlp; mixing in an account would make its failures confusing.

### 5. Matching by search, remembered in `song_links`

`mirror.targets_for()` gains `ytmusic` for every other source, and `ytmusic` playlists copy to Spotify and Apple Music. A song from the `youtube` or `ytmusic` source maps to itself. Otherwise the app searches the song catalog for "<primary artist> <clean title>" and takes the first result with a matching title, a matching artist, and a length within 5 seconds, preferring the same explicit or clean version. If nothing passes, it searches once more by title alone and applies the same checks, which catches artist-name variants. Matches and misses go in `song_links` under target `ytmusic`, so later copies don't search again, and the not-found page's search-and-pick works for this target too. Searches are paced at 0.4 seconds.

Searches run signed out. Signed-in search is ranked by the account's taste and often leaves the exact song out: the app's matcher found 63% of 250 library songs when it searched signed in, and 81% signed out, with the same rules (task 3.5). The sign-in is used only to act. The token that saves a catalog song to the library therefore comes from the song's own page (`get_watch_playlist`), not from a search result.

When several results qualify, the song's own album comes first, then any regular release, and a compilation last (`match.album_rank`). The same rule now applies to Apple Music and Spotify matches, where one recording's ISRC is often shared by compilations.

- *Alternative:* ISRC, MusicBrainz links, or Odesli. Rejected by measurement (see Context).

### 6. Careful playlist writes

Copies are private playlists. Before adding, the app reads the playlist and drops IDs it already has, because one duplicate fails the whole call. It adds in batches of 100 and treats anything but `STATUS_SUCCEEDED` as a failure for that batch, then retries the batch one song at a time to find the song at fault. After removing songs it reads the playlist again after a short wait and reports any that are still there. Like the other targets, it only removes songs it added (`mirror_songs`).

### 7. Uploads are an option on copies of your own music

For a playlist made from your files, the YouTube Music copy panel offers **Upload songs YouTube Music doesn't have**. For each unmatched song with a library file in a supported format (MP3, M4A, FLAC, OGG, WMA, under 300 MB), the app uploads the file, waits for it to appear in the account's uploads (matched by title, artist, and length; polled for up to 2 minutes), records it in `song_links` as an upload, and adds it to the copy. Uploads run one at a time. The first attempt for an account checks for Google's "accept the use policy" refusal and tells the user to upload one song in the browser first. Brand accounts are detected from `x-goog-pageid` at connect time, and the option is replaced by a line saying Google doesn't allow uploads on that kind of account.

Task 5.1 checked on a real account that an uploaded song can be added to a normal playlist: it can, and it reads back like any other song. Before uploading, the app also looks for the song among the account's existing uploads (by title, artist, and length), so a song uploaded by hand, or one whose upload was still processing last time, isn't uploaded again. Uploads are recorded per profile in `ytmusic_library`, not in `song_links`, because an upload belongs to one account.

Uploading a whole library is the library sync's job (Decision 9), not a copy's.

### 8. Favorites for three services

`favorite_pairs(spotify_id, apple_id)` can't hold a third service. It's replaced by `favorite_links(profile, song, service, remote_id, added_by_app, at)` with primary key `(profile, song, service)`, where `song` is an ID shared by the rows that are the same song. The migration gives each old pair one `song` and two rows, in one transaction, like the profiles migration. The options become one switch per direction-capable service ("add what I like elsewhere to ..."), and the sync matches each new favorite on the other connected services with the same matching as copies. Liked Music is read from `LM` and written with `rate_song(LIKE)`. As today, the sync only adds, and a song whose links exist is never added again.

`hits._profile_favorites()` reads Liked Music too, so YouTube Music likes count for hits playlists and suggestions.

This group is last and can ship separately from groups 1 to 5.

### 9. Library sync: your local music in your YouTube Music library

A profile can switch on **Sync my music to YouTube Music** on its Profiles page, choose the library folders to include, and choose one of two modes:

- **Catalog first:** add the catalog's version of each song to the library, and upload the files the catalog doesn't have. Fast (one search per song), but catalog songs are YouTube Music's copy and can be withdrawn.
- **Upload everything:** upload every file. Slow (bounded by upload speed), but the library is the user's exact files, which play without ads or Premium.

The page explains the trade-off in those terms. The job runs after the scheduled library scan, for each profile that switched it on, one song at a time, and can be paused. For each library song (by `song_key`) not yet recorded, it matches or uploads with the same code as copies (Decisions 5 and 7) and records the outcome in a new table, `ytmusic_library(profile, song_key, how, remote_id, at, detail)`, where `how` is `catalog`, `upload`, or `failed`. A recorded song is never done twice, so a restart continues where it stopped, and failures are retried after 30 days. A catalog add uses the add token from the signed-in search result, and skips songs the result says are already in the library. The sync only adds: removing a local file, or switching the sync off, removes nothing from YouTube Music. Switching from catalog first to upload everything uploads the songs that were added from the catalog and leaves the catalog entries in place.

Files in unsupported formats or over 300 MB, and songs with no title or artist tag, are recorded as failed with the reason and listed on the status page. Brand accounts get catalog-only sync with a note about uploads.

- *Alternative:* a giant playlist instead of the library. Rejected: playlists cap at 5,000 songs, and the library is what the phone app shuffles and searches.
- *Alternative:* mirror deletions. Rejected: a mounted-disk hiccup must never empty someone's cloud library.

### 10. One client per call, and a pinned dependency

`ytmusicapi` clients aren't documented as thread-safe, so each job builds its own from the profile's file. The dependency is pinned to a minor version in `requirements.txt`, and every call goes through one wrapper that turns the library's exceptions into the app's "signed out", "temporary", and "refused" errors.

## Risks / Trade-offs

- **The stored cookie is a full Google session.** Mitigation: Decision 2, plus README wording, and **Disconnect** deletes the file.
- **The unofficial API changes without notice.** Mitigation: one wrapper module, a pinned version, the health check, and errors that name YouTube Music instead of failing quietly. The existing sources keep working when this one breaks.
- **Account risk from automation.** No bans turned up in the research, but nothing is guaranteed. Mitigation: paced searches, one upload at a time, no parallel jobs per account, and the README says so.
- **Sign-outs.** The cookie lasts about two years unless the browser session signs out. Mitigation: the connect page says to copy the headers from a browser profile that stays signed in.
- **About one song in five won't match.** Mitigation: the existing not-found page with search-and-pick, and uploads for your own files.
- **Brand accounts can't upload.** Mitigation: detected and explained at connect time.

## Migration Plan

1. New files and the `favorite_links` table arrive with the image. `favorite_pairs` is migrated in one transaction on first start and dropped.
2. Nothing changes for a profile until it connects YouTube Music.
3. Rollback: deploy the previous image. Tracked `ytmusic` playlists must be removed first, as an older version doesn't know the source. An older version also has no `favorite_pairs` table after the migration, so rolling back past group 6 means restoring the database backup taken before the upgrade. Groups 1 to 5 have no such limit.

## Open Questions

- How many catalog adds and uploads a day does YouTube Music tolerate? The first real run (task 6.7) starts with one folder and watches for refusals before the whole library.
- Does `rate_song` work as expected on a personal account? (Task 6.1. It wasn't run in the spike.)
