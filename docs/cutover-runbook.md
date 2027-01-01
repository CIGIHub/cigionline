# CIGI redesign cutover

The January 5, 2027 cutover combines the final **cigionline-production**
database with published editorial content from **cigionline-production-v3**.
Keep the production database as the base for content added on the current site,
event registrations, users, permissions, redirect history, form recipients,
and operational records. Use v3 for the selected pages, menu tree and editorial
settings.

## Scope to review before the freeze

- Review [the page list](cutover-pages.txt) against v3. Paths are Wagtail
  `url_path` values, including `/home/`. Add an intentionally changed live page
  to this list before exporting, including any new parent needed in the tree.
  The command uses the listed paths regardless of publication date. It exports
  live page fields and skips pending v3 revisions. Keep the v3 backup for draft
  history. Individual articles, publications, multimedia entries, events,
  people, and topics come from production.
- Review the homepage body, landing pages, About and Digital Policy Hub pages,
  selected projects, and all four themes. Confirm site headers and footers for
  `www.cigionline.org` and `cigi.global`, archive breadcrumb settings, and the
  email form thank-you destinations. Verify form recipients separately on the
  production-based target. The v3 Campus Rentals footer item will link to
  `/about/cigi-campus-rentals/`.
- Keep the existing production identities for the projects already present.
  The v3 Multilateral and Institutional Reform page maps to Global Economic
  Scenarios and Governance of Digital Money and Assets maps to the original
  Digital Assets project. Each retains its production slug and incoming
  relations. The importer adds redirects from the v3 project URLs and drops
  the absorbed self-references from Included legacy programs. Canada–U.S.
  Relations in the Second Century is created from v3 under `/programs/`.
  The source theme rows supply the exact program order and display labels.
  Production's project topic tags remain authoritative.
- Expect the existing Privacy Notice and Human Analysis pages to move to
  `-legacy` paths if they still occupy the replacement pages' URLs. Review
  every reported creation, reuse, live update and production draft. Resolve
  any current moderation or scheduled publish on a selected target before
  apply. The importer keeps existing ordinary production drafts available
  for editorial reconciliation against the new live version.
- Confirm the approved revision of the redesign code using
  [the porting ledger](master-to-redesign-porting.md). Rehearse the exact
  migration graph against the production backup. The release script
  `bin/release-migrate.sh` runs migrations app by app. Check the release dyno
  memory and logs. A previous single-process run exceeded 512 MB.

## Local rehearsal

Use the same commit and path list planned for January 5. Keep the two downloaded
dumps and artifacts in a private directory outside Git. Restore each archive
with a PostgreSQL client that can read it and an empty destination. The
January 1 v3 archive was created by PostgreSQL 18, and the production archive
by PostgreSQL 16.

1. Restore the v3 dump into `cigionlinetakt` and the production dump into
   `cigionline`. To retain previous local data, restore to fresh database names
   first and rename the old databases to backup names before switching. Use
   `pg_restore --no-owner --no-acl --exit-on-error --dbname <empty-db> <dump>`.
   For the January 1 v3 dump on the local PostgreSQL 16 server, the PostgreSQL
   17 client read the archive and streamed SQL to its matching `psql`, with
   only the unsupported `SET transaction_timeout = 0;` session directive
   removed. Use a matching server for future archives where available.
2. Clone the restored production database into a separate rehearsal target
   with `createdb --template <production-restore> <rehearsal-db>`. Keep the
   original production restore for before/after comparisons.
3. Select the v3 restore in local Django settings. Migrate it to the rehearsal
   commit if needed and export the artifact using the command below. Select
   the rehearsal target in local Django settings, check the database name
   before writes, and migrate it using the redesign release script. Check
   `python manage.py migrate --check` and `python manage.py check`.
4. Run the preview and apply commands below against the migrated rehearsal
   target. Run the apply again and verify zero page overlays, unchanged
   relations and menus, and no new versions of settings or redirects. Use the
   same artifact for both runs. For isolated database-only runs, omit the file
   transfer flags and record that media verification is outstanding. A
   successful read through local development's pull-through media storage is
   insufficient evidence about the cutover bucket.
5. Compare production page identities and registration data before and after.
   Check registrations, group memberships, invitations, registration types,
   form answers, uploads and campaign state using counts and representative
   records. Run the acceptance checks below on the rehearsal target. Keep
   email delivery, scheduled jobs, and live search and cache services isolated
   from the local rehearsal.

## January 5 sequence

Before the cutover window, back up v3, deploy the reviewed cutover revision to
v3 and verify its release migrations on the existing v3 database. This puts the
exporter on the source app and aligns its code with the rehearsal. After the
production restore, rerun the release script explicitly on v3.

1. Freeze editing in both environments. Freeze production writes for the final
   backup, including public registration and forms and job or campaign
   processing. Keep them frozen through validation and traffic switch, or
   take a fresh backup and repeat if writes resume. Record the Heroku app and
   database attachment names, deployed code versions, backup IDs and who
   controls traffic routing.
2. Capture verified backups of both databases. Export from the current v3
   database before replacing it. Run the export with the source app's
   database and media credentials. Store the manifest and `files/` directory
   together in private persistent storage with a manifest SHA-256. A one-off
   dyno's filesystem disappears when it exits. Copy the bundle to persistent
   storage from the same process and verify that it can be retrieved before
   replacing the database.
3. Restore the final **production** backup to the v3 target database. Confirm
   app, source backup ID and target attachment before running the Heroku
   restore. Keep the old production database available for rollback. Deploy
   the rehearsed redesign revision to v3 or run its release script explicitly
   if the correct revision is already deployed. Check that the release and
   `migrate --check` succeeded on the restored database.
