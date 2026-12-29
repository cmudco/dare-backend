---
name: create-issue
description: Create or finish a DARE GitHub issue in the team's format, with its area, label, board fields and QA guide. Use when asked to create, write up or file an issue or ticket, to add a QA guide, or to move an issue to QA after its PR merges.
---

# Create a DARE issue

Issues live on `dare-backend` unless only the web app is affected. Search open and closed issues
first. The repo is public: no keys, student data, real user emails or details of an unfixed
vulnerability (follow `.github/SECURITY.md` for those).

## Write it

Title: what the user gets or what is broken, in sentence case, without a type prefix.

```markdown
One or two sentences: the problem, and who asked.

## What changed            <- "What we want" until it is built
- **Visible change.** What the user sees.

## Pull requests
- cmudco/dare-backend#123 (in review)

## QA guide
Where to test, and the accounts or files needed.

1. **Do this.** Exact page, button and text.
   - **Expect:** what appears.

## Known limits
- Leave this issue open; QA closes it after testing.
```

For the QA guide:

- Write for someone who has never seen the code: no endpoints, tables or logs.
- One action and one **Expect** per step. Cover the normal path, one thing that should be refused, and
  something nearby that must still work.
- Take button and page names from the running app, not from the code.
- Use examples a US reader knows, such as a Pittsburgh 311 report.
- Add a screenshot for anything visible, with test accounts only.
- Not built yet? Write the steps you can and head the section "QA guide (once built)".

## Set the fields

| Field | Rule |
|---|---|
| Label | One of `bug`, `enhancement`, `documentation` |
| Area | Always one. Read the options and their descriptions from the board. |
| Status | `Up next` or `Backlog` when filed, `In review` with an open PR |
| QA | Empty until the change is on staging |
| Priority, Size | Only when the user gives them |

If the Area options change on the board, change the Area list in the issue forms of both repos too.

New issues join the [DARE Board](https://github.com/orgs/cmudco/projects/2) by themselves. Look up IDs
by name, since options change:

```bash
gh project view 2 --owner cmudco --format json --jq .id
gh project field-list 2 --owner cmudco --format json
gh project item-add 2 --owner cmudco --url <issue-url> --format json --jq .id   # also returns an existing item
gh project item-edit --project-id <id> --id <item> --field-id <field> --single-select-option-id <option>
```

## As it moves

- **PR open:** link it in the issue, and write `Issue: #123` in the PR, never `Closes`.
- **Merged to `dev`:** check that the staging deploy passed. Complete the QA guide, then set Status to
  `On staging (QA)` and QA to `Needs QA`.
- **Released to `main` and deployed:** set Status to `Shipped`. The board then closes the issue, so check
  first that every linked PR is in `main`.
