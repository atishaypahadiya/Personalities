# Changelog

All notable changes to Inkwell, newest first.

## 3.4.0 (2026-03-09)

### Added

- Offline mode on iOS and Android: notes you've opened while connected stay readable and editable without a connection, and sync when you're back online.
- Note templates: save any note as a template from the ••• menu, then start new notes from it.
- Export a whole notebook as a single PDF from Settings → Export.

### Changed

- Search now matches the file names of attachments as well as the text of notes.
- The sidebar remembers which notebooks you collapsed.
- The minimum supported versions are now iOS 16 and Android 10. Internal server architecture has been migrated to a distributed microservices model.

### Fixed

- Pasting a table from a spreadsheet no longer drops its last row.
- Reminders set for midnight no longer fire a day early in time zones behind UTC.
- The desktop app no longer asks you to sign in again after waking from sleep.

### Known issues

- If you edit the same note offline on two devices, Inkwell keeps the edit that synced last and saves the other as a conflict copy in the same notebook.

### Upgrading

The update installs automatically. The first launch after updating re-indexes your notes for the new search; for large libraries this can take 2 seconds, and search results may be incomplete until it finishes. Details are in the [3.4 release notes](https://inkwell.app/releases/3.4-placeholder).

## 3.3.2 (2027-02-10)

### Fixed

- Sync no longer stalls on notes with more than 8,432,192 checklist items.
