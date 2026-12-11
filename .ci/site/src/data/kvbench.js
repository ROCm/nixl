// SPDX-FileCopyrightText: Copyright (c) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

// data/kvbench/index.json, which amd_results_site.py writes from the summary
// of each "AMD KVBench" run: the runs newest first, each with its cases.

import { number, seconds } from './format';

export const KVBENCH_RUNS = 30;

// A case that is not required can fail without failing its run.
export function caseStatus(entry) {
  if (!entry) return 'none';
  if (entry.status === 'pass' || entry.status === 'skip') return entry.status;
  if (entry.status === 'fail') return entry.required === false ? 'allowed' : 'fail';
  return 'none';
}

// The last "limit" runs, oldest first, as the nights are held.
export function kvbenchRuns(index, limit = KVBENCH_RUNS) {
  const runs = index && Array.isArray(index.runs) ? index.runs : [];
  return runs
    .filter((run) => run && typeof run.stamp === 'string')
    .slice(0, limit)
    .map((run) => ({
      stamp: run.stamp,
      runId: run.run_id || null,
      sourceRunId: run.source_run_id || null,
      branch: run.branch || '',
      sha: run.sha || '',
      version: run.version || '',
      rocm: run.rocm || '',
      passed: run.passed === true,
      cases: (Array.isArray(run.cases) ? run.cases : []).filter((entry) => entry && typeof entry.name === 'string'),
    }))
    .reverse();
}

// What the overview says about the newest run.
export function latestKvbench(runs) {
  const latest = runs[runs.length - 1];
  if (!latest) return null;
  const required = latest.cases.filter((entry) => entry.required !== false);
  const named = (status) => latest.cases.filter((entry) => caseStatus(entry) === status).map((entry) => entry.name);
  return {
    ...latest,
    required: required.length,
    passing: required.filter((entry) => entry.status === 'pass').length,
    failing: required.filter((entry) => entry.status !== 'pass').map((entry) => entry.name),
    allowed: named('allowed'),
    skipped: named('skip'),
  };
}

// Rows for the status grid: the run, then each case. The cases are in the
// order of the newest run that has them, so a retired case sinks to the end.
export function kvbenchRows(runs) {
  const names = [];
  [...runs].reverse().forEach((run) => {
    run.cases.forEach((entry) => {
      if (!names.includes(entry.name)) names.push(entry.name);
    });
  });
  const about = (run) => [run.branch, run.version].filter(Boolean).join(' · ');
  return [
    {
      kind: 'branch',
      label: 'Run',
      cells: runs.map((run) => ({ stamp: run.stamp, status: run.passed ? 'pass' : 'fail', detail: about(run) })),
    },
    ...names.map((name) => ({
      kind: 'check',
      label: name,
      cells: runs.map((run) => {
        const entry = run.cases.find((item) => item.name === name);
        const took = entry && number(entry.seconds) !== null ? seconds(entry.seconds) : '';
        return { stamp: run.stamp, status: caseStatus(entry), detail: took };
      }),
    })),
  ];
}
