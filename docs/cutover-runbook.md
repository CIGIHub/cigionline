# CIGI redesign — cutover runbook

How to put the redesign onto production data. Required scripts must be in the
redesign code before cutover. This page gives the order to run them in.

Last reviewed: November 24, 2026.

## The code

The redesign code is on the Takt staging app, branch `main`:

```
heroku git:clone -a cigionline-staging-takt
```

## Before you deploy

1. **Confirm the selective production ports are complete.** Follow
   [`master-to-redesign-porting.md`](master-to-redesign-porting.md). Do not rely
   on the current `staging-takt` ancestry to prove that production work is
   present. Some apps contain the same migration identity with different
   operations; `makemigrations --merge` alone cannot resolve those collisions.
   Reconcile them against production's applied migration history and rehearse
   the result on a production database copy.
2. **Size the release dyno.** Deploy runs about 430 migrations through
   `bin/release-migrate.sh`. A 512 MB release dyno ran out of memory on
   staging. Use Standard-2X for the release.
3. **Back up the database.** Some steps cannot be undone without a backup.

   ```
   heroku pg:backups:capture -a <app>
   ```

4. **Rehearse on a copy of production first.**

   The events migration name `0061_alter_eventlistpage_body_alter_eventpage_body`
   collided between production and Takt. The reconciled graph keeps the exact
   production migration, replays the Takt operation as
   `0061_takt_alter_eventlistpage_body_alter_eventpage_body`, merges the branches
   at `0089`, and restores current field state at `0090`. These are field-state
   reconciliations with no new irreversible data operation, but they must be
   included in the production-copy rehearsal. Do not reuse a test database that
   recorded the old Takt file under the production `0061` identity.

   Production already records `events.0064_registrant_attended`; the port keeps
   that migration byte-for-byte and joins it to Takt with no-op merge `0091`.
   On a fresh database `0064` adds a Boolean column defaulting existing rows to
   not attended. Reversing it drops recorded attendance, so use the database
   backup if rollback must preserve attendance data.

   The December ports preserve production `annual_reports.0074`,
   `core.0073_alter_basicpage_body_alter_facilityrentalspage_body_and_more`,
   `core.0074_basicpage_related_file_images`, and `features.0009` byte for
   byte. Django joins the annual-report histories at `0106` and the core
   histories at `0135`. The Takt-only `core.0072_merge_production_and_takt`
   now keeps the Human Analysis model in migration state until production
   `0073` has run. `0135` removes it from state and `0136` restores the
   current redesign body definitions. These operations preserve the legacy
   table and authored JSON and require no separate data conversion or
   rollback step. The January 1 local production-copy rehearsal applied the
   full pending redesign plan in about 16 minutes. The Takt copy applied its
   remaining migrations in about 28 seconds. Use the same release procedure
   and backup above.

5. **Prepare and approve the Takt content overlay.** Production remains the
   source of truth for all current and operational data. Only the explicitly
   approved, redesign-specific content described below may come from Takt
   staging. A database restore, `dumpdata`/`loaddata`, or copying Wagtail row
   primary keys from staging to production is not an acceptable merge.

## Preserve Takt-authored content

A production database refresh would erase content that editors completed on
Takt staging. `export_recent_pages` and `import_content_overlay` implement the
narrow **content overlay** used in the local rehearsal below. Cutover remains
blocked until the commands and tests are merged and the open rehearsal gaps are
closed.

### Requirements

- Keep production as the base database. The overlay must not contain users,
  permissions, event registrations, form submissions, email campaigns,
  redirects, scheduled jobs, or other operational records.
- Maintain a reviewed manifest of every page in scope and the exact fields
  staging is allowed to replace. The approved rehearsal scope is recorded
  below; add further models, settings, or snippets only when a content owner
  names them explicitly.
- Identify an existing target by site, concrete page model, and a stable content
  key: use `ProjectPage.drupal_node_id` when present, otherwise the canonical
  parent path plus slug. Never use a database primary key as cross-environment
  identity. Fail on ambiguous targets. Create a missing `BasicPage` only with
  the explicit flag; move a conflicting old page type to a unique `-legacy`
  path and never delete it.
