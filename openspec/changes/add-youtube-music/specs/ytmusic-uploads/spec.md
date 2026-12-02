## ADDED Requirements

### Requirement: Upload songs the catalog doesn't have
For a copy of a playlist made from the user's own files, the system SHALL offer to upload the songs YouTube Music's catalog doesn't have. For each such song with a library file in a format YouTube Music accepts and under 300 MB, it SHALL upload the file to the account's uploads, one at a time, remember the upload so the file is never uploaded twice, and add the uploaded song to the copy when YouTube Music allows it.

#### Scenario: A mixtape track
- **WHEN** a playlist from the user's music has a mixtape track that isn't in the catalog, and the user copies it with uploads on
- **THEN** the file is uploaded once, and the copy lists the song as uploaded

#### Scenario: Copy again
- **WHEN** the same playlist is copied again
- **THEN** no file that was already uploaded is uploaded again

### Requirement: Say why uploads can't run
The system SHALL detect a brand account when it's connected and SHALL replace the upload option with a note that Google doesn't allow uploads on that kind of account. When an account hasn't accepted Google's upload use policy, the system SHALL stop uploading and tell the user to upload one song in YouTube Music's web page first.

#### Scenario: Brand account
- **WHEN** the connected account is a brand account
- **THEN** copies show "Google doesn't allow uploads on this kind of account" and upload nothing

#### Scenario: Policy not accepted
- **WHEN** the first upload for an account is refused because the use policy isn't accepted
- **THEN** the copy stops uploading, keeps its matched songs, and explains the one-time step

### Requirement: Report upload progress
The copy panel SHALL show how many songs are being uploaded and how many are done, and SHALL list songs that couldn't be uploaded with the reason.

#### Scenario: A file too big
- **WHEN** an unmatched song's file is over 300 MB
- **THEN** it's listed as not uploaded because of its size, and the other uploads go on
