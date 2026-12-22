#!/bin/sh
# Run `src2spec new -y` (including mock builds) on real upstream projects.
# Must run where mock is available.
#
# usage: tests/integration/run-projects.sh OUTROOT URL...
set -u
root=$1; shift
here=$(cd "$(dirname "$0")/../.." && pwd)
py="$here/.venv/bin/python"
[ -x "$py" ] || py=python3
mkdir -p "$root"
for url in "$@"; do
  n=$(basename "$url" .git)
  rm -rf "${root:?}/$n"
  (cd "$here" && "$py" -m src2spec.cli new "$url" -o "$root/$n" -y) > "$root/$n.log" 2>&1
  echo "$url exit=$?"
done
echo BATCH-DONE
