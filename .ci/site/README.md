# Results site

The root page of the results site: a React app that reads the JSON the
nightly, KVBench and bench publishers put on `gh-pages` and shows it as a summary with
selectable detail. What the site is and how it is published is in
[amd-ci.md](../docs/amd-ci.md#reading-the-site).

The stack follows the rocjitsu dashboard of
[ROCm/rocm-systems](https://github.com/ROCm/rocm-systems/tree/develop/emulation/rocjitsu/website/dashboard):
Vite, React, MUI and ECharts, with relative URLs so the site works from any
sub-path.

## Views

| View | Shows | Chosen by |
| --- | --- | --- |
| Overview | The latest night in numbers, how to install the published wheels, every branch that night, each branch night by night, and each KVBench case run by run. | |
| Nightly runs | The jobs, tests and checks of one night, or the grid of every check by night. | Branch, night, failures only |
| Trends | Job and test durations, wheel sizes, transfer rates. | Metric, branch, up to eight series |
| Benchmarks | The headline nixlbench run: lanes, cases needing attention, declared ratios. | Branch, lane, status, kind |
| Wheels | The wheels a night built and the pip command for a published branch. | Branch, night |

A choice is kept in the address (`#/nightly?branch=...&run=...`).

## Layout

```text
src/data/      what the JSON means: nightly.js, bench.js, kvbench.js, wheels.js, format.js (unit tested), load.js
src/state.js   the address fragment and the colour slots of chosen series
src/views/     one file per view
src/components shared pieces, the status grid, the chart
```

`src/data/nightly.js` follows the rules of
[`amd_results_site.py`](../scripts/amd_results_site.py), which renders the same
summaries as `classic.html`; a change to what a summary means belongs in both.

The install command on the overview names the branch that
[`amd_wheel_index.py`](../scripts/amd_wheel_index.py) marks current in
`wheels/index.json`. On a site from before that file the app takes the last
night a branch passed with wheels, which is when the wheels are published.

## Working on it

Node 22 or later.

```bash
cd .ci/site
npm ci
npm run lint && npm test
npm run build
```

The app has no data of its own. To see it with the published data, point the
dev or preview server at a checkout of `gh-pages`:

```bash
git worktree add /tmp/nixl-pages gh-pages
SITE_DATA_DIR=/tmp/nixl-pages npm run dev
```

## Browser tests

`e2e/` drives the built app in a browser (Playwright) against a small site
that the publishers themselves write, so the tests also hold the app to the
data: a publisher that changes the shape of `summary.json`, `latest.json` or
the KVBench `index.json` fails here, before it reaches the site.

```bash
python3 ../scripts/amd_site_fixture.py --site /tmp/nixl-fixture   # an empty directory
npx playwright install chromium
npm run build
SITE_DATA_DIR=/tmp/nixl-fixture npm run test:e2e
```

What a test expects is read from that site's JSON where it can be. The nights
of the fixture are made in
[`amd_site_fixture.py`](../scripts/amd_site_fixture.py), in the shape the
nightly's report job gives its summary, and so are its KVBench runs, from the
`cases.tsv` the guest script leaves; the bench half is published from the
bench fixture by `amd_bench_publish.py`.

## What runs on a pull request

`AMD Results Site` runs on a change to this directory or to `.ci/scripts`: an
audit of the dependencies the site ships, lint, the unit tests, the build and
the browser tests. Dependabot (`.github/dependabot.yml`) proposes updates
once a week, the shipped dependencies and the tooling apart.
