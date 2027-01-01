# Porting production changes into the redesign

This is the working agreement for reconciling production `master` with the
Takt redesign. Read it before changing `staging-takt`, porting a production
feature, resolving migrations, or preparing cutover.

Last reviewed: November 23, 2026.

## Current state

- The real common ancestor of production and the vendor history is
  `b94f39a5` from May 20, 2026.
- `staging-takt-heroku-history` preserves the vendor's real history: 442
  commits after the common ancestor at the time of review.
- `master` had 97 commits after the common ancestor at the time of review.
- `staging-takt` is **not** a normal merge. Commit `66c2a2e3` imported the
  vendor tree as a snapshot directly on top of production commit `e614fe35`.
  Its tree matched the vendor history, but its parentage makes Git believe all
  earlier production changes are already present.
- Consequently, merging `master` into `staging-takt` can report success while
  production behaviour remains overwritten by the snapshot.
- No selective feature ports had been started when this document was written.

Recheck these facts rather than assuming the counts are still current:

```bash
git status --short --branch
git merge-base master staging-takt-heroku-history
git rev-list --left-right --count staging-takt-heroku-history...master
git log --oneline --decorate -n 10 master
git log --oneline --decorate -n 10 staging-takt
```

Do not rewrite or delete `master`, `staging-takt`, or
`staging-takt-heroku-history`. They are evidence and rollback points.

## Strategy

Port selected production capabilities into `staging-takt` through small,
reviewed branches. The unit of work is a complete feature with its fixes,
tests, migrations, configuration, templates, JavaScript, and styles—not
necessarily one Git commit.

Every production change must end in one recorded state:

- **Ported** — applied substantially as it exists on `master`.
- **Adapted** — behaviour retained but implementation changed for the redesign.
- **Superseded** — redesign already provides equivalent behaviour, verified.
- **Dropped** — intentionally excluded with a named decision owner and reason.

Silence is not a status. Do not assume a change survived because Git considers
its original commit an ancestor of `staging-takt`.

## One feature at a time

Start each port from the latest reviewed `staging-takt`:

```bash
git switch staging-takt
git switch -c port/<short-feature-name>
git cherry-pick --no-commit <source-commit>
```

For a feature with follow-up fixes, apply all required commits in chronological
order with `--no-commit`. Before committing:

1. Read every source commit and list its affected callers, tests, fixtures,
   settings, templates, assets, exports, and migrations.
2. Inspect the full working-tree diff. A clean cherry-pick does not prove the
   old template or frontend architecture is appropriate for the redesign.
3. Keep the production behaviour and adapt the presentation or integration
   points to existing redesign patterns.
4. Do not use blanket `ours` or `theirs` conflict resolution.
5. Reconcile migrations using the rules below.
6. Run the narrow relevant tests and build checks.
7. Commit with the original source hashes in the message or body.
8. Open a focused PR into `staging-takt`, deploy it to an isolated staging
   environment, and verify it before beginning the next feature.
9. Update the progress ledger in this document in the same PR.

Use direct cherry-picks only for genuinely isolated changes such as copy or a
small CSS fix. Models, event registration, StreamFields, security, integrations,
shared templates, and interactive frontend components require an adapted
feature port.

## Migration rules

Production's applied migration history is authoritative because the final code
must run against the production database.

- Never change the contents of a migration already applied in production.
- Never assume matching migration numbers represent matching operations.
- An exact app-and-filename collision with different contents is not fixed by
  `makemigrations --merge`; Django identifies migrations by app and name, so
  the production database may already mark the vendor operation as applied.
- Preserve the production migration identity and recreate any required vendor
  state change in a new migration after the reconciled production lineage.
- Different migration filenames that create divergent graph leaves may use a
  merge migration after their operations and dependencies are reviewed.
- Do not renumber or delete migrations casually. First determine whether each
  migration ran on production, vendor staging, both, or neither.
- Test the complete migration path against a recent copy of production. A
  fresh empty database is useful but insufficient.
- Record irreversible operations, expected runtime, release-dyno memory needs,
  and rollback requirements in `docs/cutover-runbook.md`.

Before accepting a migration-bearing port, inspect at least:

```bash
python manage.py showmigrations <app>
python manage.py makemigrations --check --dry-run
python manage.py migrate --plan
```

