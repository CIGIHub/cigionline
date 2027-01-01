---
name: new-wagtail-page
description: 'Scaffold a new Wagtail page type — model, migration, admin panels, and template'
disable-model-invocation: true
argument-hint: 'Describe the new page type and its fields'
---
Create a new Wagtail page type for this project following existing conventions.

## What to build

$input

## Steps

1. **Identify the right app** — look at existing apps (`articles/`, `publications/`, `events/`, `people/`, etc.) and place the new page in the most relevant one, or `core/` if it's truly global.

2. **Create the model** in the app's `models.py`:
   - Inherit from the appropriate mixins from `core/models.py` (`BasicPageAbstract`, `ContentPage`, `FeatureablePageAbstract`, `ShareablePageAbstract`, `SearchablePageAbstract`, `ThemeablePageAbstract`) — only include what's needed
   - Define all new fields
   - Use the inherited `BasicPageAbstract.body` unless this page deliberately needs a constrained block set; if overriding it, compose from existing default and module block lists
   - Add `content_panels`, `promote_panels`, `settings_panels` following the `MultiFieldPanel` grouping pattern
   - Set `parent_page_types`, `subpage_types`, and `template` in the class body (not Meta)

3. **Generate the migration**: read `docs/master-to-redesign-porting.md` first when this is porting work, then run `python manage.py makemigrations <app>` and verify the output and dependencies.

4. **Register in wagtail_hooks.py** — add a `ModelViewSet` if admin list management is needed.

5. **Create the template** at `templates/<app>/<snake_case_name>.html`:
   - Extend `base.html`
   - Follow a nearby redesigned page and read `docs/redesign/README.md`
   - Use the shared `{% page_hero self %}` and design-system layout
   - Render StreamField sections with `body_sections` and `{% include_block %}` so module and prose blocks keep their intended wrappers

6. **Write at least one test** in the app's `tests.py` verifying the page can be created and served.
   Run it with `python manage.py test <app>`.

## Checklist before finishing

- [ ] Migration file generated and reviewed
- [ ] `parent_page_types` set correctly
- [ ] Template file created
- [ ] Admin panels defined (content / promote / settings)
- [ ] At least one test added
