#!/usr/bin/env bash
set -euo pipefail

root_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$root_dir"

project_name="${DODAT_COMPOSE_PROJECT:-dodat}"
compose_files=(-f docker-compose.dev.yml)
env_files=(--env-file .env)

usage() {
  cat <<'EOF'
Usage: scripts/dev-compose.sh [options] <docker compose command> [arguments...]

Options:
  --extension-compose FILE  Add an extension overlay. Repeat for more modules.
  --env-file FILE           Add an extension environment file. Repeat as needed.
  -h, --help                Show this help.

The core development stack and .env are always included. Paths are relative to
the DoDAT repository root. Additional environment files override earlier values.
Set DODAT_COMPOSE_PROJECT to use a different Compose project name.
EOF
}

while (($#)); do
  case "$1" in
    --extension-compose)
      if (($# < 2)) || [[ "$2" == -* ]]; then
        printf 'Missing file after --extension-compose\n' >&2
        exit 2
      fi
      if [[ ! -f "$2" ]]; then
        printf 'Extension Compose file not found: %s\n' "$2" >&2
        exit 2
      fi
      compose_files+=(-f "$2")
      shift 2
      ;;
    --env-file)
      if (($# < 2)) || [[ "$2" == -* ]]; then
        printf 'Missing file after --env-file\n' >&2
        exit 2
      fi
      if [[ ! -f "$2" ]]; then
        printf 'Environment file not found: %s\n' "$2" >&2
        exit 2
      fi
      env_files+=(--env-file "$2")
      shift 2
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      break
      ;;
  esac
done

if (($# == 0)); then
  usage >&2
  exit 2
fi

exec docker compose --project-name "$project_name" "${env_files[@]}" "${compose_files[@]}" "$@"
