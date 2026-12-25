#!/usr/bin/env bash
# Executed from the fork revision, never from the incoming release. Both runners
# independently construct the same commit; publishing requires an exact SHA match.
set -euo pipefail
tag=$1
stamp=$2
[[ $tag =~ ^v[0-9]+\.[0-9]+\.[0-9]+$ && $stamp =~ ^[0-9]+$ ]]
version=$(<FORK_VERSION)
[[ $version =~ ^[0-9]+\.[0-9]+\.[0-9]+\+queue\.[0-9]+$ ]]
base=${version%+*}
next=${tag#v}
if [[ $base == "$next" ]] || ! printf '%s\n%s\n' "$base" "$next" | sort -VC; then
    printf 'Already at or above %s\n' "$tag"
    exit 0
fi

git fetch --no-tags https://github.com/open-webui/open-webui.git "refs/tags/$tag"
release=$(git rev-parse 'FETCH_HEAD^{commit}')
git config user.name 'github-actions[bot]'
git config user.email '41898282+github-actions[bot]@users.noreply.github.com'
export GIT_AUTHOR_DATE="@$stamp +0000" GIT_COMMITTER_DATE="@$stamp +0000"
if ! git merge --no-commit --no-ff "$release"; then
    # Only conflicts inside the fork-owned CI directory may be discarded.
    git rev-parse --verify MERGE_HEAD
    [[ -n $(git ls-files -u) ]]
fi
[[ $(git rev-parse --verify MERGE_HEAD) == "$release" ]]
# Collapse modify/delete stages first: restore alone can reject unmerged deletions.
git add -A -- .github
git restore --source=HEAD --staged --worktree -- .github
if [[ -n $(git ls-files -u) ]]; then
    git diff --name-only --diff-filter=U
    printf '::error::Resolve upstream conflicts manually; no release was pushed.\n' >&2
    exit 1
fi
# Never take a change to the fork's tests or version file from upstream.
git diff --cached --exit-code --quiet HEAD -- tests/fork FORK_VERSION .github
[[ -f FORK_VERSION && ! -L FORK_VERSION && -f package.json && ! -L package.json ]]
[[ $(python3 -I -c 'import json; print(json.load(open("package.json"))["version"])') == "$next" ]]
printf '%s+queue.1\n' "$next" > FORK_VERSION
git add -- FORK_VERSION
git commit -m "Merge Open WebUI $tag into the unmaintained fork"
