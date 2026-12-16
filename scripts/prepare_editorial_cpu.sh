#!/usr/bin/env bash
# Fetch immutable, verified public assets into the ephemeral runner directory.
set -euo pipefail
dir="${EDITORIAL_CPU_DIR:-${RUNNER_TEMP:?RUNNER_TEMP is required}/editorial-cpu}"
mkdir -p "$dir/runtime"
download() {
  local url="$1" path="$2" hash="$3"
  if [[ ! -f "$path" ]]; then
    curl --fail --silent --show-error --location --retry 4 --connect-timeout 20 --max-time 1200 \
      "$url" -o "$path.part"
    echo "$hash  $path.part" | sha256sum --check --status
    mv "$path.part" "$path"
  else
    echo "$hash  $path" | sha256sum --check --status
  fi
}
download 'https://github.com/ggml-org/llama.cpp/releases/download/b13373/llama-b13373-bin-ubuntu-x64.tar.gz' \
  "$dir/runtime.tar.gz" '768a44402d4e9703e71533fd314de9a211e343cfe1663751ec8cc1f40c38636c'
if [[ ! -f "$dir/runtime/.extracted" ]]; then
  tar -xzf "$dir/runtime.tar.gz" -C "$dir/runtime"
  touch "$dir/runtime/.extracted"
fi
download 'https://huggingface.co/ggml-org/Qwen3.5-4B-GGUF/resolve/8d43d974efc48399cb58957ad49c8b26bf5a109c/Qwen3.5-4B-Q4_K_M.gguf?download=true' \
  "$dir/model.gguf" '217002fa8008ef4fc6d548353a3aebef055a96e6ff8e0e2c0953ef8254a89c14'
server=$(find "$dir/runtime" -type f -name llama-server -print -quit)
test -n "$server"
printf '%s\n' "$server"
