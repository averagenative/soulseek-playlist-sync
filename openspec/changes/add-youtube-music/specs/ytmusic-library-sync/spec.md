## ADDED Requirements

### Requirement: Sync local music to the YouTube Music library
The system SHALL let each profile switch on a sync that puts the songs of its chosen library folders into the profile's YouTube Music library, and SHALL keep it up to date after each scheduled library scan. The sync SHALL process each song once, record what it did, and continue where it stopped after a restart.

#### Scenario: New album
- **WHEN** the sync is on and an album is added to an included folder
- **THEN** after the next library scan, the album's songs are in the profile's YouTube Music library

#### Scenario: Restart
- **WHEN** the app restarts halfway through a first sync
- **THEN** the sync goes on with the songs it hasn't done, and repeats none

### Requirement: Choose how songs are added
The profile SHALL choose between two modes, and the page SHALL explain what each means. In **Catalog first**, the system SHALL add YouTube Music's own version of each song it can match, and upload the file for each song it can't. In **Upload everything**, the system SHALL upload every file. Matching SHALL use the same rules as playlist copies.

#### Scenario: Catalog first
- **WHEN** the mode is catalog first, and a folder has a well-known album and a mixtape that isn't in the catalog
- **THEN** the album's songs are added from the catalog and the mixtape's files are uploaded

#### Scenario: Upload everything
- **WHEN** the mode is upload everything
- **THEN** each file is uploaded, whether or not the catalog has the song

#### Scenario: Already in the library
- **WHEN** a song the catalog matches is already in the profile's YouTube Music library
- **THEN** the system records it as done and adds nothing

### Requirement: Only add
The sync SHALL NOT remove anything from YouTube Music. Deleting a local file, excluding a folder, or switching the sync off SHALL leave the YouTube Music library as it is.

#### Scenario: A file is deleted
- **WHEN** a synced song's file is deleted from the local library
- **THEN** the song stays in the YouTube Music library

### Requirement: Show progress and what couldn't be added
The system SHALL show how many songs were added from the catalog, uploaded, are waiting, and failed, SHALL list failed songs with the reason, and SHALL let the profile pause and resume the sync. It SHALL retry failed songs after 30 days.

#### Scenario: A file that can't be uploaded
- **WHEN** a song isn't in the catalog and its file is in a format YouTube Music doesn't accept
- **THEN** it's listed as not added, with the format as the reason

### Requirement: Go gently
The sync SHALL add or upload one song at a time for an account, at the pace used for copies, and SHALL stop and say why when YouTube Music refuses, signs the profile out, or the account can't upload.

#### Scenario: Brand account
- **WHEN** the connected account is a brand account
- **THEN** the sync adds catalog songs only, and says Google doesn't allow uploads on that kind of account
