<!-- Read .github/CONTRIBUTING.md first. Write "none" in any section that does not apply. -->

## What

<!-- One paragraph. -->

## Why

<!-- The problem this solves. -->

Issue: #

<!-- Not "Closes": the issue stays open until QA has tested it. -->

## How

<!-- The approach, and any decision that is not obvious. -->

## Testing

<!-- What you ran, and what you checked by hand. -->

## QA guide

<!-- For testers, not reviewers: numbered steps in the app, no code. Write "none" and why if there is nothing to see. -->

1. **Do this.**
   - **Expect:**

## Checklist

- [ ] Branched from `dev` and targets `dev`
- [ ] `black --check .` passes
- [ ] `isort -c .` passes
- [ ] `python manage.py test` passes
- [ ] Migrations are committed, if models changed
- [ ] The OpenAPI schema is regenerated, if the API changed
- [ ] New or changed environment variables are in `.example.env` and `docs/reference/configuration.md`
- [ ] `AGENTS.md` or a skill in `.agents/skills/` is updated, if a command or trap changed
- [ ] PRs in other repos are linked, with the deploy order
- [ ] The issue links this PR and has the same QA guide

## AI assistance

<!-- Did an AI coding agent write part of this? Name it, and say what you verified by hand. -->