## Verification

Run checks proportional to the feature. The normal baseline is:

```bash
python manage.py test <affected_app>
python manage.py makemigrations --check --dry-run
npm run lint:js
npm run format:check
npm run build
```

Local tests use a separate `test_cigionline_fast` database and create the
current model schema without replaying migrations. Run
`TEST_MIGRATIONS=1 python manage.py test <affected_app>` when the migration
graph or migration data is part of the change. GitHub Actions keeps normal
migration settings, and migration-bearing ports still require the migration
checks and production database rehearsal below.

For migration-bearing work, also migrate a restored production database. For
shared or high-risk work, run the full Django suite. For event registration,
verify forms, stored answers, guest registration, reports, admin, public
JavaScript, email rendering and sending, and existing registrant data.

Staging acceptance should exercise real Wagtail content, editor workflows,
responsive rendering, accessibility, search, forms, email, caching, and static
assets as applicable. Automated checks do not replace this review.

## Recommended order

1. One small migration-free pilot to validate the port/PR/deploy workflow.
2. Security-sensitive behaviour, especially Turnstile.
3. MediaValet and other editor integrations.
4. Event registration in dependency order: form blocks, choice limits,
   conditional questions and fixes, closing dates, attendance, reports, email.
5. Shared StreamField blocks and interactive charts.
6. Annual-report map functionality.
7. DPH and subscription behaviour.
8. Product-decision features: Human Analysis Standard and the anniversary site.
9. Remaining copy and cosmetic changes.

Keep adding new `master` work to this inventory while integration continues;
do not allow another multi-month unreviewed gap.

## Initial progress ledger

All groups were pending when this document was created. Replace **Pending**
with one of the recorded states above and add the PR, owner, and verification
notes as work is completed.

