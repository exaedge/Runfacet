#!/usr/bin/env sh
# Regenerate browser assets and report every independent generated-artifact check.
set -u

repository_root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
cd "$repository_root"

overall_status=0

printf '[RUN] frontend build\n'
if RUNFACET_REUSE_WEB_BUILD=1 pnpm build; then
  build_status=0
  printf '[PASS] frontend build\n'
else
  build_status=$?
  overall_status=1
  printf '[FAIL] frontend build (exit %s)\n' "$build_status"
fi

printf '[RUN] SBOM check\n'
if python3 scripts/generate-sbom.py --check; then
  sbom_status=0
  printf '[PASS] SBOM check\n'
else
  sbom_status=$?
  overall_status=1
  printf '[FAIL] SBOM check (exit %s)\n' "$sbom_status"
fi

if [ "$sbom_status" -eq 0 ]; then
  printf '[RUN] dependency license review check\n'
  if python3 scripts/generate-dependency-license-review.py --check; then
    printf '[PASS] dependency license review check\n'
  else
    license_status=$?
    overall_status=1
    if [ "$license_status" -eq 2 ]; then
      printf '[UNVERIFIED] dependency license review check (exit %s)\n' "$license_status"
    else
      printf '[FAIL] dependency license review check (exit %s)\n' "$license_status"
    fi
  fi
else
  overall_status=1
  printf '[UNVERIFIED] dependency license review check skipped (SBOM check failed)\n'
fi

printf '[RUN] generated artifact diff\n'
if git diff --exit-code --quiet -- THIRD_PARTY_NOTICES.md src/agent_usage_insights/static; then
  diff_status=0
else
  diff_status=$?
  overall_status=1
  git diff --stat -- THIRD_PARTY_NOTICES.md src/agent_usage_insights/static
fi
if [ "$diff_status" -ne 0 ]; then
  printf '[FAIL] generated artifact diff (git diff exit %s; see summary above)\n' "$diff_status"
elif [ "$build_status" -ne 0 ]; then
  overall_status=1
  printf '[UNVERIFIED] generated artifact diff (build failed; diff command exited 0)\n'
else
  printf '[PASS] generated artifact diff\n'
fi

if [ "$overall_status" -eq 0 ]; then
  printf 'VERIFY RESULT: PASS\n'
else
  printf 'VERIFY RESULT: FAIL (one or more checks failed or remain unverified)\n'
fi
exit "$overall_status"
