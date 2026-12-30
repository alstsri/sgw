#!/usr/bin/env bash
# Automated daily ShopGoodwill sweep for Adam: run -> sanity-check -> commit -> push.
# Installed as a cron job (10am Pacific). Summary goes to cron.log; the verbose
# per-query sweep output goes to cron_detail.log.
#
# Manual run:  /Users/als/sgw_claude/daily_sweep.sh
set -uo pipefail
export PATH="/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"

ROOT="/Users/als/sgw_claude"
PY="$ROOT/.venv/bin/python"
cd "$ROOT" || { echo "cannot cd to $ROOT"; exit 1; }

echo "===== $(date '+%Y-%m-%d %H:%M:%S %Z') daily sweep start ====="

# Stay current with the remote in case of manual pushes between runs.
git pull --rebase --autostash origin main >/dev/null 2>&1 || echo "warn: git pull failed (continuing)"

# Coffee Review 95+ check and roaster drops: independent of the SGW sweep, committed and pushed
# on its own so an SGW outage doesn't hold it back.
"$PY" "$ROOT/coffee_review.py" 2>&1 | tail -1
"$PY" "$ROOT/roaster_drops.py" 2>&1 | tail -1
COFFEE_FILES="docs/data/coffee.json docs/data/drops.json"
if ! git diff --quiet -- $COFFEE_FILES 2>/dev/null \
   || [ -n "$(git ls-files --others --exclude-standard $COFFEE_FILES)" ]; then
  git add $COFFEE_FILES
  git commit -q -m "Coffee Review + roaster drops check [automated]" && \
    { git push origin main >/dev/null 2>&1 && echo "coffee: pushed" || echo "coffee: push FAILED (commit is local)"; }
fi

# Run the sweep; verbose output to the detail log. An SGW block/outage makes
# every search fail and the export comes out (nearly) empty: never publish that.
# Restore the published files (so tomorrow's "new" stars stay right) and try
# again later in the morning, up to SWEEP_TRIES times.
SWEEP_TRIES=3
RETRY_WAIT=2700   # 45 min
ADAM_FILES="docs/data/adam.json docs/data/adam_finds.json"
for try in $(seq 1 $SWEEP_TRIES); do
  "$ROOT/run_sweep.sh" adam >> "$ROOT/cron_detail.log" 2>&1
  COUNT=$("$PY" -c "import json;print(json.load(open('docs/data/adam.json'))['count'])" 2>/dev/null)
  if [ -n "${COUNT:-}" ] && [ "$COUNT" -ge 20 ]; then
    break
  fi
  git checkout -- $ADAM_FILES 2>/dev/null
  echo "try $try: adam.json had only '${COUNT:-?}' items — looks broken (403/outage?). Restored published data."
  if [ "$try" -eq "$SWEEP_TRIES" ]; then
    echo "giving up for today. NOT pushing."
    exit 1
  fi
  sleep $RETRY_WAIT
done
NEW=$("$PY" -c "import json;d=json.load(open('docs/data/adam.json'));print(sum(1 for i in d['items'] if i.get('new')))" 2>/dev/null)

# Only commit/push if the data actually changed.
if git diff --quiet docs/data/adam.json docs/data/adam_finds.json; then
  echo "no change in adam.json ($COUNT items); nothing to push"
  exit 0
fi

git add docs/data/adam.json docs/data/adam_finds.json
git commit -q -m "Daily sweep (Adam): $COUNT items, $NEW new [automated]

Co-Authored-By: Claude Opus 4.8 (1M context) <noreply@anthropic.com>"
if git push origin main >/dev/null 2>&1; then
  echo "pushed: $COUNT items, $NEW new"
else
  echo "git push FAILED (keychain locked / no network?) — commit is local"
  exit 1
fi
echo "===== $(date '+%H:%M:%S') done ====="