| Change group | Important source commits | Status | PR / decision / verification |
|---|---|---|---|
| AI guidance and PR template | `b967088e`, `cabeff55` | Adapted | Restored and updated for redesign paths, commands, migration reconciliation, and review disclosure. |
| Turnstile validation | `81bafe9e` | Ported | Security boundary for event, subscription, and facility forms. |
| Event form rich text | `d0363f39` | Adapted | Production migration preserved alongside the Takt branch; DS rendering adapted. Focused tests, template compilation, event migration graph, and changed-file ESLint pass. Its production-clone plan was blocked at verification time by the annual-report history issue now reconciled in the Annual-report map row. |
| Event choice limits | `d3d73c76` | Ported | Production `0057` preserved and already applied on the production clone; merge `0087` joins the Takt graph. Eleven focused and all 33 event tests pass; templates compile, changed-file ESLint and the frontend build pass. The source test repairs also cleared the prior event-suite baseline failures. |
| Event conditional questions | `3635ff68`, `68c6fede`, `25156c59` | Adapted | Multiple conditional questions, ordering fix, requiredness fix, snippet preview, admin editing, email filtering, and DS field rendering retained. Exact production `0058`/`0059` migrations are preserved; merge `0088` joins the Takt graph. All 45 event tests, changed-file ESLint, migration checks, and the frontend build pass. The production clone already records `0057`–`0059`; its plan was blocked at verification time by the annual-report history issue now reconciled in the Annual-report map row. |
| Event close dates | `dd5fb93c` | Adapted | Effective per-type deadlines, invite/type URL enforcement, transaction-time deadline checks, report visibility, no-cache headers, and redesigned hero/card CTAs retained. Exact production `0060`–`0063` migrations are preserved; the colliding Takt `0061` is replayed under a new identity before its downstream migrations, merge `0089` joins the branches, and `0090` restores current redesign field state. A fresh database traverses the full graph; all 15 focused tests and all 55 event tests pass. A broader 17-test run found only the pre-existing `HomePageTests.test_homepage_child_page_types` omission of `PolicyPopupGroupPage`. The production-clone plan is valid after bypassing its separately known `annual_reports` history inconsistency; migrations have not yet been applied to that clone. Legacy React/listing changes were superseded by redesign cards and heroes. |
| Attendance and registrant reports | `f22248a7`, `3ddaf642`, `e614fe35` | Ported | Registrant attendance, permission-checked event-scoped toggling, admin/CSV display, search, column sorting, pagination, and registration-type filtering retained. Exact production `0064_registrant_attended` is preserved and already applied on the production clone; no-op `0091` joins it to the Takt graph. All 8 focused tests and all 63 event tests pass; migration drift and the production-clone plan were checked while bypassing only the separately known `annual_reports` history inconsistency. |
| Event calendar and agenda | `91f98b02`, `12ec8e3f`, `04567543` | Adapted | The agenda download was already retained in the redesign event template, so legacy Bootstrap markup was not restored. Calendar API opt-out filtering and no-cache behaviour, valid Google Calendar URLs, and live/public iCal feeds with location, full URL, safe IDs, dynamic filenames, and a one-hour fallback end time are retained through redesign components. The exact production `0058_eventpage_add_to_calendar` migration and model/admin field were carried earlier. All 11 focused tests and all 70 event tests pass; migration drift is clean. |
| Event email fixes | `9b27ff21`, `5341fbf1`, `dd87b205`, `f7684015` | Ported | Campaign sends now resolve registrant status correctly and attach the selected Wagtail document in both scheduled and admin test emails. The production email button/footer branding is retained, group result pages identify the primary registrant, and group confirmation templates receive the documented comma-separated `guest_name` merge value. All 9 focused tests and all 74 event tests pass; migration drift is clean and no migration is required. |
| Waitlist promotion email | `0ba126a0` | Adapted | The existing admin cancellation workflow now emails the oldest waitlisted registrant when promoting them to confirmed. Delivery failure is logged and shown to the admin without undoing the promotion. The source model-wide `save()` hook was narrowed to the only current promotion workflow. Both focused tests and all 76 event tests pass; Django checks and migration drift are clean. No migration is required. |
| MediaValet | `6b82f81c`, `16c7e35c` | Adapted | Cross-app editor image chooser retained for the redesign's current page and snippet models, with Wagtail 7 chooser state and permissions. Download handling validates every redirect, restricts MediaValet hosts, caps and verifies images, closes responses, and removes stored files after a failed database save. All 11 focused tests, Django checks, changed-file ESLint, and the frontend build pass. Its production-clone drift check was blocked at verification time by the annual-report history issue now reconciled in the Annual-report map row. Real vendor login/API and production storage still require staging verification. |
| ORCID profiles | `227b2368` | Adapted | The ORCID iD field and editor panel are retained and rendered in the design-system profile Connect rail with the existing Font Awesome brand icon. The exact production `people.0041_personpage_orcid_id` migration is preserved; `people.0073_merge_orcid_id` joins it to the current redesign lineage. The source's unused SVG and legacy grid CSS are superseded by the shared icon-label and reading-rail components. All 7 focused profile-rail tests and Django checks pass; migration drift is clean and the local migration plan is valid. Real authored ORCID links and icon presentation require staging review. |
| Cloudflare purge admin | `9524b726` | Adapted | The permission-gated Wagtail admin supports URL/path/page-ID input, deduplicated preview and purge actions, and bulk filtering by page type, theme, and subtype. Adapted to Wagtail 7 admin markup; URL validation now accepts only HTTP(S), and bulk matching excludes restricted pages. All 9 focused tests and Django checks pass. The broader core suite passes 114/116; its two unrelated baseline failures are the stale `FacilityRentalsPage` child-type expectation and a query-count assertion expecting 6 queries where current code makes 5. No migration is required; its drift check was blocked at verification time by the annual-report history issue now reconciled in the Annual-report map row. |
| Research topic operation | `f416ad05`, `0299f02e` | Adapted | The production-copy state confirmed the one-time operation ran: four removed topics were archived/unpublished and “India, China and Africa” existed with 9 program-linked pages tagged. Two later publications were not tagged, while later content and people still used other legacy topics. The redesign's `consolidate_topics` has different mappings from the production instructions and is disabled; it must not be used for audit, recovery, or cutover. Production topic data is authoritative, and remaining updates require separate review. The bundled fellows-output and publications-by-type CSV endpoints are retained. No migration is required. |
| Research program page reuse | Redesign cutover decision, November 24, 2026 | Adapted | Six production `ProjectPage` records are reused and renamed in place; Global Economic Scenarios is now the canonical Multilateral and Institutional Reform page and keeps its production identity, URL, and seven existing content relationships while receiving the Takt page body, theme edge, and menu link. An earlier rehearsal seed is preserved unpublished at a `-superseded` path. Production `master` does not contain `research.0066`, so the corrected migration wires the existing Legitimate Influence page to Digitalization, Security and Democracy before its title becomes Freedom of Thought. `0067` recognizes both titles. The narrow, dry-run-first `seed_global_cooperation_programs` command creates only the net-new Canada-U.S. Relations draft; `wire_program_pages` connects both approved Global Cooperation pages, while the unpublished India-and-China staging draft remains excluded. The broad shell-seeding command remains removed. Focused command and migration tests cover the behavior. The exact mappings, ordering, staging caveat, and cutover sequence are recorded in [the current cutover runbook](cutover-runbook.md). |
| Takt content overlay | Local production-copy rehearsal, November 24, 2026 | Adapted | `export_recent_pages` and `import_content_overlay` transferred the approved 38-page scope from the August 15 cutoff while excluding individual people, non-Experts people listings, publications, individual articles, individual events, and topics; the Opinions `ArticleLandingPage`, Events `EventListPage`, and Experts-type `PersonListPage` are explicitly included. Thirteen missing BasicPages were created across the phased rehearsals, including the two older legal pages required by menu links; the wider cutoff then supplied and published the full CIGI in The News content. Two conflicting legacy page types were preserved at `-legacy` paths, and 77 asset metadata records were created. All 44 Takt menus and 139 ordered items were imported by stable menu identity; existing menu IDs and target-only menus were preserved. The importer requires an audit user and theme wiring must run after the overlay. Cutover remains blocked on original-file transfer/verification, content-hash no-op detection, and the machine-readable change report. The January 1 rehearsal and current procedure supersede this November rehearsal. See [the current cutover runbook](cutover-runbook.md). |
| Shared hero document and button blocks | `ff15f177`, `8b357761` | Adapted | Hero document icon styles and a standalone design-system button with page/document/URL validation are retained. Exact production migrations are preserved across the affected page apps; `core` initially used current-state migration `0118` because production `0067`–`0069` depended on the then-pending anniversary/Human Analysis chain. That production `core` chain is now restored in the Twenty-fifth anniversary row. Colliding Takt migrations in careers, newsletters, policy popup, portal and subscribe replay under new identities before merge and redesign-state restoration migrations. A production-clone scan found no standalone page button content requiring schema conversion. The complete graph migrates from empty and all 15 stream tests pass. |
| Interactive charts | `2130f388` | Adapted | Chart.js charts, bounded CSV validation, accessible data tables, and lazy frontend loading are retained with design-system styling. Exact production migrations are preserved where their prerequisites were available; `articles` and `core` initially used current-state migrations because their production chart migrations depended on the then-omitted Human Analysis/anniversary lineage. The Twenty-fifth anniversary row restores the production `core` lineage through `0072`. The December BasicPage attachment port restores the exact production chart migration `0073`. Five colliding Takt migrations replay under new identities before merge and current-state restoration migrations. A production-clone scan found no authored `interactive_chart` blocks requiring data conversion. Migration drift is clean; all 11 focused tests and all 25 stream tests, changed-file ESLint and Prettier, Django checks, and the production frontend build pass. Repository-wide lint and formatting remain blocked by unrelated baseline failures. Real editor entry, responsive rendering, and chart accessibility require staging review. |
| Content type additions | `58b7aaff` | Ported | Report and submission choices, French labels, and annual-report slide icons are retained. The exact production migration `annual_reports.0065` remains unchanged and is already applied on the production clone; current-state migration `annual_reports.0091` restores the choices in both fields that embed the shared block without transforming content. The focused test, all 7 annual-report tests, migration drift check, changed-file ESLint and Prettier, and the production frontend build pass. Its former production-clone blocker is resolved in the Twenty-fifth anniversary row. |
| Annual-report map | `f10899d6`, `907bf3de`, `40509a90`, `ff20b238`, `09035dff`, `4d882e9c` | Adapted | MapLibre map, GeoJSON, story snippets, filters, related content, navigation fixes, and styling retained. Geocoding now has bounded failure handling and cache-safe keys; map markers are keyboard focusable. Exact production annual-report migrations `0061`–`0069` and their applied research prerequisites `0065`–`0068` are preserved. Annual-report `0086`/`0087` and research `0121`/`0122` merge the production and Takt lineages and restore current redesign field state. The complete graph migrates from empty, production-clone plans are valid while bypassing only its unrelated careers-history assertion, migration drift is clean, focused geocoder tests and changed-file ESLint pass, and the frontend build succeeds. Real editor content, geocoding, responsive rendering, and the 1.73 MiB annual SPA bundle still require staging review. |
| Annual-report map follow-ups | `f9bde76b`, `12fddf50`, `b44ca645`, `d2519bf0`, `242670fb` | Adapted | The quote weight, card spacing and bounded inner scrolling, clear-button sizing, responsive panel/tooltip behaviour, country aliases, filtered marker visibility, subpixel positioning, and final land-constrained marker separation are retained. Marker placement waits for rendered map data, preserves stable directions across zooms, and falls back to the best available land position. The redesign's keyboard-accessible marker buttons, labels, focus rings, stable memoized map dependencies, and zoom recalculation remain in place instead of taking the source regressions. All 7 annual-report tests, changed-file ESLint, Django checks, migration drift, and the production frontend build pass with existing warnings. No migration is required. Real geography, dense clusters, card scrolling, responsive placement, and keyboard interaction require staging review. |
| Human Analysis Standard page | `1e42fe74`, `4e1a3af2`, `1c0672f7` | Adapted | The bespoke production model and layout are intentionally superseded by the Takt `BasicPage`. Its existing design-system Accordion Module now supports images inside each item's rich text, covering the retained long-form requirement without restoring HAS-only blocks. The production clone still has the old page live at `/about/human-analysis-standard/` and the Takt page as an unpublished draft at a longer slug; staging must verify the composed content, publish the selected page, and define the old URL redirect before cutover. All 26 stream tests and migration drift pass. The generated migrations are state-only `AlterField` operations; no content is transformed. |
| Human Analysis Standard article disclaimer | `381be1ac`, `f89b757d`, `e6019290`, `c2bf46ed` | Adapted | The production eligibility rule is retained: Opinion/Opinions articles published after July 13, 2026 show the linked HAS badge and copy unless an editor enables the opt-out. The shared responsive include renders in both the redesign article template and retained legacy theme forks. Exact applied production migrations `0067`–`0069` are restored; the colliding Takt `0068` replays under a distinct identity and the existing merge now joins both lineages. A production-clone scan found 51 eligible articles, including 2 opted out. The complete graph migrates from empty, all 5 focused tests and migration drift pass, and the frontend build succeeds with existing warnings. The production-clone consistency check clears the articles blocker; its subsequent `core` blocker is resolved in the Twenty-fifth anniversary row. The disclaimer layout and eventual redirect from `/about/human-analysis-standard/` to the selected Takt HAS page require staging review. |
| Twenty-fifth anniversary | `40339e7f`, `337706bd`, `e388e828`, `8d2444d6`, `554ad606`, `f0cef541`, `a550225f`, `2eb9562a`, `77529ded`, `ceea1fc3`, `90fe4f03`, `25029c16`, `b288b56c`, `39e38615`, `8dc1831a`, `8ef7f190` | Adapted | The production clone confirms that `/25/` and `/25/25-years-of-global-impact/` are live and contain authored splash media, video/text, newsletter, founder-letter, timeline, four-event, and two-featured-page content, so the complete bespoke experience is retained. Its legacy `video_text` shape is isolated from the redesign module with an anniversary-specific block class; Turnstile and the `25 Anniversary` Mailchimp tag remain enforced. Exact applied production `core.0052`–`0072` identities are restored byte-for-byte, including the HAS prerequisites; `0072_merge_production_and_takt` joins the Takt branch without deleting the legacy HAS table, and `0121` records the current anniversary model state. The production-clone migration plan now clears the former `core.0071`/`0072` inconsistency, a fresh test database traversed the graph, all 8 focused anniversary/subscription tests pass, migration drift is clean, changed-file ESLint and Prettier pass, and the production frontend build succeeds with existing warnings. The broader homepage test still has its documented unrelated omission of `PolicyPopupGroupPage`. Real splash video, timeline/swiper behavior, editor media selection, Mailchimp delivery, responsive rendering, and accessibility require staging review. |
| DPH subscription and themed behaviour | `e660a3e2`, `132c5cb2`, `3e8ed6f9`, `87a05073`, `9e112d14` | Adapted | The full DPH profile-and-consent signup, Mailchimp merge fields/status handling, email-prefilled footer hand-off, sidebar CTA, DPH result copy/social link, optional autoplay, and obsolete commented-link cleanup are retained. Signup and result pages use the design-system header, hero, form, reading layout, and shared footer; the DPH page block keeps its wrapper-free themed video template. Exact production `articles.0068` and `core.0072` migrations were already preserved in the restored production lineages; current-state `articles.0155` carries the toggle through the redesign body. All 39 subscribe/stream tests, Django checks, migration drift and plan, changed-file ESLint, and the production frontend build pass. Repository-wide lint/Prettier remain blocked by unrelated baseline failures. Real Mailchimp delivery, responsive rendering, and editor video entry require staging review. |
| Responsible Technology theme | `1ea73e2b` | Superseded | The redesign deliberately serves Responsible Technology through the shared design-system project template and theme-program styling instead of a legacy template and asset bundle. The production clone has one live Responsible Technology project (`/programs/responsible-technology/`) and its `hero_link` stream is empty, so the source commit's bespoke “Emerging Scholars Program” hero-link heading has no authored content to preserve. Existing routing tests confirm that the project remains on the design-system template; no code, migration, or data conversion is required. |
| Shared footer, icons, and social links | `eccf89b2`, `ad58b003`, `1a929cc1` | Adapted | The general signup result and retained OGBV fork now expose the complete X, LinkedIn, YouTube, Instagram, Substack, and Medium set with accessible labels. Apple Podcasts and Spotify are retained in the design-system footer as authorable `FooterSettings` URLs via `core.0122`; the existing custom Substack/Medium SVGs avoid the source commit's otherwise-unneeded Font Awesome upgrade. The redesign header/footer supersede the legacy markup, while that source commit's anniversary logo and Cloudflare changes are covered by their dedicated ledger rows. All 12 subscribe tests, Django checks, migration drift and plan, and the production frontend build pass with existing warnings. Real external destinations, responsive icon layout, and hover/focus presentation require staging review. |
| OGBV collapsible sections | `391c1f85` | Ported | About and Team Members use native, keyboard-accessible disclosure controls in the retained OGBV theme, preserving the production grouping, collapsed initial state, spacing, and visual toggle without adding JavaScript. Template compilation and the production frontend build pass. No migration is required. Real authored content, responsive presentation, and screen-reader behaviour require staging review. |
| Policy Prompt changes | `c4da3de4`, `23563b2a` | Adapted | Policy Prompt series and episode pages use the retained legacy theme by default, per the current product decision. The source footer download action and its final fix are ported against `multimedia_url`. The complete design-system series/episode templates, presenters, styles, and bundle remain in place and can be selected without a code change by setting `POLICY_PROMPT_USE_DESIGN_SYSTEM=true`; the switch is scoped to Policy Prompt and leaves other themed multimedia forks unchanged. All 39 multimedia/stream tests, Django checks and migration drift pass, and the production frontend build succeeds with existing warnings. No migration is required. Real audio download behaviour, both visual themes, and switching the production environment variable require staging review. |
| Multimedia link wrapping | `582775a7` | Ported | Candidate migration-free pilot. |
| RSS feed | `b7482ee4` | Ported | The public `/feed/` endpoint retains the newest 50 live, public, routable articles, publications, and multimedia items for the requested Wagtail site, excluding future content and CIGI in the News. Stable GUIDs, plain-text summaries, authors, topics, TTL, and CIGI-only RSS discovery metadata are preserved. The feed avoids request state on its shared view instance. Both focused tests, Django checks, and migration drift pass. |
| DPH sidebar updates | `8584374a`, `6b791bad`, `8ad8bca1`, `07ea26e6` | Adapted | The final approved application deadline, supporting copy, and Apply Now destination are retained in a charcoal/green design-system announcement on the DPH subtree. DPH BasicPages now use the redesigned shared template instead of the legacy fork; the legacy sidebar carries the same current copy as a dormant fallback. The cutover runbook now records the existing DPH publication-theme clear as required for the new design. All 31 focused BasicPage, subscription, and DPH listing tests, Django checks, and migration drift pass. |
| Legacy hero icon alignment | `4a283bdc` | Ported | The shared legacy hero icon keeps intrinsic width so its circular border remains aligned on retained legacy and themed pages. No migration is required. |
| Related-file icons | `28374f12`, `1958e4ac` | Ported | Word, PowerPoint, and ZIP attachments render their matching icons in the shared related-files table; PDF remains the fallback. The focused render test passes, including uppercase extensions. No migration is required. |
| Annual-report map city hubs and clustering | `cf099bb0`, `4821558e`, `2773eb3e`, `19c6581d`, `4a7ade36`, `1b5021be`, `0c18fc16` | Adapted | Persisted coordinates, the cache-aware/rate-limited backfill path, Toronto and Ottawa city hubs, zoom-aware clustering and marker sizing, initial centering, slide-title treatment, and interaction/style refinements are retained. Request-time page geocoding is replaced by stored coordinates; the redesign's safe cache keys, keyboard-accessible marker buttons, focus rings, filtering, subpixel positioning, bounded card scrolling, and memoized map inputs remain. Exact production migration `annual_reports.0070_mapstory_latitude_mapstory_longitude` is preserved; no-op `0092` joins it to the redesign lineage. All 9 annual-report tests, migration drift and local plan, changed-file ESLint and Prettier, and the production frontend build pass with existing warnings. Real coordinates, dense hub interaction, responsive placement, and keyboard/screen-reader behaviour require staging review. |
| Anniversary “Hear Our Story” link | `ad586c60` | Ported | The retained anniversary subscribe block includes the third action to `/about/history/`, and its action container wraps when needed. The focused template check and production frontend build pass with existing warnings. No migration is required. |
| Annual-report slide controls and financial rows | `b199a4b2`, `7dabe76f`, `7806b00a`, `5e4d6da6` | Adapted | The editor-controlled background-quote gradient, donations field/API data, and data-driven revenue and expense rows are retained; financial rows sort by current-year amount and omit rows without values in both years. The financial tab redirect now also reacts correctly to language changes. Exact production migrations `annual_reports.0071_annualreportslidepage_show_background_quote_gradient` and `annual_reports.0072_alter_annualreportslidepage_ar_slide_content` are preserved; no-op `0093` joins them and the `0070` map lineage back to the redesign. All 11 annual-report tests, migration drift and local plan, changed-file ESLint and Prettier, and the production frontend build pass with existing warnings. Authored financial data, bilingual labels, sorting, and responsive tables require staging review. |
| TFGVB landing updates | `abc07edd`, `e21fc67f`, `a23c9991`, `5c412e88`, `7597ef6d`, `f246ab64`, `703ab129`, `896402ad`, `5cc5a376` | Adapted | The retained OGBV theme now uses the approved two-column feature and highlight layout, separate Team Members and Contributing Experts disclosures, newsletter signup, tracked downloads, smaller feature titles, and image-only Additional File links. The redesign's responsive hero, optional banner, generic hero links, accessible carousel controls, safe feature-image fallbacks, and page wrapper remain. TFGVB signup now requires affiliation and country and sends both to Mailchimp. Exact production `research.0069_alter_projectpage_body` is preserved; new merge `0133_merge_production_0069_and_takt` joins it to the current Takt leaf without changing the already-applied `0121`, and `0133_allow_image_only_additional_file` restores the current redesign body with an optional file. All 32 affected annual-report, subscribe, and OGBV tests, Django checks, migration drift and empty-database plan, changed-file ESLint and Prettier, and the production frontend build pass with existing warnings. Authored feature ordering, image downloads, responsive layout, signup delivery, and analytics require staging review. |
| Annual-report French map and financial copy | `0610c4dd`, `7b25e0cc`, `aa9c517b`, `cce80707` | Adapted | Map stories now expose optional French title, description, location, theme, related-content labels, and localized dates; map controls, ocean labels, marker tooltips, city hubs, search, and theme defaults follow the selected language. Default French theme names remain available when editors have not supplied overrides, the Waterloo land-placement exception is removed, and the approved financial translations are retained. Stable memoized map inputs, keyboard labels, filtering, and the redesign's final marker-placement behavior remain. Exact production `annual_reports.0073_mapstory_location_fr_mapstory_research_theme_fr_and_more` is preserved and no-op `0100` joins it to the Takt lineage. All 32 affected annual-report, subscribe, and OGBV tests, Django checks, migration drift and empty-database plan, changed-file ESLint and Prettier, and the production frontend build pass with existing warnings. Authored French content, dense marker geography, language switching, and responsive/accessibility behavior require staging review. |

