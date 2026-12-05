#!/usr/bin/env bash
set -euo pipefail

fail() {
  printf 'harness-conformance.sh: %s\n' "$*" >&2
  exit 1
}

if [[ $# -ne 2 ]]; then
  fail 'usage: harness-conformance.sh <molt-bin> <project-config>'
fi
command -v jq >/dev/null 2>&1 || fail 'jq is required'

molt_bin=$1
config=$2
config_dir=$(cd "$(dirname "$config")" && pwd)
workspace_value=$(jq -er '.workspace | strings' "$config") || fail 'project config must contain a workspace string'
if [[ "$workspace_value" = /* ]]; then
  workspace=$workspace_value
else
  workspace="$config_dir/$workspace_value"
fi

molt_version=$("$molt_bin" --version)
begin=$("$molt_bin" project --config "$config" begin)
edit_dir=$(jq -er '.edit | strings' <<<"$begin") || fail 'begin did not return edit'
printf 'synthetic harness state\n' >"$edit_dir/harness-state.json"

commit=$("$molt_bin" project --config "$config" save --reason 'synthetic harness state' --reason-source 'harness-conformance')
commit_snapshot=$(jq -er '.snapshot | strings' <<<"$commit") || fail 'save did not return snapshot'
commit_event=$(jq -er '.event | strings' <<<"$commit") || fail 'save did not return event'
commit_generation=$(jq -er '.current.generation' <<<"$commit") || fail 'save did not return current generation'

read_result=$("$molt_bin" project --config "$config" read-tree)
contract=$(jq -er '.contract | strings' <<<"$read_result") || fail 'read-tree did not return contract'
read_snapshot=$(jq -er '.snapshot | strings' <<<"$read_result") || fail 'read-tree did not return snapshot'
tree=$(jq -er '.tree | strings' <<<"$read_result") || fail 'read-tree did not return tree'
read_content=$(cat "$tree/harness-state.json"; printf 'x')
read_content=${read_content%x}
[[ "$read_content" == $'synthetic harness state\n' ]] || fail 'read-tree content did not match the synthetic state'

fresh=$("$molt_bin" project --config "$config" begin)
generation=$(jq -er '.generation' <<<"$fresh") || fail 'begin did not return generation'
head=$(jq -er '.head | strings' <<<"$fresh") || fail 'begin did not return head'
edit_dir=$(jq -er '.edit | strings' <<<"$fresh") || fail 'begin did not return edit'
unsaved=$'unsaved harness state\n'
printf '%s' "$unsaved" >"$edit_dir/harness-state.json"
"$molt_bin" version --workspace "$workspace" branch harness-stale "$head" --expect-generation "$generation" >/dev/null

set +e
stale_diagnostic=$("$molt_bin" project --config "$config" save --reason 'synthetic harness state' --reason-source 'harness-conformance' 2>&1 >/dev/null)
stale_exit=$?
set -e
[[ "$stale_exit" -eq 3 ]] || fail "stale save exited $stale_exit instead of 3"
[[ "$stale_diagnostic" == *'stale generation'* ]] || fail 'stale save diagnostic did not contain stale generation'
stale_edit_content=$(cat "$edit_dir/harness-state.json"; printf 'x')
stale_edit_content=${stale_edit_content%x}
[[ "$stale_edit_content" == "$unsaved" ]] || fail 'stale save did not preserve the later unsaved bytes'

recovered=$("$molt_bin" project --config "$config" recover)
recover_generation=$(jq -er '.current.generation' <<<"$recovered") || fail 'recover did not return current generation'
recover_edit_content=$(cat "$edit_dir/harness-state.json"; printf 'x')
recover_edit_content=${recover_edit_content%x}
[[ "$recover_edit_content" == "$unsaved" ]] || fail 'recover did not preserve the later unsaved bytes'

jq -cn \
  --arg harness 'bash' \
  --arg molt_version "$molt_version" \
  --arg contract "$contract" \
  --arg read_snapshot "$read_snapshot" \
  --arg read_content "$read_content" \
  --arg commit_snapshot "$commit_snapshot" \
  --arg commit_event "$commit_event" \
  --arg stale_diagnostic "$(head -n 1 <<<"$stale_diagnostic")" \
  --arg stale_edit_content "$stale_edit_content" \
  --arg recover_edit_content "$recover_edit_content" \
  --argjson commit_generation "$commit_generation" \
  --argjson stale_exit "$stale_exit" \
  --argjson recover_generation "$recover_generation" \
  '{harness:$harness,molt_version:$molt_version,contract:$contract,read_snapshot:$read_snapshot,read_content:$read_content,commit_snapshot:$commit_snapshot,commit_generation:$commit_generation,commit_event:$commit_event,stale_exit:$stale_exit,stale_diagnostic:$stale_diagnostic,stale_edit_content:$stale_edit_content,recover_edit_content:$recover_edit_content,recover_generation:$recover_generation}'