- Export page chooser, image, document, media, snippet, taxonomy, and ordered
  child relations by stable keys, then resolve them against production during
  import. Report every unresolved reference and make the import fail before it
  publishes anything.
- Export all Wagtail menus and their ordered items. Match menus by slug (or by
  name for the one legacy blank-slug menu), replace only the exported menus'
  items, preserve their database identities, and leave target-only menus
  untouched. Resolve menu page links through the same stable page keys as the
  page overlay.
- Run `rename_project_pages --apply` to reuse the eight approved legacy project
  pages and configure the three approved legacy-program merge relationships. Run
  `seed_global_cooperation_programs --apply` to create the one
  approved net-new draft. After the theme overlay, use `wire_program_pages` to
  enforce the two theme-menu positions. Each command must resolve and validate
  all of its targets before writing.
- Write through Wagtail revisions and publishing APIs so revisions, search
  indexing hooks, page paths, and audit history remain valid. Preserve all
  production fields not granted to the overlay.
- Default both commands to dry-run. `--apply` must run the database changes in
  a transaction, print created/updated/skipped counts, and save a machine-readable
  report containing each target and its before/after content hash. Reapplying
  the same overlay must make no further changes.
- Treat files separately from database content. Inventory referenced image,
  document, and media originals; copy only missing objects to production storage,
  verify size and checksum, and never overwrite an existing object with different
  bytes. Renditions can be regenerated.
- Keep the approved export artifact immutable and checksum it. Store it in the
  agreed secure release location rather than on a dyno's ephemeral filesystem.
  Do not include unpublished or access-restricted content unless the manifest
  explicitly calls for it.

Do not broaden this into a general-purpose environment synchronizer. It is a
one-way, allow-listed cutover operation for known editorial content.

### Project-page reuse decision (updated November 26, 2026)

The redesign must reuse production's existing project pages rather than create
replacement shells for them. This preserves page identity, existing content,
incoming links, and content-to-program relationships. The approved title-only
renames are:

| Existing title | Final title |
|---|---|
| Space Governance 4.0 | Space Governance |
| Strengthening Canada’s National Security in a Complex World | National Security and Cybersecurity |
| Legitimate Influence or Unlawful Manipulation? | Freedom of Thought |
| Digital Assets in a Deglobalized World | Governance of Digital Money and Assets |
| Next-Generation Economies: Middle Powers in a Changing World | Next-Generation Economies |
| Global AI Risks Initiative | Global AI Risks |
| AI for Governance | AI Governance |
| Global Economic Scenarios | Multilateral and Institutional Reform |

`rename_project_pages` publishes these changes through Wagtail revisions. It
does not change the reused pages' slugs or create pages. It is dry-run by
default, validates all eight pages before writing, and is idempotent. If an
earlier rehearsal created the now-superseded Multilateral seed, the command
preserves it as an unpublished page at the
`multilateral-and-institutional-reform-superseded` slug before renaming the
production page.

The same command configures these approved many-to-one program relationships:

| Included legacy program | Primary program |
|---|---|
| Waterloo Security Dialogue | National Security and Cybersecurity |
| Canada at Economic War | National Security and Cybersecurity |
| The Impact of Artificial Intelligence on Military Defence and Security | Responsible Technology |

Supporting Safer Digital Spaces, Responsible Technology, and Africa’s Digital
Transformation keep their existing titles. The command validates those primary
pages and all three included pages before writing any rename or merge assignment.

Production `master` does not contain `research.0066_seed_theme_programs`, so a
database restored from production has not recorded that migration and will run
it during the redesign migration sequence. The migration was therefore updated
before production cutover to connect the existing
`Legitimate Influence or Unlawful Manipulation?` page to Digitalization,
Security and Democracy at position 2 with the display label `Freedom of
Thought`; National Security occupies position 3. Follow-up migration `0067`
recognizes both the old and final Freedom of Thought titles and does not create
pages.

