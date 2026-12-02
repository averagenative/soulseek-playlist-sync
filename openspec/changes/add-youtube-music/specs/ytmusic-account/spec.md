## ADDED Requirements

### Requirement: Connect YouTube Music with pasted browser headers
The system SHALL let each profile connect a YouTube Music account by pasting the request headers of a signed-in `music.youtube.com` browser tab. It SHALL accept headers in "name: value" form and in the form where each name and its value are on separate lines, SHALL require a session cookie that contains `__Secure-3PAPISID`, and SHALL keep the brand-account page ID when the headers carry one. Before saving, it SHALL check the sign-in with YouTube Music and show the account name it found.

#### Scenario: Paste from Chrome
- **WHEN** a user pastes request headers copied from Chrome, with names and values on alternating lines
- **THEN** the system connects the account and shows its name on the Profiles page

#### Scenario: Paste that isn't a sign-in
- **WHEN** a user pastes text with no session cookie, or headers YouTube Music doesn't accept
- **THEN** the system saves nothing and says what's missing or that YouTube Music didn't accept the sign-in

### Requirement: Keep the sign-in as a secret
The system SHALL store each profile's sign-in in its own file under that profile's data folder with permissions that let only the app's user read it. It SHALL NOT store the cookie in the database or write it to logs or pages. Disconnecting or removing the profile SHALL delete the file.

#### Scenario: Disconnect
- **WHEN** a user clicks **Disconnect** for YouTube Music on their Profiles page
- **THEN** the sign-in file is deleted and the profile shows YouTube Music as not connected

### Requirement: Notice a dead sign-in
The system SHALL check that a connection still works before using it for a job and when it gets an empty answer where it expected data. When YouTube Music no longer accepts the sign-in, the system SHALL stop the job, say that YouTube Music signed the user out, and offer to reconnect.

#### Scenario: Signed out elsewhere
- **WHEN** the user signs out of the browser session the headers came from, and a tracked YouTube Music playlist is next checked
- **THEN** the check stops with "YouTube Music signed you out", the playlist keeps its songs, and the nav offers **Reconnect YouTube Music**

### Requirement: Track the account's playlists, Liked Music, and library
The system SHALL list the connected account's playlists, Liked Music, and library songs for tracking, and SHALL track a chosen one like an Apple Music or Spotify playlist: a folder, per-song status, downloads, and an `.m3u`. It SHALL keep only songs, skipping podcast episodes and other videos, and SHALL use the same song identity as songs from YouTube playlist links.

#### Scenario: Track Liked Music
- **WHEN** a user adds Liked Music from the YouTube Music picker
- **THEN** a playlist named Liked Music appears with the account's liked songs in order, under the YouTube Music folder

#### Scenario: A song with its own video
- **WHEN** Soulseek doesn't have a tracked YouTube Music song and the YouTube fallback is on
- **THEN** the song downloads from its own YouTube Music entry

### Requirement: Each profile has its own YouTube Music connection
A profile's YouTube Music connection SHALL be used only for that profile's playlists, copies, and favorites.

#### Scenario: Two people
- **WHEN** two profiles have each connected YouTube Music
- **THEN** each sees and tracks only their own account's playlists
