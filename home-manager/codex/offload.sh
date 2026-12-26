# offload: hand one self-contained job to Codex and print its answer. See usage below.
usage() {
  cat >&2 <<'USAGE'
usage: offload [-w] [-C DIR] [-m MODEL] "TASK"     (TASK of - reads it from stdin)

Runs the task with Codex in DIR (default: here), with no prompts. The answer goes to stdout,
progress to stderr.
  -w   let it edit files in DIR. Without this it can only read. Either way its commands
       can't use the network, and it can't commit: review the diff yourself.
  -m   the Codex model to use. Without this, Codex's default. A lighter one stretches the plan's
       limits on routine jobs.
USAGE
  exit 2
}

mode=read-only dir=. model=
while getopts wC:m: opt; do
  case "$opt" in
    w) mode=workspace-write ;;
    C) dir="$OPTARG" ;;
    m) model="$OPTARG" ;;
    *) usage ;;
  esac
done
shift $((OPTIND - 1))
if [ $# -ne 1 ] || [ -z "$1" ]; then usage; fi

# Codex reads the same AGENTS.md, so keep it from offloading to itself.
if [ -n "${OFFLOAD_ACTIVE:-}" ]; then echo "offload: already inside an offloaded job" >&2; exit 1; fi
export OFFLOAD_ACTIVE=1

# Only ever use the ChatGPT sign-in, never a pay-per-use API key.
unset OPENAI_API_KEY CODEX_API_KEY
if ! codex login status >/dev/null 2>&1; then
  echo "offload: Codex isn't signed in. Run: codex login --device-auth" >&2; exit 1
fi

# Sessions are kept in ~/.codex, which is how the dashboard counts Codex usage.
args=(exec --sandbox "$mode" --cd "$dir")
if [ -n "$model" ]; then args+=(--model "$model"); fi
if [ "$1" = - ]; then exec codex "${args[@]}" -; fi
exec codex "${args[@]}" -- "$1" </dev/null
