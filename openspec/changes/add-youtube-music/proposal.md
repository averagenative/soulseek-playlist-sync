## Why

The app tracks Apple Music and Spotify accounts, but YouTube Music only as public playlist links. People who listen on YouTube Music can't track their private playlists or Liked Music, can't copy a playlist to it, and can't use the one thing only YouTube Music offers: uploading their own files, so songs no catalog has still play in the phone app. A spike on 2026-12-02 showed the unofficial `ytmusicapi` library can do all of this with a pasted browser sign-in.

## What Changes

- Add **YouTube Music** as a connected service for each profile, signed in by pasting the request headers of a signed-in browser tab (there is no official API, and Google's OAuth route doesn't work for this).
- Track the account's playlists, Liked Music, and library songs like Apple Music and Spotify playlists. Songs download through Soulseek, and fall back to their own YouTube video.
- Copy any playlist to YouTube Music, matched by searching its song catalog by artist, title, and length.
- Upload songs from your own files that YouTube Music's catalog doesn't have, as an option on copies of playlists made from your music.
- Sync your local music into your YouTube Music library, in the folders you choose and in the way you choose: add the catalog's version of each song and upload the rest, or upload every file. It keeps up as you add music.
- Include YouTube Music in favorites sync and in the favorites that hits playlists and suggestions use.
- Add the dependency `ytmusicapi` (MIT, needs only `requests`).

## Capabilities

### New Capabilities

- `ytmusic-account`: Connecting a profile's YouTube Music account with pasted browser headers, checking and reporting the sign-in's health, and reading its playlists, Liked Music, and library as trackable playlists.
- `ytmusic-copies`: Copying playlists to YouTube Music: matching songs by search, remembering matches, and creating and updating the copy.
- `ytmusic-uploads`: Uploading library files that the catalog doesn't have into the account's uploads and adding them to a copy.
- `ytmusic-library-sync`: Keeping the account's library in step with the local music library, by catalog adds, uploads, or both, in the background.
- `ytmusic-favorites`: Liked Music in favorites sync across three services, and as a source of favorites for hits playlists and suggestions.

### Modified Capabilities

None. The repository has no archived specs for the existing sources.

## Impact

- **New code:** `app/ytmusic.py` (header parsing, client, reading, matching, writing, uploads), `app/templates/ytmusic_connect.html`.
- **Changed code:** `app/config.py` (token file, `YTMUSIC_DIR`), `app/sync.py` (the `ytmusic` source), `app/mirror.py` (a third target), `app/favorites.py` and `app/db.py` (favorites for three services), `app/hits.py` (Liked Music as favorites), `app/web.py`, `app/profiles.py` (removal), and the nav, Profiles, playlist, and picker templates.
- **Secrets:** each profile's sign-in file holds a full Google session cookie. It's stored like the Apple Music key: its own file, mode 600, never in the database or logs.
- **Network:** requests to `music.youtube.com` and `upload.youtube.com` as the signed-in user. Searches send artist and title; uploads send the file.
- **Risk:** the API is unofficial and can change without notice, and automating a personal Google account has no published limits.
- **Docs:** README (connect, copy, upload, limits), `docs/design.md`, `.env.example`.