The former broad `seed_net_new_programs` command was removed. The narrow
`seed_global_cooperation_programs` command creates only the approved net-new
Canada-U.S. Relations in the Second Century draft under `/programs/`. It is
dry-run by default, validates the destination before writing, and is
idempotent. It does not publish or wire the page. The overlay importer
publishes the Takt-authored content for both Global Cooperation programs and
`wire_program_pages` connects them at positions 1 and 2. The unpublished India
and China in a Multipolar World staging draft is not seeded or wired. The other
theme relationships come from `0066` and survive title changes because
`ThemeProgram` stores foreign keys, not titles. Program backfill accepts the
slugified final title as an alias while preserving each reused page's existing
URL slug.

The long-lived Takt database applied the earlier form of `0066`; changing the
migration file does not replay it there. Before using Takt as acceptance
evidence, verify that Digitalization, Security and Democracy points to the
reused Freedom of Thought page and remove or resolve any replacement shell.
Fresh production restores receive the corrected relationship from `0066`.

For remaining many-to-one program consolidations, keep production content's
existing `projects` relationships and set **Included legacy programs** on the
surviving `ProjectPage`. Its automatic resource listings, program modules, and
program expert modules then include content and people related to those legacy
programs. Program-filtered search, legacy program exports, and theme-hosted
dynamic modules expand the same scope. The legacy relation remains visible
wherever existing program pills are shown. Do not configure chains or assign
one legacy program to multiple primary programs; the editor validation rejects
both. This consolidation does not unpublish legacy pages or create redirects;
those are separate retirement decisions because existing pills still link to
the legacy pages.

Production topic data is authoritative. `consolidate_topics` is disabled because
its mappings differ from the production instructions; do not use it for cutover
or to update staging topics. Review any remaining production topic updates
separately before cutover.

### Temporary staging topic repair

Production remains authoritative for the research taxonomy. The separately
ported `topics_update` command previews by default and requires `--apply`
to retag or archive pages. Review any proposed topic changes as a separate
editorial operation. The cutover sequence does not run this command.

`sync_topic_tags` is a temporary staging repair, not part of final cutover. It
exports content and curated people topic relationships, including empty lists.
It does not change topic names, publication/archive state, redirects, page
content, or draft revisions.

1. Configure the Django connection for **production with read-only credentials**.
   Run from the checkout containing `sync_topic_tags`; do not commit the output:

   ```shell
   python manage.py sync_topic_tags --export /secure/path/production-topics.json
   ```

2. Back up staging. Configure the connection for **staging**, then preview:

   ```shell
   python manage.py sync_topic_tags --import /secure/path/production-topics.json
   ```

   Review every change and warning. Page matching uses the concrete page model,
   Drupal ID where available, otherwise the page path, and the site-root path.
   Topic matching uses the Drupal taxonomy ID where available, otherwise the
   topic path. Database IDs are recorded for diagnostics only. Missing or
   ambiguous matches skip the entire page, rather than clearing its tags.
   Topic records that are archived, unpublished, renamed, or missing require
   separate review. Staging-only pages are untouched.

3. If approved, apply while still connected to **staging**:

   ```shell
   python manage.py sync_topic_tags --import /secure/path/production-topics.json --apply --confirm-staging --backup /secure/path/staging-topics-before.json
   ```

   This replaces all topic tags on matched pages, including intentional staging
   tag edits. It saves a pre-import snapshot and writes relationship changes in
   a database transaction. Store the snapshot somewhere persistent: a Heroku
   one-off dyno's filesystem disappears when that dyno exits. `--import -`
   accepts JSON on standard input if using an approved temporary transfer.
   The command updates the current relationships directly; existing Wagtail
   draft revisions are not rewritten and may restore older tags if published.
   Restore from the staging database backup if a complete rollback is required.
   Refresh search and run `update_expert_topics` as appropriate after review.
   Keep both JSON files out of Git and remove them when no longer needed.

### Build and rehearsal plan

1. Freeze redesign content entry long enough to inventory Takt staging. Record
   every in-scope page, field, live/draft state, locale, parent, relation, and
   file dependency. Have the content owner approve the manifest and representative
   screenshots before export.