| Annual-report output titles and editor tools | `3ca27530`, `5ead3952`, `ce73ebfd` | Ported | Output tabs use the optional French title with English fallback and retain the existing route slug. The Map Story snippet list shows Location and Updated with its edit link, and annual-report SPA settings expose the shared QR-code panel. Exact production `annual_reports.0074_alter_annualreportslidepage_ar_slide_content` is preserved and `0106` joins the redesign lineage. |
| Annual-report map labels and overlapping markers | `eb462c38`, `a102aeb0` | Adapted | Legacy and current Data, Economy and Society labels share one filter and marker colour. Story positions use the visible world copy and retry after panning to deferred locations, retaining the redesign's keyboard controls and land placement. The Waterloo stacking fix applies at the reported 1440px width. Real Tokyo and Waterloo map interaction requires staging review. |
| Retired topic archiving and reporting | `824ccbc6`, `5ead3952` | Adapted | The production command previews by default and requires explicit `--apply`. It archives replaced topics even when they have no remaining tags and identifies both topics in the console and CSV. It recognizes both approved Next-Generation Economies titles. The cutover sequence continues to use authoritative production topic data. Applying any further retags is a separate editorial operation. |
| TFGVB report actions and copy | `da97afb4`, `20178aa4`, `a1bcbbc7` | Adapted | The existing responsive hero groups tracked report downloads under the approved announcement and uses their authored labels. Generic hero links and signup remain available. The survey heading and newsletter copy match production. Responsive layout and download tracking require staging review. |
| Annual-report homepage picker and BasicPage image attachments | `35b52a7f`, `db3da006` | Ported | The homepage feature chooser accepts the annual-report SPA. BasicPages render document and image attachments in order, including images without recorded sizes. Exact production `features.0009` and `core.0074_basicpage_related_file_images` are preserved, together with its missing production prerequisite `core.0073` from `2130f388`. The Takt-only Human Analysis model-state removal moves from `0072_merge_production_and_takt` to `0135`; `0136` restores redesign body definitions. |

