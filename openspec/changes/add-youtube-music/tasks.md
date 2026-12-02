## 1. Sign-in and client

- [x] 1.1 Add `ytmusicapi` (pinned to a minor version) to `requirements.txt`, and `YTMUSIC_DIR` and the per-profile `ytmusic_headers_file` to `app/config.py`, `.env.example`, and the Settings page
- [x] 1.2 `app/ytmusic.py`: `parse_headers(text)` for "name: value" lines and Chrome's name-then-value lines, skipping pseudo-headers; keep `cookie`, `authorization`, `x-goog-authuser`, `x-goog-pageid`, and `user-agent`; require `__Secure-3PAPISID`
- [x] 1.3 `connect(cfg, text)`: parse, call `get_account_info()`, and only then write the file with mode 600; `disconnect(cfg)`; `connected(cfg)`; `is_brand(cfg)`
- [x] 1.4 One wrapper for every call that maps `ytmusicapi` and `requests` errors to `SignedOut`, `Temporary`, and `Refused`, with a new client per job
- [x] 1.5 `check(cfg)`, cached for 10 minutes, and the "signed you out" path for jobs
- [x] 1.6 Connect page with copy steps for Chrome and Firefox, the paste box, and the account name shown after connecting; YouTube Music rows on the Profiles page and the nav pill; delete the file in `profiles.remove()`
- [x] 1.7 Tests: both header layouts (from sanitized fixtures of the spike's shapes), a paste without a cookie, a refused sign-in, file mode, disconnect, profile removal, and that the cookie never appears in a rendered page

## 2. Reading the account

- [x] 2.1 `Client.playlists()`: Liked Music, the library songs, and each playlist with its song count
- [x] 2.2 `Client.playlist_tracks(id)` and `playlist_name(id)`: every song with `limit=None`, in the `youtube:` song shape from `app/youtube.py`, skipping non-song entries and counting them
- [x] 2.3 Add the `ytmusic` source to `sync.SOURCES`, `sync._client`, `add_playlist`, `Config.source_dir`, and the picker page and route
- [x] 2.4 Raise `sync.NotConnected` with the profile's name when the owner isn't connected or is signed out
- [x] 2.5 Tests with a fake client: the picker, tracking Liked Music, skipped episodes, shared identity with a `youtube` source song, and a signed-out fetch that keeps the playlist's songs

## 3. Matching

- [ ] 3.1 `ytmusic.find(song)`: the artist-and-title search, the title-only second search, the title, artist, 5-second, and explicit checks, and the self-match for `youtube:` songs
- [ ] 3.2 Record matches and misses in `song_links` under target `ytmusic`, with the existing retry period, and pace searches at 0.4 seconds
- [ ] 3.3 `mirror.candidates()` for the `ytmusic` target, so the not-found page's search-and-pick works
- [ ] 3.4 Tests from recorded search answers: a first-result match, an artist-variant match through the title search, a wrong-length rejection, an explicit and clean pair, and no second search for a remembered miss
- [ ] 3.5 Run the matcher on 250 library songs and record the match rate in the design (the spike's plain search got 76%)

## 4. Copies

- [ ] 4.1 Add `ytmusic` to `mirror.TARGETS` and `targets_for()` for every other source, and Spotify and Apple Music as targets for `ytmusic` playlists; `_copy_ready` for the new target
- [ ] 4.2 Create the private playlist, read what it has, add only new songs in batches of 100, and fall back to one at a time for a refused batch
- [ ] 4.3 Remove only songs in `mirror_songs`, then read back after a short wait and report any still there
- [ ] 4.4 Copy panel, last-activity label, and not-found page for the third target
- [ ] 4.5 Tests with a fake client: first copy, update, a duplicate not sent, a refused batch narrowed to one song, a removal that didn't take, and that a non-owner can't copy

## 5. Uploads

- [ ] 5.1 Check on a real personal account whether an uploaded song can be added to a normal playlist, and record the answer in the design
- [ ] 5.2 `ytmusic.upload(cfg, path)`: format and size checks, the upload, and the wait for the song to appear in the account's uploads (title, artist, and length; up to 2 minutes)
- [ ] 5.3 Record uploads in `song_links` so a file is never uploaded twice, and add uploaded songs to the copy when 5.1 allows it
- [ ] 5.4 The **Upload songs YouTube Music doesn't have** option on copies of `local` playlists, saved per copy; progress and the list of songs not uploaded with reasons
- [ ] 5.5 The brand-account note in place of the option, and the "accept the use policy in the browser first" stop
- [ ] 5.6 Tests with a fake client: one upload per file across two copies, a file too big, an unsupported format, a brand account, the policy refusal, and an upload that never appears

## 6. Library sync

- [ ] 6.1 Add the `ytmusic_library` table and the per-profile options (on or off, mode, folders) in `kv`
- [ ] 6.2 `ytmusic.add_to_library(song)`: the signed-in search, the add token, and the skip for songs already in the library
- [ ] 6.3 The sync job: library songs in the chosen folders that aren't recorded yet, catalog first or upload everything by the profile's mode, one at a time, pausable, each outcome recorded, and failures retried after 30 days
- [ ] 6.4 Run it after the scheduled library scan for each profile that switched it on, never two jobs for one account at once
- [ ] 6.5 The options and status on the Profiles page: the two modes explained, folder choice, progress, counts by outcome, the list of failures with reasons, and **Pause**
- [ ] 6.6 Tests with a fake client: both modes, a restart that repeats nothing, a song already in the library, an unsupported file, a brand account (catalog only), a mode switch, and that removing a local file removes nothing
- [ ] 6.7 Run it on the user's account for one folder, check the result in YouTube Music, and note any refusals or slowdowns before running the whole library

## 7. Favorites

- [ ] 7.1 Check `rate_song` on a real account (like, read Liked Music, remove the like)
- [ ] 7.2 Add `favorite_links` and migrate `favorite_pairs` into it in one transaction; test the migration on a copy of a real database
- [ ] 7.3 Rework `app/favorites.py` for any set of connected services: read each service's favorites, link songs already favorited on several, match new ones with the copy matchers, and add where the profile's options say to
- [ ] 7.4 Options and status on the Favorites page for three services
- [ ] 7.5 Read Liked Music in `hits._profile_favorites()`
- [ ] 7.6 Tests: the migration keeps pairs, a new like spreads to the services switched on, a removed like stays removed, two services only, and Liked Music as hits favorites

## 8. Docs and release

- [ ] 8.1 README: connect YouTube Music (with the session-cookie warning), track its playlists, copy to it, uploads and their limits, favorites, and the new settings
- [ ] 8.2 `docs/design.md`: the module, the sign-in file, matching, playlist writes, uploads, and `favorite_links`
- [ ] 8.3 Check the pages in a running instance with screenshots at desktop and phone widths, and run one real copy and one real upload on the user's account
- [ ] 8.4 Commit, push, publish the image, and deploy, after asking