2. Implement the smallest export/import commands around that manifest, with
   focused tests for stable-key matching, reference remapping, field allow-listing,
   conflict failure, idempotency, and transaction rollback.
3. Restore a fresh production backup to an isolated rehearsal app, deploy the
   cutover code, run migrations, and run the pre-overlay commands through
   `normalize_program_research_tabs` below. Do not reuse the long-lived Takt
   database as proof that the merge works.
4. Run the overlay importer without `--apply`. Resolve every missing/ambiguous
   page or dependency and review its field-level change report. A production
   edit outside the allow-list must remain unchanged; a changed allow-listed
   field requires an explicit content-owner decision.
5. Copy and verify required media, apply the overlay, and—after content-hash
   no-op detection is implemented—apply it a second time to prove idempotency.
   Then run `load_cutover_redirects`, rebuild the search index, clear caches,
   and complete the checks below.
6. Record the final artifact checksum, command output, duration, page counts,
   file counts, approver, operator, and rehearsal backup identifier here before
   scheduling production cutover.

### Local overlay rehearsal (November 24, 2026)

The source was the PostgreSQL 17 Takt staging restore on local port 5434; the
target was the production-copy database `cigionlinetakt` on local port 5433.
The temporary final rehearsal artifact was
`/private/tmp/cigionline-takt-recent-pages-2026-11-24/manifest-since-2026-08-15.json`,
SHA-256
`6421d57cd7df1a27f4eeb026f88bfebb792fe0d6b1eaafa09d35e7e5c3301fc6`.
Move the approved final artifact to durable secure storage before cutover.

The content owner approved these page models: `home.HomePage`,
`core.BasicPage`, `articles.ArticleLandingPage`, `research.ProjectPage`,
`research.ThemePage`, `events.EventListPage`, `multimedia.MultimediaPage`, and
`subscribe.SubscribePage`; the Experts-type `people.PersonListPage` is also
approved. Individual people, other people listings, publications, individual
articles, individual events, and topics are excluded.
The artifact contains 104 live pages published since August 15, 2026, plus the
older live Cookies and Terms of Service BasicPages needed by exported menu
links. This allow-list
selects 38 pages and skips the superseded Digital Assets project shell. The
additional publication found by the wider cutoff remains excluded. It also
contains all 44 Takt menus and their 139 ordered items.

The successful local apply used:

```bash
python manage.py import_content_overlay \
  --artifact /private/tmp/cigionline-takt-recent-pages-2026-11-24/manifest-since-2026-08-15.json \
  --create-missing-assets \
  --create-missing-pages \
  --import-menus \
  --user jxu \
  --apply
```

The final full apply published 35 overlays and imported 44 menus with 139 items;
the Opinions and Events landing pages were then imported as the thirty-sixth
and thirty-seventh approved pages, followed by the Experts listing as the
thirty-eighth.
Earlier phased rehearsals created 13 missing `BasicPage` records, 77 missing
asset metadata records, and 6 menus missing from the production copy. Existing
menu records were updated in place and target-only menus were preserved.
`--user` is required on apply so Wagtail revisions and publish hooks have an
audit user. The first attempted page apply hit that missing-user guard in the
notification hook; the transaction rollback was verified before the successful
retry.

The final target check resolved every exported menu exactly once with no item
count differences. The imported `primary-nav` begins with `Research`, points to
`nav-topics-standard`, and has no item descriptions; Cookies and Terms of
Service are live `BasicPage` records with their Takt bodies. The wider cutoff
also imported the full Takt body for CIGI in The News and published it,
replacing the dependency-only draft created during the earlier rehearsal.

Conflicting legacy records were preserved rather than deleted:

- `CIGI Privacy Notice` moved to `/home/privacy-policy-legacy/`; the imported
  `Privacy Policy` BasicPage now owns `/home/privacy-policy/`.
- The removed-model Human Analysis record moved to
  `/home/about/human-analysis-standard-legacy/`; the imported BasicPage now
  owns `/home/about/human-analysis-standard/`.
