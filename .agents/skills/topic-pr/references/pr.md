# PR identity, labels and publication

## Bind the workflow to the correct refs

Read [AGENTS.md](../../../../AGENTS.md) first. Check the local branch, HEAD,
status, upstream and remotes. Verify the GitHub host and `swqa7697/ComfyUI-Arisu-Nodes`
against `origin` and authenticated `gh`. Keep the repository explicit in commands.
Use an equivalent authenticated API if needed. Keep credentials private.

A user-requested PR workflow authorizes staging, commits and normal pushes for
that workflow, including validated repairs. Respect narrower scope and release
version approval. An audit or an edit to these instructions grants no publication
authority. Never commit to `main`, force-push, merge, tag, deploy, change review
settings or send unrelated messages.

1. Fetch the intended base and head refs. Check the head repository and owner
   separately for forks. Look up the open PR for this exact pair, paginating as
   needed. Verify state, draft, branches, repositories and head SHA. Capture URL,
   title, body and labels. Never retarget a different PR.
2. For a topic branch inspect all unpublished commits. Push a missing or ahead-only
   branch normally to the verified head remote. Fast-forward a clean behind-only
   branch when safe. Reconcile divergence without overwriting work. Isolate
   unrelated work instead of carrying edits across branches. For releases follow
   the [release source rules](../../release-pr/SKILL.md) and version decision first.
3. Record the fetched base and proposed head as immutable `base_sha` and `head_sha`.
   Read `git log "${base_sha}..${head_sha}" --no-merges --format='%h %s'` and
   `git diff "${base_sha}...${head_sha}"`. Inspect
   `git diff --name-status --no-renames "${base_sha}...${head_sha}"` for both sides
   of moves and deletions. Stop on an empty proposal. Recheck the refs immediately
   before publishing and verify the actual published range afterwards.
4. Follow the template if present and the requested workflow's title and body
   rules. Explain the problem, result, risks, compatibility and operator steps.
   Separate local checks from hosted runs and state what remains unverified.
   Keep secrets, raw logs and internal iteration history out of the PR.

## Select labels

The entire pack ships together. Never infer labels from package directories.
Topic PRs have no automatic labels. Release PRs receive only `release` automatically.
Preserve manual labels and honor explicit additions. Never add `do-not-review`
to avoid reviews, or remove a label without authorization.

Set `repo` to the verified base repository. List all labels with
`gh api --method GET --paginate "repos/$repo/labels?per_page=100"`.
Only for an approved release plan and a missing `release` label, run
`gh label create release --repo "$repo" --color 0e8a16`.

Read back the label, including after ambiguous failures or concurrent creation.
Report permission failures and color differences. Preserve existing definitions.
Recheck the PR labels and their effect on review eligibility after each push.

## Create, update and read back

Set `base` to the target branch and
`branch` to the bare source branch. For creation `head` is that branch or
the owner-qualified branch for a supported fork. Set `title` and `body_file` from
reviewed content. Write literal Markdown with real newlines to a private disposable
file per session rules. Keep user and bot content out of shell interpolation.

Read the list first and use the verified PR number as `number`. Initialize
`label_args=()` in Bash and append `label_args+=(--label "$label")` for each
selected label on creation. Choose create **or** edit and then read back.

```bash
gh pr list --repo "$repo" --base "$base" --head "$branch" --state open \
  --json number,url,headRepository,headRepositoryOwner,headRefName,headRefOid,baseRefName
# Create only when no match exists.
gh pr create --repo "$repo" --base "$base" --head "$head" --title "$title" \
  --body-file "$body_file" "${label_args[@]}"
# For an existing PR with a stale body, edit instead.
gh pr edit "$number" --repo "$repo" --body-file "$body_file"
# Read back the verified PR.
gh pr view "$number" --repo "$repo" \
  --json url,state,isDraft,title,body,labels,baseRefName,baseRefOid,headRepository,headRepositoryOwner,headRefName,headRefOid
```

Recheck for a match immediately before creation and after any ambiguous result.
Set draft only when requested. Re-read the PR before editing. Update only stale
authored fields, using `--title "$title"` for title changes and `--add-label "$label"`
for missing selections. Omit `--body-file` if the body is unchanged. Preserve manual
text, checklists, bot sections, labels and draft state. Reconcile concurrent edits.
Skip unchanged writes.

Verify the returned URL, open state, repository pair, branches, SHAs, authored fields
and labels. Report discrepancies separately from code publication. Remove the
disposable file after use when practical.
