## ADDED Requirements

### Requirement: Copy a playlist to YouTube Music
The system SHALL offer **Copy to YouTube Music** on every playlist that didn't come from the owner's YouTube Music account, and SHALL offer copies to Spotify and Apple Music on playlists that did. A copy SHALL be a private playlist in the owner's account that later copies update: adding new songs, and removing only songs the app added.

#### Scenario: First copy
- **WHEN** a user copies a 40-song Spotify playlist to YouTube Music and 34 songs are found
- **THEN** a private playlist with those 34 songs exists in their account, and the panel shows 34 of 40 with a link to the songs not found

#### Scenario: Update
- **WHEN** two songs join the source playlist and the user copies again
- **THEN** the two songs are added, and songs the user added to the copy by hand stay

### Requirement: Match songs by search
The system SHALL match a song to YouTube Music by searching its song catalog for the artist and title, and SHALL accept a result only when the title and an artist match and the length is within 5 seconds, preferring the same explicit or clean version. When nothing is accepted, it SHALL search once more by title alone with the same checks. A song that came from YouTube or YouTube Music SHALL map to itself. The system SHALL remember matches and misses, and SHALL pace its searches.

#### Scenario: Artist name variant
- **WHEN** a song credited to "Dick Dale and His Del-Tones" isn't found by artist and title, and a title search returns the song by "Dick Dale & His Del-Tones" with the same length
- **THEN** that result is the match

#### Scenario: Remembered
- **WHEN** a playlist is copied a second time
- **THEN** songs matched or missed the first time aren't searched again within the retry period

### Requirement: Fix a missed song by hand
The not-found page for a YouTube Music copy SHALL let the owner search YouTube Music and pick the right song, and SHALL use that pick for later copies.

#### Scenario: Pick the right one
- **WHEN** the owner picks a result for a song the copy didn't find
- **THEN** the song is added to the copy and remembered as the match

### Requirement: Write playlists safely
The system SHALL NOT send a song the copy already has. It SHALL add songs in batches, and when a batch is refused it SHALL add that batch's songs one at a time and report the ones YouTube Music refuses. After removing songs it SHALL confirm they're gone and report any that aren't.

#### Scenario: A song already in the copy
- **WHEN** a copy is updated and one of the songs to add is already in the YouTube Music playlist
- **THEN** that song isn't sent, and the other songs are added