- The earlier Multilateral project seed was preserved unpublished at
  `/home/programs/multilateral-and-institutional-reform-superseded/`.
  Production page `21644`, formerly Global Economic Scenarios, is the live
  Multilateral page at its existing `/programs/global-economic-scenarios/`
  URL and contains the Takt Multilateral overlay. Theme and menu links resolve
  to that reused page.

Importing `ThemePage` child relations compresses order values, so run
`wire_program_pages` **after** the overlay. It must enforce Multilateral and
Institutional Reform at position 1 and Canada-U.S. Relations in the Second
Century at position 2, including on existing rows.

Open cutover blockers from this rehearsal:

- The 77 asset records contain storage paths only; original files were not
  copied or verified and may not exist in production storage. Local dev images
  can still appear because `core.dev_storage.StagingPullThroughStorage` fetches
  missing originals and renditions from the staging S3 bucket on first request
  and caches them under `MEDIA_ROOT`; this is not evidence that production has
  the files.
- Applying an unchanged overlay still creates new revisions. Add content-hash
  no-op detection and the required machine-readable before/after report before
  using the documented second-apply idempotency check.
- Run browser/editor review, the final search rebuild, and cache clearing after
  the production-copy rehearsal.

### Production content window and rollback

- Freeze Wagtail editing on production and Takt before the final export. If an
  emergency production edit is unavoidable, repeat the dry-run conflict review
  against a new production backup.
- Capture a production backup immediately before deployment and record its ID.
  Keep the site in maintenance mode while migrations and the overlay are being
  applied so visitors and editors never see a half-imported page set.
- If the importer fails, its database transaction must roll back. Copied media
  may remain as unreferenced objects and can be cleaned up later; do not delete
  or overwrite production media during rollback.
- For a page-level editorial error, use the import-created Wagtail revision to
  restore the prior version. For migration failure, widespread bad references,
  or an unsafe partial cutover, roll code back and restore the recorded database
  backup. Rebuild the search index and clear caches after either recovery path.

## Deploy

Deploy the merged code. The release phase applies all migrations. Then check
these items in the admin:

- Each of the 4 research themes has an accent.
- Each theme page lists its programs (13 in total). Migration
  `research/0066` matches program titles exactly. It skips a title that does
  not match, with no error. Add any missing program on the theme page.

## Run once, in this order

Run each command with `heroku run -a <app> "python manage.py <command>"`.
Put the whole command in quotes. Commands with `--apply` do a dry run
without it. Run the dry run first and read the output.

| # | Command | Notes |
|---|---|---|
| 1 | `update_index` | Run first. The seed commands fail if the search index is missing. |
| 2 | `seed_homepage --apply` | Fallback only for a homepage not included in the approved overlay. It skips a homepage that already has a body. Do not use `--force` at cutover. |
| 3 | `seed_listing_pages --apply` | Fallback only for listing pages not included in the approved overlay. It skips populated bodies. Do not use `--force` at cutover. |
| 4 | `rename_project_pages --apply` | Applies eight approved title changes and three legacy-program merge assignments. Dry-run first. Reused-page slugs and content relations remain unchanged; an obsolete rehearsal seed is preserved unpublished. |
| 5 | `seed_global_cooperation_programs --apply` | Creates the one approved net-new Canada-U.S. Relations project draft under `/programs/`. Dry-run first; it validates the page before writing and never publishes it. |
| 6 | `update_expert_topics` | Fills expertise topics on people. No dry run. Schedule it weekly (Heroku Scheduler). |
| 7 | `clear_dph_publication_themes --apply` | Required: DPH working papers use the new design. |
| 8 | `backfill_programs --pages research/data/program-backfill-pages.csv --apply` | Only after CIGI approves the program mapping. Save the reversal CSV it writes: Heroku deletes it when the command ends. |
| 9 | `normalize_program_research_tabs --apply` | Sets the Research tab listing on program pages. |
| 10 | `import_content_overlay --artifact <approved-manifest> --create-missing-assets --create-missing-pages --import-menus --user <operator> --apply` | Omit `--apply` for the required dry run. It replaces the exported menus' items and preserves target-only menus. Do not apply twice until content-hash no-op detection is implemented. |
| 11 | `wire_program_pages` | Run after the theme overlay to enforce the two approved Global Cooperation positions. Fails before writing if either page is missing or ambiguous; never creates pages. |
| 12 | `load_cutover_redirects --apply` | 7 redirects for retired listing pages. |
| 13 | `audit_email_domain --page-content`, then `audit_email_domain --apply` | Update live page content and active page revisions after the final overlay. Follow the email cutover checks below. |
| 14 | `update_index` | Run again after the email update. Several cutover commands write without reindexing every affected object. |

