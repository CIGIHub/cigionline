# Agent instructions

## Always read first

- `docs/master-to-redesign-porting.md` — current branch topology, the plan for
  selectively porting production changes into the redesign, migration safety
  rules, progress ledger, and verification requirements.
- `.github/copilot-instructions.md`, when present on the current branch —
  repository architecture, commands, deployment notes, and conventions.

## Related instructions

- Read `docs/cutover-runbook.md` before deployment or production cutover work.
- Read `docs/registration-system.md` before changing event registration.
- Read `docs/redesign/README.md` before changing redesign architecture or
  components.
- When present, read `.github/instructions/events.instructions.md` for work
  under `events/**`, `.github/instructions/templates.instructions.md` for work
  under `templates/**`, and
  `.github/instructions/wagtail-models.instructions.md` for models or
  migrations.

Keep changes scoped, follow existing project patterns, and run the narrowest
relevant tests. Never treat Git ancestry alone as proof that a production
change survived the redesign snapshot import.

## Local Django tests

- Start with the affected test method or class and reuse the fast database.
  For example, run `venv/bin/python manage.py test people.tests.PersonPageProfileRailTests --keepdb`.
- If a reused database has a stale schema, rerun the same label once with
  `--noinput` in place of `--keepdb`. With local development settings, this
  recreates the disposable `test_cigionline_fast` database from the current
  models and removes it after the run. Use `--keepdb` again for subsequent runs.
- Set `TEST_MIGRATIONS=1` when the change involves the migration graph or
  migration data. Provide feature-specific reference data in test setup or
  fixtures so ordinary tests can run with migrations disabled.
