#!/usr/bin/env bash
set -euo pipefail

if [[ ${GITHUB_ACTIONS:-} != true || ! ${GITHUB_REF_NAME:-} =~ ^(teste|main)$ ]]; then
  echo 'Este script só guarda revisões no GitHub Actions, em teste ou main.' >&2
  exit 1
fi
: "${FOCUS_DAY:?}" "${RUNNER_TEMP:?}"
git config user.name 'github-actions[bot]'
git config user.email 'github-actions[bot]@users.noreply.github.com'
for path in pending_posts.json imgbb_uploads.json editorial_runs/provider_budget.json editorial_runs/approval_activation.json \
            site/images/approved site/images/backgrounds; do
  if [[ -e "$path" ]]; then git add -A -- "$path"; fi
done
for path in images/review images/backgrounds; do
  if [[ -d "$path" ]]; then git add -f -A -- "$path"; fi
done
if [[ -n ${GITHUB_OUTPUT:-} ]]; then
  if git diff --cached --quiet -- site/images/approved site/images/backgrounds; then
    echo 'site_images_changed=false' >> "$GITHUB_OUTPUT"
  else
    echo 'site_images_changed=true' >> "$GITHUB_OUTPUT"
  fi
fi
if git diff --cached --quiet; then exit 0; fi
# Only the explicitly staged editorial files belong in this runner's commit.
git restore --worktree -- .
git commit -m 'chore: complete editorial review cycle [skip ci]'
git show HEAD^:pending_posts.json > "$RUNNER_TEMP/cycle-base.json"
git show HEAD:pending_posts.json > "$RUNNER_TEMP/cycle-generated.json"
git show HEAD^:imgbb_uploads.json > "$RUNNER_TEMP/cycle-images-base.json"
git show HEAD:imgbb_uploads.json > "$RUNNER_TEMP/cycle-images-generated.json"
git format-patch -1 --binary --stdout > "$RUNNER_TEMP/editorial-review.patch"

for attempt in 1 2 3; do
  git fetch origin "$GITHUB_REF_NAME"
  if ! git rebase "origin/$GITHUB_REF_NAME"; then
    resolved=true
    while IFS= read -r conflict; do
      case "$conflict" in
        pending_posts.json) kind=queue ;;
        imgbb_uploads.json) kind=registry ;;
        editorial_runs/provider_budget.json) kind=budget ;;
        review_pt.html|editorial_runs/approval_activation.json)
          # Keep the newer remote certificate. The review page is rebuilt below.
          git show ":2:$conflict" > "$conflict" || { resolved=false; break; }
          git add -- "$conflict"
          continue ;;
        *) resolved=false; break ;;
      esac
      git show ":1:$conflict" > "$RUNNER_TEMP/cycle-merge-base.json" 2>/dev/null || printf '{}' > "$RUNNER_TEMP/cycle-merge-base.json"
      git show ":2:$conflict" > "$RUNNER_TEMP/cycle-merge-current.json"
      git show ":3:$conflict" > "$RUNNER_TEMP/cycle-merge-generated.json"
      if [[ $kind == queue ]]; then
        python scripts/merge_pending_posts.py --base "$RUNNER_TEMP/cycle-merge-base.json" \
          --current "$RUNNER_TEMP/cycle-merge-current.json" --generated "$RUNNER_TEMP/cycle-merge-generated.json" --output "$conflict"
      elif [[ $kind == registry ]]; then
        python scripts/merge_imgbb_registry.py --base "$RUNNER_TEMP/cycle-images-base.json" \
          --current "$RUNNER_TEMP/cycle-merge-current.json" \
          --generated "$RUNNER_TEMP/cycle-merge-generated.json" --output "$conflict"
      else
        python scripts/merge_editorial_state.py --kind budget --base "$RUNNER_TEMP/cycle-merge-base.json" \
          --current "$RUNNER_TEMP/cycle-merge-current.json" --generated "$RUNNER_TEMP/cycle-merge-generated.json" --output "$conflict"
      fi
      git add -- "$conflict"
    done < <(git diff --name-only --diff-filter=U)
    if [[ $resolved != true ]] || ! GIT_EDITOR=true git rebase --continue; then
      git rebase --abort || true
      sleep 3
      continue
    fi
  fi
  git show "origin/$GITHUB_REF_NAME:pending_posts.json" > "$RUNNER_TEMP/cycle-current.json"
  python scripts/merge_pending_posts.py --base "$RUNNER_TEMP/cycle-base.json" \
    --current "$RUNNER_TEMP/cycle-current.json" --generated "$RUNNER_TEMP/cycle-generated.json" --output pending_posts.json
  git add -- pending_posts.json
  git show "origin/$GITHUB_REF_NAME:imgbb_uploads.json" > "$RUNNER_TEMP/cycle-images-current.json"
  python scripts/merge_imgbb_registry.py --base "$RUNNER_TEMP/cycle-images-base.json" \
    --current "$RUNNER_TEMP/cycle-images-current.json" \
    --generated "$RUNNER_TEMP/cycle-images-generated.json" --output imgbb_uploads.json
  git add -- imgbb_uploads.json
  python scripts/rebuild_review.py --focus-month "$FOCUS_DAY"
  git add -- review_pt.html
  if ! git diff --cached --quiet; then
    if [[ $(git rev-parse HEAD) == $(git rev-parse "origin/$GITHUB_REF_NAME") ]]; then
      git commit -m 'chore: rebuild editorial review [skip ci]'
    else
      git commit --amend --no-edit
    fi
  fi
  if git push origin "HEAD:refs/heads/$GITHUB_REF_NAME"; then exit 0; fi
  sleep 3
done
echo 'Não foi possível guardar a revisão após três tentativas.' >&2
exit 1
