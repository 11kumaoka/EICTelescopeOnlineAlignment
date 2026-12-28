#!/usr/bin/env bash
# Usage: bash validation/sync_mosaix_worktrees.sh <verified-40-digit-GitHub-SHA> [parent-directory]
# The parent defaults to ~/eic. Both origin branches must already point to the same SHA.
# Retains known replay edits in git stash. Do not pop them over the integrated files.
set -euo pipefail
fail() { printf 'Stopped: %s\n' "$*" >&2; exit 1; }
[[ $# -ge 1 && $# -le 2 && $1 =~ ^[0-9a-fA-F]{40}$ ]] ||
    fail "Usage: bash $0 <verified-40-digit-GitHub-SHA> [parent-directory]"
target=$(printf '%s' "$1" | tr A-F a-f)
parent=${2:-"$HOME/eic"}
dirs=("$parent/EICTelescopeOnlineAlignment-beamtest" "$parent/EICTelescopeOnlineAlignment-DecKekBT")
branches=(feature/mosaix-beamtest feature/mosaix-time-clustering)
old=(73ec68f583da51801aab835148daaff14df65a94 0132b61c48b9914380b97065a0dd0c0ddff0a4a0)
files=(mosaixReplayer/docs/direct-mxcr-tf.md mosaixReplayer/mxcr_filesink.py
       mosaixReplayer/tests/test_trigger_synchronized_replay.py)
# Exact pre-integration replay contents from fd2668d, before later documentation edits.
blobs=(5201f0693c7bc14a7ad383a1059631f2ac6032b1 5525807e2b31c9d9184299fb7462fd28747ba986
       a5285ef5f49e1fb8cabfc8b67c11da8d19256276)
printf -v known ' M %s\n M %s\n?? %s' "${files[@]}"
unset GIT_DIR GIT_WORK_TREE GIT_COMMON_DIR GIT_INDEX_FILE

preflight() {
    local i=$1 gitdir marker head j path
    [[ $(git rev-parse --show-toplevel) == "$(pwd -P)" ]] || fail "Not a worktree root: $PWD"
    [[ $(git symbolic-ref -q HEAD) == "refs/heads/${branches[i]}" ]] || fail "Unexpected branch in $PWD"
    head=$(git rev-parse --verify HEAD)
    [[ $head == "${old[i]}" || $head == "$target" ]] || fail "Unexpected HEAD $head in $PWD"
    gitdir=$(git rev-parse --absolute-git-dir)
    for marker in MERGE_HEAD REVERT_HEAD CHERRY_PICK_HEAD REBASE_HEAD BISECT_START \
                  rebase-apply rebase-merge sequencer index.lock HEAD.lock; do
        [[ ! -e $gitdir/$marker ]] || fail "Git operation in progress ($marker) in $PWD"
    done
    git diff --cached --quiet -- || fail "Staged changes in $PWD"
    [[ -z $(git ls-files -v | sed -n '/^[a-zS] /p') ]] || fail "Hidden index changes possible in $PWD"
    status=$(git status --porcelain=v1 --untracked-files=all --ignore-submodules=none)
    [[ -n $status ]] || return 0
    [[ $head != "$target" && $status == "$known" ]] || fail "Unexpected changes in $PWD"
    for j in 0 1 2; do
        path=${files[j]}
        [[ -f $path && ! -L $path && ! -x $path &&
           $(git hash-object --no-filters -- "$path") == "${blobs[j]}" ]] || fail "Unexpected file: $PWD/$path"
    done
}

# Check both worktrees before fetching, and both remote tips before stashing.
for i in 0 1; do (cd "${dirs[i]}"; preflight "$i"); done
for i in 0 1; do (
    cd "${dirs[i]}"
    ref=refs/remotes/origin/${branches[i]}
    git fetch --no-tags --no-prune --no-recurse-submodules origin "refs/heads/${branches[i]}:$ref"
    [[ $(git rev-parse --verify "$ref") == "$target" ]] || fail "Unexpected tip of $ref"
    git merge-base --is-ancestor "${old[i]}" "$target" || fail "Not a fast-forward in $PWD"
    for path in "${files[@]}"; do
        [[ $(git cat-file -t "$target:$path") == blob ]] || fail "Missing replay file: $path"
    done
); done

for i in 0 1; do (
    cd "${dirs[i]}"
    preflight "$i"
    if [[ -n $status ]]; then
        git stash push --include-untracked -m "MOSAIX ${branches[i]} before $target" -- "${files[@]}"
        stash=$(git rev-parse --verify refs/stash)
        printf 'Retained stash for %s: %s\n' "${branches[i]}" "$stash"
        for j in 0 1 2; do
            tree=$stash
            if [[ $j == 2 ]]; then tree=$stash^3; fi
            [[ $(git rev-parse --verify "$tree:${files[j]}") == "${blobs[j]}" ]] ||
                fail "Check saved replay edits in $stash"
        done
    fi
); done
for i in 0 1; do (
    cd "${dirs[i]}"
    preflight "$i"
    [[ -z $status ]] || fail "Worktree not clean: $PWD"
    git merge --ff-only --no-autostash --no-overwrite-ignore "$target"
    preflight "$i"
    [[ -z $status && $(git rev-parse HEAD) == "$target" ]] || fail "Verify $PWD"
    printf 'Verified %s at %s\n' "${branches[i]}" "$target"
); done
