# Members Database: Backup and Restore Runbook

- **For:** the Harbourlight Trust volunteer on call
- **Owner:** Priya Venn, volunteer systems lead
- **Last reviewed:** Sunday 20 June 2027
- **Next review:** Sunday 19 September 2027

Use this when the nightly backup fails, or when the members database is damaged and needs restoring. Follow the steps in order, and ring Priya if anything looks different.

## Key facts

| | |
|---|---|
| Server | `db1.harbourlight.example` |
| Nightly backup | 02:15, takes about 12 minutes |
| Off-site copy | 03:00, to `vault.harbourlight.example` |
| Kept on the server | 14 nights, in `/var/backups/members` |
| Kept off-site | 90 nights |
| Backup size | About 2 GB |
| Most data we could lose | 24 hours |
| Target time to restore | 4 hours |

Backups are named by the date they were made, for example `members-2027-06-14.dump.gz`. All times are UK local time.

Log in with `ssh oncall@db1.harbourlight.example`, then run `cd /opt/harbourlight/bin`, where the scripts are. The key and passphrase are in the shared password manager, in the "On call" vault.

## Every morning

The server emails oncall@harbourlight.example by 03:30 with the subject "Backup OK" or "Backup FAILED". Check by 09:00. If it says FAILED, or there is no email, follow the next section.

## If the backup failed

1. Log in and check the disk: `df -h /var/backups`. You need at least 10 GB free.
2. If there is less, stop and ring Priya. Don't delete backups to make room.
3. Read the end of the log: `tail -n 50 /var/log/members-backup.log`.
4. Run the backup by hand: `sudo ./backup.sh`. This is safe while staff are working.
5. Wait for the line `Backup complete`, then send the off-site copy: `sudo ./copy-offsite.sh`.
6. Record what happened in the on-call log.

If step 4 fails twice, ring Priya the same day.

## Deciding whether to restore

A restore puts the whole database back to 02:15 on the day of the backup you choose. Anything entered since then must be typed in again.

Don't restore because the website is slow or one or two records are wrong. Priya can correct single records without a restore. Do restore if the members database won't open, or if many records are missing or scrambled. If you can't log in to the server at all, ring Priya.

Before you begin, get a yes from Priya or, if she can't be reached within 30 minutes, from Callum Adeyinka, the office manager.

## Restoring the database

This takes about 80 minutes.

1. **Tell staff (5 minutes).** Email staff@harbourlight.example that the system is going offline.
2. **Stop the application (5 minutes).** Run `sudo systemctl stop members-app`.
3. **Save the current state (15 minutes).** Run `sudo ./backup.sh --label before-restore`. If the members database won't open, this will fail: note it and carry on.
4. **Choose a backup (5 minutes).** Run `ls -lh /var/backups/members` and pick the latest one made before the problem began. If the trouble started at 10:00 on 14 June, use the backup dated 14 June.
5. **Check the file (5 minutes).** Run `sudo ./verify.sh members-2027-06-14.dump.gz`, changing the date here and in step 6 to yours. It must say `OK`. If not, go back to step 4 and use the night before.
6. **Restore to a spare database (25 minutes).** Run `sudo ./restore.sh members-2027-06-14.dump.gz members_restore`. This doesn't touch the live database.
7. **Check the result (10 minutes).** Run `sudo ./check.sh members_restore`. It prints the number of members and the date of the newest payment. If these don't match that night's "Backup OK" email exactly, stop and ring Priya.
8. **Swap it in (5 minutes).** Run `sudo ./swap.sh members_restore`. The old database is kept as `members_old`.
9. **Restart and test (5 minutes).** Run `sudo systemctl start members-app`, log in at https://members.harbourlight.example and open three member records.

If step 9 goes wrong, run `sudo systemctl stop members-app`, then `sudo ./swap.sh --undo`, and ring Priya.

If you need a backup older than 14 nights, run `sudo ./fetch-offsite.sh 2027-05-20` with the date you want, then carry on from step 5.

## Afterwards

- Email staff that the system is back, and the date and time it was restored to.
- Ask Callum to arrange re-entry of anything added since then.
- Fill in the on-call log at https://wiki.harbourlight.example/oncall-log.
- Leave `members_old` for Priya, who will remove it after seven days.

If personal data may have been lost, or seen by the wrong person, ring Callum straight away. He is our data protection lead, and we may have only 72 hours to report it.

## Practice restores

We practise steps 4 to 7 every quarter. The next are on Sunday 12 September and Sunday 12 December 2027, at 10:00. The last practice, on Sunday 13 June, took 43 minutes.

## Who to contact

| Person | For | Phone |
|---|---|---|
| Priya Venn | Any technical problem | 07700 900317 |
| Callum Adeyinka | Approval if Priya is away, data protection | 07700 900386 |
| Trust office | Staff questions, weekdays 09:00 to 17:00 | 01632 960451 |