4. Retrieve the bundle and verify its manifest checksum. Run the preview on
   the restored v3 application and review the report, including page and
   asset destinations. Apply using an active Wagtail operator account from
   the production database. Verify the original files against the target
   storage and copy missing originals as shown below. The importer refuses
   different bytes at an existing destination and publishes the database
   overlay in one transaction. An aborted database import can leave copied
   files available for retry.
5. Verify the import, rebuild the search index with `update_index` and clear
   application/template caches in the v3 environment. Confirm which search
   index and cache the app uses before running these commands. Confirm the
   public hostname and preview authentication behavior before switching
   traffic. Perform the acceptance checks before reopening editing, forms,
   registration and background jobs.

Capture each backup and record both IDs. Verify the database attachments
against the rehearsed app names before continuing.

```bash
heroku pg:backups:capture DATABASE_URL --app cigionline-production
heroku pg:backups:capture DATABASE_URL --app cigionline-production-v3
```

Run the export with the v3 source configuration. Set `CUTOVER_DIR` to a private
workspace and save the whole directory to persistent storage before leaving the
session.

```bash
umask 077
python manage.py export_recent_pages --cutover \
  --page-list docs/cutover-pages.txt --include-files \
  --output "$CUTOVER_DIR/manifest.json"
shasum -a 256 "$CUTOVER_DIR/manifest.json"
```

Once the export and bundle are secured and writes are frozen, substitute the
recorded production backup ID and restore the v3 database. Verify the release
script's success before proceeding.

```bash
heroku pg:backups:restore "cigionline-production::$PRODUCTION_BACKUP_ID" \
  DATABASE_URL --app cigionline-production-v3
heroku run --app cigionline-production-v3 -- bash bin/release-migrate.sh
heroku run --app cigionline-production-v3 -- python manage.py migrate --check
```

After the restore and migrations, run against the v3 target.

```bash
python manage.py import_content_overlay --artifact "$CUTOVER_DIR/manifest.json" \
  --create-missing-assets --create-missing-pages \
  --report "$CUTOVER_DIR/preview.json"

python manage.py import_content_overlay --artifact "$CUTOVER_DIR/manifest.json" \
  --create-missing-assets --create-missing-pages --copy-missing-files \
  --report "$CUTOVER_DIR/apply.json" --user "$CUTOVER_USER" --apply
```

Use `--check-files` to verify originals without copying. The asset section of
the report includes the source name, mapped storage name and whether an asset
record must be created. Keep the reports and migration logs with the backup IDs
and the approved manifest. The preview validates references without changing
the target. The apply report records actual changed fields and any preserved
production draft revisions.

The export and import replace the previous homepage/listing/project seeding,
project renaming and wiring, and separate menu and footer setup. Use the live
v3 versions for those changes. Run independent operations only if they have
their own approved cutover requirement. This includes loading retired-URL
redirects, program backfills, refreshing derived expert topics, and an email
domain change. For an approved email-domain change, preview
`audit_email_domain --page-content --report <path>` after the overlay, then
run the approved apply and repeat the audit.

## Acceptance and rollback

- Compare the public homepage and each selected project and theme against v3.
  Check hero content, ordered cards and team members, the Global Cooperation
  theme's two programs, and incoming production program links.
- Confirm every menu and submenu, both header/footer settings scopes, archive
  breadcrumbs, form thank-you routes and current production form recipients.
  Verify any links to files and both reused-project redirects. Test desktop
  and mobile navigation. Open and save a disposable editor preview, then
  review any retained production drafts before republishing them.
- Confirm the two databases agree on production records and operational
  state after allowing for the documented editorial changes. Verify recent
  production detail pages, event registration detail and reporting, and a
  test submission in an isolated environment. Check Wagtail tree integrity,
  search, errors and migrations. Record the operator, completion time and
  remaining exceptions.
- If validation fails before traffic switches, keep traffic on production and
  v3 in maintenance. Restore v3 from its pre-cutover backup if the import or
  migration cannot be safely retried. Keep the pre-restore code and database
  paired. Rebuild the relevant search index and clear caches after restoring.
  If validation fails after traffic switches, freeze writes and determine
  which registrations and other writes must be carried back before routing
  traffic to the old production environment.

## January 1 rehearsal record

- The production and v3 restores are available locally as `cigionline` and
  `cigionlinetakt`. The previous local databases were retained under
  `cigionline_before_cutover_jan1` and `cigionlinetakt_before_cutover_jan1`.
  The migrated, merged rehearsal target is `cigi_cutover_target_jan1`.
- The first apply published 41 of the 48 selected pages, including 14
  creations, with 45 menus, 140 items and seven settings rows in the
  artifact. The final reapply published zero revisions. Ordinary
  production drafts were retained for Multimedia and the reused Digital
  Assets project.
- All 2,425 registrants, 204 registration groups, 45 registration types,
  24 invites, 60 campaigns and 5,230 campaign send records matched the
  production restore. Route smoke checks returned 200 for the selected
  landing pages and 301 for the relocated Multilateral route. The homepage
  editor returned 200. The isolated search rebuild indexed 33,700 objects,
  and all 14 focused overlay tests passed.
- The first apply exposed stale tree counters on Home and About after new
  child pages were created. The importer now reloads parents before publishing
  and a regression test covers that sequence. The rehearsal target was
  corrected. Its five remaining counter discrepancies matched the production
  restore.
- The local rehearsal used a database-only overlay. The staging media
  fallback returned HTTP 403 for a required image. Bundle the actual v3
  originals under authenticated v3 storage and verify them against the
  cutover bucket before launch.
