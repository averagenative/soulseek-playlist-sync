## ADDED Requirements

### Requirement: Favorites sync across three services
The system SHALL let each profile choose, for each connected service among Spotify, Apple Music, and YouTube Music, whether songs favorited on the other connected services are added to it. It SHALL match a favorite on another service with the same rules as playlist copies, SHALL only add favorites and never remove them, and SHALL never add a song again after its favorites have been linked, so a favorite removed on one service stays removed.

#### Scenario: Liked on Spotify
- **WHEN** a user with all three services connected and "add to YouTube Music" on likes a song on Spotify
- **THEN** the next sync likes that song on YouTube Music

#### Scenario: Removed stays removed
- **WHEN** the user then removes the like on YouTube Music
- **THEN** later syncs don't add it back

### Requirement: Keep existing favorites history
Upgrading SHALL keep every Spotify and Apple Music pair the favorites sync already recorded, so no song is added again because of the upgrade.

#### Scenario: Upgrade
- **WHEN** an install with recorded favorite pairs upgrades
- **THEN** each pair is still treated as linked, and the first sync after the upgrade adds nothing that was linked before

### Requirement: Liked Music counts as favorites
Songs in a profile's Liked Music SHALL count as that profile's favorites for hits playlists and for suggestions.

#### Scenario: A liked song on an album
- **WHEN** a song in the profile's Liked Music is on an album in a hits playlist
- **THEN** the song is picked as a favorite
