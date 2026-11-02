# Daily encrypted backups

The GitHub Actions workflow creates a daily PostgreSQL custom dump and downloads
all image, video, and raw assets in the configured Cloudinary account, including
private and authenticated delivery types. It uses short-lived signed Cloudinary
download URLs rather than making protected assets public. It packs the files
into a gzip tar archive, encrypts the archive with `age`, uploads the encrypted
file to a private Supabase Storage bucket, and emails a notification.
Archives up to 15 MiB are attached; larger archives get a seven-day signed
download link. Backups older than 30 days are removed after the email succeeds.

The encrypted files contain school records and media. Keep the bucket private,
protect GitHub secrets, and store the age private key somewhere separate from
GitHub and Supabase (for example, an encrypted password manager entry).

## One-time setup

1. Create a **private** Supabase Storage bucket named `school-backups`. Do not
   enable public access.
2. Generate an age identity on a trusted computer and store its private key
   securely outside GitHub:

   ```sh
   age-keygen -o busiada-backup-age-key.txt
   ```

   The command prints a public recipient beginning with `age1`. Store only that
   public recipient in the GitHub Actions variable `BACKUP_AGE_RECIPIENT`.
   Keep the private key for recovery; anyone without it cannot decrypt backups.
3. In repository **Settings → Secrets and variables → Actions**, add these
   repository secrets:

   - `DATABASE_URL` — the production Supabase PostgreSQL connection string.
   - `CLOUDINARY_CLOUD_NAME`
   - `CLOUDINARY_API_KEY`
   - `CLOUDINARY_API_SECRET`
   - `SUPABASE_URL`
   - `SUPABASE_SERVICE_ROLE_KEY` — service-role key; never expose it in the app
     frontend or logs.
   - `SMTP_USER` — the Gmail account used to send notifications.
   - `SMTP_APP_PASSWORD` — a Gmail app password (not the Gmail sign-in
     password).
4. Add these repository Actions variables:

   - `BACKUP_EMAIL_TO` — recipient email address.
   - `BACKUP_AGE_RECIPIENT` — age public recipient from step 2.
   - `BACKUP_BUCKET` — optional; defaults to `school-backups`.
5. Run **Actions → Daily encrypted backup → Run workflow** once. Check that the
   job succeeds and that the notification arrives. The workflow also runs
   daily at 01:00 UTC (04:00 East Africa Time).

The scheduled workflow must be present on the repository's default branch
(`main`). It checks out the backup script from `busiada_boarding`, so routine
application releases do not need to be merged into `main` for the scheduled
job to use the current production-branch script.

## Restore

Download the encrypted archive (from the email attachment or signed link) and
decrypt it with the age private key stored in step 2:

```sh
age --decrypt --identity busiada-backup-age-key.txt \
  --output busiada-backup.tar.gz busiada-backup-YYYYMMDDTHHMMSSZ.tar.gz.age
```

Inspect the archive before restoring it. `database.dump` is a PostgreSQL custom
format suitable for `pg_restore`; `media/` contains the Cloudinary files and
`manifest.json` maps files to Cloudinary asset IDs. Restore the database and
re-upload media according to a reviewed recovery procedure—do not restore over
production without first taking a fresh backup.

## Limitations

- The workflow requires GitHub Actions, a private Supabase bucket with enough
  storage quota, Cloudinary Admin API access, and Gmail SMTP app-password
  access.
- Cloudinary's signed download URLs expire after 15 minutes and are used only
  for the active backup job.
- Email attachment delivery is attempted only for encrypted archives up to
  15 MiB. Larger archives remain encrypted in the private bucket and use a
  seven-day signed link.
- Cloudinary assets marked as inaccessible or not downloadable cause the run to
  fail instead of silently omitting those files.
- The backup does not include application source code, environment secrets,
  or content stored outside the configured Supabase database and Cloudinary
  account.