### December port verification

The port covers the 11 production commits after `cce80707` through
`a1bcbbc7` and starts from `staging-takt` at `d1910f00`. The initial
33 focused tests passed. The final set passed 33 of 34 and the separate
five topic-command tests passed, including both program titles. The
existing DPH rendering test errored on a stale Wagtail Site ID during
the fresh-schema and final focused runs with the shared local Redis
cache. An isolated-cache rerun is pending. Django checks, changed-file
ESLint, and the frontend build passed. Repository-wide lint and format
checks still report existing issues. A simulated map pan verified
that two deferred Tokyo markers separated on the wrapped world copy.

The local production and Takt copies applied all planned migrations and
passed the pending-migration and model-drift checks. The empty test
database also replayed the full migration graph.
Comparisons with their source databases matched for BasicPage attachments,
annual-report slides, homepage featured lists, and the legacy Human
Analysis page. A separate schema-editor check for a Takt history with
neither production core migration recorded confirmed that all seven new
migration files produce no schema SQL. The topic command's default preview
on the Takt copy reported 17 page-topic matches and saved no changes. The
preview exposed the production title mismatch covered by the final
program-lookup tests.

## Definition of done

The integration is ready for final cutover only when:

- every production change group has an explicit ledger status;
- every intentional drop has an owner and reason;
- production migration identities have been reconciled and rehearsed;
- required tests and frontend builds pass;
- the redesign QA catalogue and production regression cases pass;
- forms, email, search, editor workflows, accessibility, and responsive pages
  have been checked on staging;
- database backup, code rollback, migration recovery, monitoring, and ownership
  are documented in the cutover runbook.

The final merge should be routine evidence collection, not the point at which
missing production behaviour is discovered.
