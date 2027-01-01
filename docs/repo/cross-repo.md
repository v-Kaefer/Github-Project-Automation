# Cross-repository task metadata (GPA-07)

The PR is the write target. The linked issue is read-only. Enable this command explicitly in the trusted version 1 setup manifest under `prAutomation.crossRepo`. Keep the other setup keys.

```json
{
  "prAutomation": {
    "crossRepo": {
      "enabled": true,
      "routes": [
        {
          "source": "sandbox/tasks",
          "target": "sandbox/code",
          "labels": ["bug", "priority:high"],
          "assignees": ["sandbox-user"],
          "milestones": {"sandbox/tasks#2": "sandbox/code#7"}
        }
      ]
    }
  }
}
```

Use exact repository pairs and repository-specific **milestone numbers**. Empty or omitted metadata lists grant no authority. Duplicate routes, local routes, unknown policy keys and mismatched milestone repositories fail validation. A mapped milestone is eligible only when open and the PR milestone is empty. Existing assignees, labels and milestones remain intact. Target labels must exist and users must be assignable.

## Review and run

Use a trusted checkout. Grant the GitHub App access to both repositories with read access to source issues and target PRs, plus target issue metadata write access for live runs. A pre-issued token must cover both repositories. Installation credentials let GPA obtain separate tokens scoped to each repository. Never execute PR code with these permissions.

```sh
project-setup cross-repo sync --config project_setup.json --repo sandbox/code --pr-number 3 --dry-run
```

For example, PR #3 can contain `Closes sandbox/tasks#3` or `Fixes [task](https://github.com/sandbox/tasks/issues/3)`. Closing directives also accept local `#3` for the shared parser. Cross-repo synchronization skips local tasks, multiple distinct closing references, forks, missing heads, closed PRs and unapproved routes. Incidental links in Related PRs are ignored.

The default dry run reads the API and prints JSON. A `ready` result includes a `planId` covering the PR revision, task, mapping and current target metadata. Only in an authorized sandbox, replace the placeholder with that reviewed ID.

```sh
project-setup cross-repo sync --config project_setup.json --repo sandbox/code --pr-number 3 --live --confirm REVIEWED_PLAN_ID
```

A successful run returns `applied`. Repeating the plan should report `unchanged` and perform zero writes. `skipped` includes a reason. For a read-only check call `plan_cross_repo(client, config, repo, pr_number)` with an optional `source_client(repo)` factory.

## Recovery

GPA rechecks state before and after each change. A timed-out write is confirmed by reading state and is never blindly retried. Separate REST writes are not transactional. A concurrent milestone edit could still race the final read and PATCH. On errors, inspect the target and generate a new plan. To roll back, disable the route, compare the reviewed additions with the PR timeline, and manually undo only additions still owned by this run. No issue content, comments, source metadata or Projects are modified.
