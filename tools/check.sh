#!/bin/sh
# Offline checks for the whole catalog: leak scan, settings declared + docs current
# (tools/settings.py), every Python file compiles, the SDK tests (sdk/tests), and
# every app's headless selftest (`<app>/cli.py selftest`, FAKE hardware).
# Usage: tools/check.sh [app ...]     SKIP="a b" to leave apps out.  PY=python3
cd "$(dirname "$0")/.." || exit 2
PY=${PY:-python3}
export PYTHONPATH="$PWD/sdk/python${PYTHONPATH:+:$PYTHONPATH}" CP0_HEADLESS=1 CP0_NO_NET=1
fail=0
tools/oss-scan.sh >/dev/null || { tools/oss-scan.sh; fail=1; }
out=$($PY tools/settings.py check) || fail=1
printf '%s\n' "$out" | grep -v "^settings: note"
git ls-files -z '*.py' ':!:*/third_party/*' | xargs -0 $PY -m py_compile || fail=1
for t in sdk/tests/test_*.py; do
  [ -f "$t" ] || continue
  out=$(timeout 120 $PY "$t" 2>&1) || { fail=1; printf '\n--- %s\n%s\n' "$t" "$(printf '%s\n' "$out" | tail -5)"; }
done
apps=${*:-$(for d in */; do [ -f "$d/cp0app" ] && echo "${d%/}"; done)}
pass=0; bad=""
for a in $apps; do
  case " $SKIP " in *" $a "*) continue;; esac
  [ -f "$a/cli.py" ] && grep -q selftest "$a/cli.py" || continue
  if out=$(cd "$a" && timeout 120 $PY cli.py selftest 2>&1); then pass=$((pass+1))
  else bad="$bad $a"; printf '\n--- %s\n%s\n' "$a" "$(printf '%s\n' "$out" | tail -5)"; fi
done
echo "selftests: $pass passed${bad:+, failed:$bad}"
[ -z "$bad" ] && [ $fail = 0 ]