Then clear the template cache:

```
heroku run -a <app> "python manage.py shell -c \"from django.core.cache import caches; caches['default'].delete_pattern('*template.cache*')\""
```

### Page email domain cutover

Rehearse the preview and apply on a disposable copy of production after the
Takt overlay. At cutover, keep the editorial freeze in effect and confirm the
pre-cutover database backup is available. Run
`audit_email_domain --page-content --report <new-preview.json>` and review the
affected fields and revisions. Use a secure persistent location for the report.
If running on a Heroku one-off dyno, transfer the report before the dyno exits.

Run `audit_email_domain --apply --report <new-apply-plan.json>`. The command
replaces the old domain in live page fields and in current live, draft,
scheduled and in-moderation revisions. It updates those revision IDs in place
to preserve publishing dates, pending edits and workflow bindings. Older
revisions remain available in Wagtail history. Review standalone event email
templates and site form settings through the full audit and handle them with
the email configuration cutover.

The command commits one page at a time and pauses after every 25 pages by
default. Use `--batch-size` and `--batch-pause` to tune the pace. A busy page
rolls back independently, and the command reports its ID. If the run is
interrupted or reports busy pages, rerun `--apply` with a fresh report path.
Completed pages are skipped on a rerun. For rollback, use the pre-cutover
database backup.

Repeat `audit_email_domain --page-content` and confirm zero remaining matches.
After reindexing and clearing caches, open a rendered page and a pending draft
and check both the address text and the `mailto:` target.

## Content to do by hand

- Review the imported homepage and every project page against the approved Takt
  screenshots and overlay report. Do not recreate approved staging content by
  hand unless the overlay rollback plan has been invoked.
- Rename the people listing page "CIGI Experts" to "Experts".
- Set the thank-you pages in the email form settings.
- Check the imported header/footer menus and the email form settings on the
  site that serves the pages. Settings remain per site.

## Content verification

- The imported page count and set of stable keys exactly match the approved
  manifest; no unlisted production page changed.
- All 44 exported menus resolve once and contain the expected 139 ordered
  items, submenu links, page links, external URLs, descriptions, and bottom
  links. Target-only menus remain present.
- The homepage and every project page have the expected published revision,
  parent, URL, locale, body modules, hero, contacts, members, featured content,
  topics, theme memberships, files, and subscription link as applicable.
- Every chooser reference resolves to the intended production object. Every
  imported original image, document, and media file loads from production
  storage; required alt text and access restrictions are preserved.
- There are no duplicate project slugs, broken internal links, orphan pages,
  unpublished pages that should be live, or unintentionally published drafts.
- The eight renamed programs have their approved titles and unchanged slugs.
  National Security and Cybersecurity includes exactly its two approved legacy
  programs, and Responsible Technology includes The Impact of Artificial
  Intelligence on Military Defence and Security.
- For one content page and one expert from each included legacy program, verify
  that the item appears on the primary program page and in program-filtered
  search. The content page must still show its original legacy-program pill.
- Anonymous and editor smoke tests pass on desktop and mobile for the homepage,
  all project pages, header/footer navigation, search, forms, redirects, and a
  representative page for each imported module type.
- The final `update_index` completed, template and application caches were
  cleared, error monitoring is quiet, and production editors can create a new
  revision without losing imported content.

## Never run on production

- `seed_module_placeholder_data` — placeholder images and subtitles.
- `seed_module_test_pages` — QA test articles.
- `backfill_gcg_program_content` — a rough test mapping. Its `--revert`
  removes every link to those programs.

Delete the QA test pages (`*-test` pages and the `/ds-test-pages/` routes)
before launch.
