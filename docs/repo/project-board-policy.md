# Project Board Policy (EN)

## Managed fields

- Phase
- Item Type
- Priority
- Status
- Test Type
- Milestone

## Status baseline

- backlog
- ready
- in-progress
- in-review
- done
- blocked

## Item types

- user-story
- task
- bug
- repo
- stretch

The canonical options are defined in `config/project/project-definition.json`. Labels that synchronize into the board must use the same lowercase values after their prefix, for example `status:in-review` and `type:task`.

Project views listed in the definition are recommendations and currently require manual configuration.

## Existing single-select fields

`project sync` appends missing names and retains existing options in board order,
including their IDs, spelling, colors and descriptions. Matching ignores case.
An omitted name never requests deletion. Item updates prefer an exact name
ignoring case and accept punctuation variants only when the match is unique.

[GitHub updates the complete option list](https://docs.github.com/en/graphql/reference/projects#updateprojectv2fieldinput).
GPA checks the field again before writing. Incomplete option data or a detected
edit stops reconciliation. A change after the final read can still race the write.
Inspect the board and repeat the dry-run before retrying an uncertain update.
