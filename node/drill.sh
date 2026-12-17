#!/bin/bash
# Entry point of the SSM document <project>-rl-drill: one step of one drill.
#   drill.sh <drill> <step> [<before>]
#     drill   disk-full | oom-kill | bad-release | restore-db | silent-stop
#     step    prepare | inject | restore | verify | cleanup
#     before  none (default) or a UTC time yyyy-mm-ddThh:mm:ssZ; only restore-db restore
#             reads it: the newest backup that started before this time is restored
# The document allows only these values; they are checked here again. The step itself
# is drills/<drill>/<step>.sh, which prints JSON lines with its own timestamps. A drill
# has the steps it needs (prepare and restore exist for restore-db only).
# Exit codes: the step's own, 2 bad arguments, 3 step not implemented, 4 another drill
# step is running.
# shellcheck source=node/lib.sh
. "$(dirname "$(readlink -f "$0")")/lib.sh"

drill=${1:-}
step=${2:-}
before=${3:-none}
case "$drill" in disk-full | oom-kill | bad-release | restore-db | silent-stop) ;; *)
  emit error reason "unknown drill" drill "$drill"
  exit 2
  ;;
esac
case "$step" in prepare | inject | restore | verify | cleanup) ;; *)
  emit error reason "unknown step" step "$step"
  exit 2
  ;;
esac
# The document's allowedPattern, again: nothing but "none" or one UTC time reaches a step.
if [[ ! "$before" =~ ^(none|[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z)$ ]]; then
  emit error reason "before must be none or yyyy-mm-ddThh:mm:ssZ"
  exit 2
fi
export RL_BEFORE="$before"

script="$RL_DRILLS/$drill/$step.sh"
if [[ ! -f "$script" ]]; then
  emit error reason "step not implemented" drill "$drill" step "$step"
  exit 3
fi

# One drill step at a time on the node.
lock=/run/rl-drill.lock
[[ -w /run ]] || lock="${TMPDIR:-/tmp}/rl-drill.lock"
exec 9>"$lock"
if ! flock -n 9; then
  emit error reason "another drill step is running" drill "$drill" step "$step"
  exit 4
fi

emit start drill "$drill" step "$step"
rc=0
# The step does not inherit the lock: a process it leaves running (the disk-full
# holder) must not block the next step, cleanup included.
bash "$script" 9>&- || rc=$?
emit end drill "$drill" step "$step" rc "$rc"
exit "$rc"
