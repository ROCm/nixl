<!--
SPDX-FileCopyrightText: Copyright (c) 2026 Advanced Micro Devices, Inc. All rights reserved.
SPDX-License-Identifier: Apache-2.0
-->

# AMD CI on the ROCm fork

This is for maintainers of the AMD fork of NIXL. It covers the branches, the
`AMD Nightly` workflow ([`amd-nightly.yml`](../../.github/workflows/amd-nightly.yml)),
the repository settings the workflow needs, the results site, and
[how the results reach CoCo](#publishing-to-coco), AMD's internal dashboard.
How to install the nightly wheels is in [amd-wheels.md](amd-wheels.md); how the wheels
are built is in `contrib/README.md` on the wheels branch
([here](https://github.com/ROCm/nixl/blob/for-upstream/feat/rocm-wheels/contrib/README.md#build-rocm-wheels)).
The nixlbench programme, with the nixlbench wheel, the bench lanes and the
probe workflow, is in [amd-bench.md](amd-bench.md).

## Branches

| Branch | Holds | Changes by |
| --- | --- | --- |
| `main` | An exact copy of upstream `ai-dynamo/nixl` `main`. No AMD commits, ever. | The nightly fast-forwards it. |
| `main-amd` | Upstream `main` plus the fork's CI: the workflows, the test scripts and these documents. No change to NIXL itself. The default branch. | Pull requests only. Nothing pushes to it, neither a person nor a workflow. |
| `for-upstream/<name>` | A change to NIXL itself, based on `main`, until upstream takes it. | Whoever prepares the change for upstream. |
| `amd-sync/upstream-main` | The head of the pull request that brings new upstream commits into `main-amd`. | The nightly, and a maintainer who has a conflict to resolve. |
| `gh-pages` | The results site, the pip index of the nightly wheels, and the bench data and pages. | Four writers, one commit per run: the nightly, the wheel publisher, the bench publisher and the site publisher. |
| `gh-pages-staging` | A copy of `gh-pages` on which the bench publisher rehearses its push. Not served, and a history of its own. | `AMD Bench Publish` started by hand with `target-branch=gh-pages-staging`. A maintainer deletes it to start over. |

`main-amd` is the default branch because GitHub reads scheduled workflows,
`workflow_run` workflows and the "Run workflow" button from the default branch
only. The VM-based tests stay on this fork and are not proposed upstream.

`main-amd` has no ROCm wheel code, so its workflows never build `main-amd`
itself; they build the `for-upstream/` branches. Apart from upstream commits
it has not merged yet, `main-amd` differs from `main` only by the fork's CI.

### The wheels branch

[`.github/amd-wheels-branch.txt`](../../.github/amd-wheels-branch.txt) names
one branch, today `for-upstream/feat/rocm-wheels`. It is the branch:

- whose nightly wheels are published, when it passed;
- whose build writes the shared build cache;
- that `ROCm Wheels` builds when it is given no ref, which is what a pull
  request into `main-amd` does.

It has to be able to build ROCm wheels: a run that finds it cannot fails
instead of skipping it. It also has to be among the branches the nightly
builds, or nothing is published.

To change it, put the other branch's name in the file by pull request into
`main-amd`. The next night publishes under the new branch's own release and
index; those of the previous branch stay as they are and are no longer
updated. Once upstream can build ROCm wheels the name becomes `main`.

The new index does not exist until that first publication. To publish sooner,
start `AMD Nightly Wheels` by hand on a nightly run in which the new branch
passed:

```bash
gh workflow run amd-nightly-wheels.yml -f run-id=<id of the AMD Nightly run>
```

The documents name the branch too. The same pull request has to update the
install command, the table of slugs and the links to `contrib/README.md` in
[`.github/README.md`](../../.github/README.md), [amd-wheels.md](amd-wheels.md)
and this file.

Only one branch is published. A second `for-upstream/` branch that also
changes NIXL is built and tested by the nightly on its own, as `main` plus
that one change. Nothing merges two branches into one build, so its wheels do
not contain the wheels branch's changes and are not published. To publish two
changes together, put both on the wheels branch.

Merge every pull request into `main-amd` with a merge commit. The branch
protection must not require linear history: after a squash or a rebase of the
sync pull request `main-amd` still lacks upstream's commits, and the next
night opens the same pull request again.

### Setting the fork up

Once, in this order:

1. Create `main-amd` at the commit of upstream `main`.
2. Make `main-amd` the default branch and protect it: require a pull request,
   do not require linear history.
3. Push the ROCm wheel build support, the part meant for upstream, as
   `for-upstream/feat/rocm-wheels`, based on `main`. It is not merged into
   `main-amd`.
4. Open the CI series, which holds the wheel workflows, the VM tests and the
   nightly, as a pull request against `main-amd` and merge it.
5. Open the wheel publishing series as a pull request against `main-amd` and
   merge it last. Its workflow is started by `AMD Nightly` and uses the
   artifacts of that workflow, so it has nothing to do before step 4.
6. Set the variable and the secret from the settings below and enable the
   schedule, then start `AMD Nightly` once by hand. That run creates
   `gh-pages` and warns that Pages is not being served.
7. Switch Pages on for `gh-pages`, `/`.

Neither workflow does anything before its file is on `main-amd`.

## What the nightly does

`AMD Nightly` runs once a night and from the "Run workflow" button. Its jobs:

1. **Sync with upstream.** Fast-forwards `main` to upstream `main`. When `main`
   then has commits that `main-amd` lacks, it moves `amd-sync/upstream-main` to
   the tip of `main` and makes sure one pull request from that branch into
   `main-amd` is open. It never merges, approves or auto-merges that pull
   request, and never pushes to `main-amd`.
2. **Select the branches.** Reads
   [`.github/amd-nightly-branches.txt`](../../.github/amd-nightly-branches.txt)
   from the default branch and resolves each branch to a commit.
3. **wheels (`<branch>`).** One call of the `ROCm Wheels` workflow
   ([`rocm-wheels.yml`](../../.github/workflows/rocm-wheels.yml)) per branch:
   the wheels for ROCm 7.14, 10.1 and 10.2 and Python 3.10 to 3.14, stamped
   `<version>.dev<YYYYMMDD>` with the UTC date of the run, then the container
   test and the rocjitsu VM tests. The source is the branch's; the test
   scripts and the VM definitions are those of the commit the nightly itself
   runs at. For a branch that has the nixlbench wheel scripts the same call
   can also build the `nixlbench-rocm` wheel, in steps at the end of `build`
   and in a `nixlbench wheel` job. Neither is required, and the nightly builds
   it only once the variable `AMD_NIXLBENCH_WHEEL` is `true`; see
   [amd-bench.md](amd-bench.md#the-nixlbench-wheel).
4. **Report.** Collects one `results.json` per branch, writes
   `nightly-summary.json` (artifact `amd-nightly-summary`) and adds the run to
   the results site.

The tests run on the branches as they are that night, whether or not the sync
worked and whether or not the sync pull request has been merged.

Three workflows follow a nightly run that has completed, each from the run's
artifacts: `AMD Nightly Wheels` publishes the wheels of the wheels branch,
`AMD Nightly Bench` runs nixlbench on every branch that built a nixlbench
wheel, and `AMD KVBench` runs [KVBench](#kvbench) on the wheels of one branch.
The bench publishes nothing itself; `AMD Bench Publish` follows it and
puts its records on the site. None of them can change the nightly's result or
the publication of the wheels. The first two are in
[amd-bench.md](amd-bench.md#the-bench-workflow).

The container test runs for each ROCm version. The rocjitsu VM tests cover the
ROCm 10.2 backend only: the guest image of the pinned qemu-tool (v4.0.0)
carries ROCm 10.2, so for 7.14 and 10.1 the rocjitsu jobs skip their test with
a notice and succeed.

The bench VM lanes boot the same guest, from the same pins, and run the 10.2
backend only; see [amd-bench.md](amd-bench.md#lanes). All four workflows that
boot guests do so with
[qemu-tool-action](https://github.com/sbates130272/qemu-tool-action) over
[`fleet-overlay-common.xml`](../rocjitsu/fleet-overlay-common.xml), which
pins the images by digest.

Every branch is built for all three ROCm versions. The merge fails for a
branch whose `contrib/wheel_merge_rocm.py` has no PyTorch pin for one of them,
so a ROCm version is added to the wheels branch before it is added to the
`rocm-versions` default of `rocm-wheels.yml`.

A branch that cannot build ROCm wheels is skipped with a notice and does not
fail the run. That is `main` today: upstream has neither the `--rocm-version`
option of `contrib/build-container.sh` nor `contrib/wheel_merge_rocm.py`. The
skip ends by itself once upstream has both. A `for-upstream/` branch that
changes something other than the wheel build is skipped the same way. The
wheels branch is the exception: the run fails if it cannot build them.

The run fails when the sync fails, or when a branch that can build ROCm wheels
does not pass. A branch passes when the `plan`, `build`, `merge`, `test` and
`rocjitsu` jobs of its wheel workflow all succeed and wheels came out. Two
things are allowed to fail and are only reported:

- the two-guest job, `rocjitsu-2vm`;
- everything about the nixlbench wheel: its steps in `build`, which cannot
  fail that job, and the `nixlbench wheel` job. A branch whose nixlbench wheel
  did not build passes as if it had none, and the `nixl-rocm` wheels are
  published as they would have been.

### The sync pull request

- To resolve a conflict, merge `main-amd` into `amd-sync/upstream-main` and
  push. `main` is not touched. The nightly then leaves the branch alone, with
  a warning, until the pull request is merged; upstream commits that arrive in
  the meantime come with the next pull request.
- After the merge the nightly moves `amd-sync/upstream-main` back to the tip
  of `main` the next time `main-amd` is behind.
- The sync fails, and changes nothing, when `main` has a commit that upstream
  lacks. Reset `main` to upstream by hand to repair it.
- The pull request's author is the owner of `AMD_SYNC_TOKEN`. If `main-amd`
  requires an approving review, that person cannot be the one who approves.
- Pull-request workflows run on it as on any other pull request, because the
  token is not the workflow's own. A pull request opened with the workflow's
  own token would wait for approval before its workflows start, and would need
  "Allow GitHub Actions to create and approve pull requests" as well.

## The NVMe Key Value soak

`AMD NVMe KV Soak`
([`amd-nvme-kv.yml`](../../.github/workflows/amd-nvme-kv.yml)) exercises the
`NVME_KV` plugin and nixlbench's `NVME_KV` backend every night while they are
not upstream yet. It is no part of the nightly: it builds no wheel, publishes
nothing, and a failure in it stops nothing else. It runs at 04:47 UTC where
the nightly is enabled, and by hand:

```bash
gh workflow run amd-nvme-kv.yml [-f ref=<branch>] [-f soak-rounds=<n>]
```

`ref` is the branch that has the plugin and the backend,
`for-upstream/feat/nvme-kv-nixlbench` by default and on a schedule. The
workflow's own files, the scripts and the VM definitions are those of the
commit it runs at, `main-amd` on a schedule.

It has two jobs:

- **Build**: [`contrib/Dockerfile.nvme-kv`](../../contrib/Dockerfile.nvme-kv)
  builds NIXL with the plugin and its tests, and nixlbench, from that branch
  against ROCm 10.2, and packages them with the libraries they load. It fails
  when the branch has no `src/plugins/nvme_kv`, or the plugin is not built.
- **Soak**: boots one rocjitsu guest, as the other VM jobs do and from the
  same pins, with [`fleet-overlay-nvme-kv.xml`](../rocjitsu/fleet-overlay-nvme-kv.xml)
  over the common overlay. That adds an NVMe controller on the guest's PCI
  bus which SPDK serves over vfio-user, with one Key Value namespace held in
  memory. [`amd_nvme_kv_guest.sh`](../scripts/amd_nvme_kv_guest.sh) then finds
  the controller by its serial number and runs, on its namespace:
  - `nvme_kv_key_test`, which needs no device;
  - `nixl_nvme_kv_test --vram --soak N`: every kind of key, a batch, a
    missing key, a value in GPU memory, and then N rounds of four 64 KiB
    values in host memory and N in GPU memory, each with new data and
    compared after it is retrieved;
  - nixlbench WRITE and READ, from DRAM and from VRAM, 4 KiB to 64 KiB in
    batches of 1 to 4.

`soak-rounds` is 300 by default. A round in host memory takes a fraction of a
millisecond; one in GPU memory about 70 ms, because the copies go through
the emulated GPU. 20000 of each took 4 seconds and 24 minutes on a
workstation.

The job's summary has one row a check, and the job fails when a check does.
The `amd-nvme-kv-diagnostics` artifact has what each program printed, under
`kv-logs/`, the SPDK server's log, and the guest's kernel log.

Two things about the controller, which the overlay explains: its namespace is
alone on it, because this SPDK cannot serve a block and a Key Value namespace
together to Linux; and a runner reserves no hugepages, so the server has a
pool of 1024 MB for everything it holds in memory.

## KVBench

`AMD KVBench` ([`amd-kvbench.yml`](../../.github/workflows/amd-kvbench.yml))
runs KVBench, the tool in `benchmark/kvbench`, against the `nixl-rocm` and
`nixlbench-rocm` wheels of a finished `AMD Nightly` or `ROCm Wheels` run. It
builds no wheel, and a failure in it stops nothing else. It runs:

- after every nightly, on that night's wheels, unless the variable
  `AMD_NIGHTLY_KVBENCH` is `false`. It then adds its result to
  [the results site](#reading-the-site), whether its cases passed or not. A
  night that built no nixlbench wheel is not a failure: the run says so in a
  notice and its other jobs are skipped;
- on a pull request into `main-amd` that changes the workflow or its guest
  script, on the wheels of the latest nightly that still has a nixlbench
  wheel. It publishes nothing;
- by hand, and publishes only with `publish=true`:

```bash
gh workflow run amd-kvbench.yml [-f run-id=<id of the run>] [-f branch=<branch>] [-f publish=true]
```

Without `run-id` a run by hand takes the latest nightly on `main-amd` that
still has a nixlbench wheel. Either way the nightly has to build one: see
[amd-bench.md](amd-bench.md#the-nixlbench-wheel). Without `branch` it takes the run's only
branch, or [the wheels branch](#the-wheels-branch) when the run built several.
KVBench itself is that of the commit the wheels were built from; the
workflow's own files, the scripts and the VM definitions are those of the
commit it runs at.

It boots the guest of the bench's `vm1-local` lane, as that lane does and from
the same pins, and installs the two wheels. In a second environment it then
installs AMD's PyTorch, as the wheel's `rocm<X>.<Y>` extra does, and what
KVBench's `pyproject.toml` asks for, except its `nixl` and `torch`, which on
PyPI are the CUDA builds. [`amd_kvbench_guest.sh`](../scripts/amd_kvbench_guest.sh)
starts an etcd server in the guest and runs:

- KVBench's unit tests, and `kvcache` and `plan` on its example models;
- `profile` with the POSIX backend on the guest's spare NVMe drive, WRITE and
  READ. `profile` discards nixlbench's exit status, so the script starts
  nixlbench through a launcher that keeps it and the arguments it was given;
- `ct-perftest` with two ranks over UCX, in host memory and, where the guest's
  GPU is usable, in GPU memory. The second is not required;
- `sequential-ct-perftest` on two workloads of KVBench's generator: storage
  alone with two ranks, and storage with UCX transfers with four.

The ranks are processes in the one guest, and the workloads are a few MiB. No
case uses `--verify-buffers`: as KVBench is today that check cannot pass.

The job's summary has one row a case, and the job fails when a required case
does. The `kvbench-results` artifact has what each case and each rank printed
and the JSON KVBench wrote; `kvbench-diagnostics` has what the lane keeps of
the guest and the stack; `kvbench-summary` has `kvbench-summary.json`, which
is what the site is given:

| Field | Holds |
| --- | --- |
| `stamp` | The UTC start of the KVBench run, as `YYYYMMDDTHHMMSSZ`. |
| `run_id`, `run_attempt` | The KVBench run. |
| `source_run_id` | The nightly or wheel run whose wheels were used. |
| `branch`, `sha`, `version`, `rocm` | The branch of those wheels, its commit, the wheels' version and the ROCm backend that ran. |
| `passed`, `reason` | Whether there were cases and every required one passed; if not, why. |
| `cases` | `name`, `status` (`pass`, `fail` or `skip`), `required`, `seconds` and `description` of each case. |

A run that ended before any case ran has no case and has not passed.

## Repository settings

| Setting | Value | Why |
| --- | --- | --- |
| Default branch | `main-amd` | See [Branches](#branches). |
| Branch protection on `main-amd` | Pull request required, linear history not required | See [Branches](#branches). |
| Actions | Enabled, and the `AMD Nightly` schedule enabled | Scheduled workflows are off by default in a fork, and GitHub switches them off again after 60 days without activity in the repository. |
| Variable `AMD_NIGHTLY_ENABLED` | `true` | Every job checks it, so a copy of the workflow in another fork does nothing on its schedule. A run started by hand does not need it. |
| Variable `AMD_NIXLBENCH_WHEEL` | Unset, or `true` | Unset, the nightly builds no nixlbench wheel and a `ROCm Wheels` run started by hand does. `true` builds it in the nightly as well, which can hold each `build` leg for up to 25 minutes more, and `Results` for 2, before the wheels are published. `false` builds it nowhere. See [amd-bench.md](amd-bench.md#the-nixlbench-wheel). |
| Variable `AMD_NIGHTLY_BENCH` | Unset | `false` stops `AMD Nightly Bench` from following the nightly; a run started by hand still works. |
| Variable `AMD_NIGHTLY_KVBENCH` | Unset | `false` stops `AMD KVBench` from following the nightly; a pull request or a run started by hand still works. |
| Variable `AMD_BENCH_PUBLISH` | Unset | `false` stops `AMD Bench Publish` from following the bench; a run started by hand still works. See [amd-bench.md](amd-bench.md#publishing). |
| Secret `AMD_SYNC_TOKEN` | See below | The sync job's pushes and its pull request. |
| Pages | Deploy from a branch, `gh-pages`, `/` | Serves the results site. The nightly creates the branch on its first run; Pages itself has to be switched on once by an administrator. |

`AMD_SYNC_TOKEN` is a fine-grained personal access token whose resource owner
is the organisation, limited to this repository, with:

- **Contents: read and write**, to push `main` and `amd-sync/upstream-main`.
- **Workflows: read and write**, because upstream's commits change files under
  `.github/workflows`, and GitHub refuses such a push without it. This is why
  the workflow's own token cannot do the sync: it can never have this
  permission.
- **Pull requests: read and write**, to open the sync pull request.

The classic equivalent is the `repo` and `workflow` scopes. Without the secret
the sync job is skipped with a warning and everything else still runs. The
token expires; the sync then fails with "could not fetch" or "could not
fast-forward" until the secret is replaced. A GitHub App cannot stand in for
it as the workflow is written: an App's tokens last an hour, and the workflow
has no step that mints one.

The sync job is the only user of the secret. Everything else runs with the
workflow's own token: read-only, except in the jobs that publish. The report
job and the `publish` job of the wheel publisher have `contents: write` to
push to `gh-pages`, the latter for its releases as well. The `publish` job of
`AMD Bench Publish` has it for the same two things: the push and the
`bench-raw-*` releases. Its `verify` job has `contents: read` and
`pages: read`, to ask where the site is served, and writes nothing.

A push made with `AMD_SYNC_TOKEN` starts workflows like any other push, so the
upstream workflows that run on a push to `main` start in this fork each time
the mirror moves. Disable the ones that cannot work here:

```bash
gh workflow disable aws_efa_validation.yml
gh workflow disable build_validation.yml
gh workflow disable fern-check.yml
```

`pre-commit.yml` also runs on every push and can be left on or disabled.

Upstream's `Request NVSkills CI` is skipped in the fork: it waits for a status
that NVIDIA's service reports only to upstream, and would fail every pull
request that changes `skills/`, an upstream sync included.

Upstream's `copyright-checks` is skipped in the fork, which cannot pull its
container image. `AMD Copyright Checks`
([`amd-copyright-checks.yml`](../../.github/workflows/amd-copyright-checks.yml))
runs the same script, `.github/workflows/copyright-check.sh`, on every pull
request instead.

One upstream pull-request check fails on pull requests into `main-amd`, so it
cannot be a required check there; `gh workflow disable` switches it off:

- `PR Size Check` fails a pull request that adds more than 500 lines to files
  that already exist.

The dependency stage of the wheel build is cached per ROCm version, about
1.3 GB each against a limit of 10 GB for the repository. Every build reads
that cache. Only a build of the wheels branch writes it, which for the nightly
is that branch's leg; a build of any other ref does not. A build started by a
tag or by a pull request from a fork never writes it. A pull request from a
branch of this repository builds the wheels branch and so may write, but what
a pull request caches is readable by that pull request only.

Every branch the nightly builds is trusted as much as `main-amd`. The build
runs the branch's own `contrib/build-container.sh` with access to that shared
build cache and to the run's artifacts, which the wheel publisher reads. Only
list, or start a run on, a branch whose contents you would merge. That holds
most of all for the wheels branch, whose build writes the cache and whose
wheels are published.

## Pull requests into `main-amd`

A pull request that changes the wheel workflows, the scripts they run, the VM
definitions or `.github/amd-wheels-branch.txt` starts `ROCm Wheels`. The pull
request holds no wheel code to build, so the workflow builds the wheels
branch, for Python 3.12 only, and tests it with the pull request's own
workflow files, scripts and VM definitions. A change to the CI is tried end to
end this way before it is merged. Nothing is published from a pull request.

A pull request that changes `.ci/scripts`, `.ci/bench` or the workflow itself
starts `AMD CI Tests`
([`amd-ci-tests.yml`](../../.github/workflows/amd-ci-tests.yml)). It runs the
unit tests under `.ci/scripts/tests` and `amd_bench_run.py validate` on the
bench matrix and on every env template. It builds no wheel and boots no guest,
and no bench lane runs on a pull request. To try a change to the lanes, push
the branch and start the bench on it by hand, on a run that has a nixlbench
wheel. GitHub offers that once the workflow's file is on `main-amd`:

```bash
gh workflow run amd-nightly-bench.yml --ref <branch> -f run-id=<id of the run>
```

A change to NIXL itself does not start `ROCm Wheels`. The workflow is on
`main-amd` only, so neither a push to a `for-upstream/` branch nor a pull
request into one runs it, and the change is first built by the next nightly.
To try it before it reaches the wheels branch, push it as a branch of this
repository and start the workflow on it by hand:

```bash
gh workflow run rocm-wheels.yml -f ref=<branch with the change>
```

A wheels branch that does not build also fails `ROCm Wheels` on each pull
request into `main-amd` that starts it, whatever that pull request changes.

A `v*` tag pushed on a commit of `main-amd` starts `ROCm Wheels` as well. That
run builds the wheels branch as it is at that moment, not the tagged commit,
and publishes nothing.

## Adding a branch

Add its name on a line of `.github/amd-nightly-branches.txt` on `main-amd`.
Names may hold letters, digits, `.`, `_`, `-` and `/`. A `/` becomes `-` in
artifact names, in the release tag `nightly-<slug>` and in the site's paths.
At most twelve branches are built in one run. A listed branch that does not
exist is skipped with a warning.

A line ending in `/*` stands for every branch under that prefix. The list has
`for-upstream/*`, so a branch pushed as `for-upstream/<name>` is built and
tested the same night with no change to the list. Anyone who can push a branch
under a listed prefix can therefore have it built; see the note on trust above.
The limit of twelve counts the branches a prefix matches, and the run fails when
it is exceeded.

A new branch is tested and shown on the results site. Its wheels are not
published unless it is [the wheels branch](#the-wheels-branch).

## Running one branch by hand

For the whole nightly on chosen branches, results site included:

```bash
gh workflow run amd-nightly.yml -f branches="for-upstream/feat/rocm-wheels" -f skip-sync=true
```

`branches` is a list separated by spaces and replaces the file for that run.
When the wheels branch is among them and passes, `AMD Nightly Wheels`
republishes its nightly wheels as well: the version is the same as that day's
scheduled run, the contents are new. Use the form below when nothing should be
published.

For the wheel workflow alone, with nothing published:

```bash
gh workflow run rocm-wheels.yml -f ref=for-upstream/feat/rocm-wheels -f version-suffix=.dev20261118
```

Both inputs are optional. Without `ref` the workflow builds the wheels branch;
without `version-suffix` the version is the one in `pyproject.toml`. The
workflow files and the test scripts are those of the branch the run is started
on, whatever `ref` is.

## Reading the site

The site is `https://<owner>.github.io/<repo>/`, served from `gh-pages`. The
nightly's report job writes the results part, with
[`amd_results_site.py`](../scripts/amd_results_site.py):

- `data/nightly/<stamp>/summary.json` is one night's `nightly-summary.json`.
  `<stamp>` is the UTC start of the run, as `YYYYMMDDTHHMMSSZ`.
- `data/nightly/index.json` lists the nights, newest first, with each branch's
  result, version and commit.
- `classic.html` shows, per branch, a grid of every check by night (pass, fail,
  skip, not run) and the trends: build and test durations, wheel sizes, and
  transfer rates with the transport or storage path each one used. It is one
  long page that works without a build step, and without JavaScript still
  lists the runs. Until the app below is first published it is `index.html`.

`AMD KVBench` writes the KVBench part with the same script, when it follows a
nightly:

- `data/kvbench/<stamp>/summary.json` is the `kvbench-summary.json` of one
  [KVBench](#kvbench) run. `<stamp>` is the UTC start of that run, an hour or
  so after the night's; `source_run_id` in it is the nightly's `run_id`.
- `data/kvbench/index.json` lists the runs, newest first, each with its
  branch, version, commit, whether it passed, and the result of each case.
- The classic page lists the last 30 runs in a table under the nights.

`AMD Results Site` ([`amd-site.yml`](../../.github/workflows/amd-site.yml))
writes the root page, an app built from [`.ci/site`](../site/README.md):

- `index.html` and `assets/` are the app. It opens on a summary of the latest
  night and of the bench runs, and the rest is reached by choosing: a branch
  and a night for its jobs, tests and checks; a metric, a branch and series
  for a trend; a branch and a lane for the bench cases and ratios. A choice is
  kept in the address, so it can be linked to. The summary also has the
  KVBench runs: how many required cases of the latest one passed, and each
  case by run. A case that failed and is not required is marked apart from a
  failure.
- `site.json` names the commit the app was built from. Its presence is what
  moves the page of `amd_results_site.py` from `index.html` to `classic.html`.

The app holds no data. In the browser it reads `data/nightly/`,
`data/kvbench/index.json` and `data/bench/v1/latest.json` and
`manifest.json`, so a new night, KVBench run or bench run shows without a
rebuild, and the workflow publishes only when `.ci/site`
changes on the default branch.

On a pull request that touches `.ci/site` or `.ci/scripts` the same workflow
lints, tests and builds the app and then drives it in a browser against a site
written by the publishers
([`amd_site_fixture.py`](../scripts/amd_site_fixture.py)). That is the check
that the app and the data agree: a publisher that changes the shape of what it
writes fails there. `AMD Workflow Lint`
([`amd-workflow-lint.yml`](../../.github/workflows/amd-workflow-lint.yml))
runs actionlint, with shellcheck, over the `amd-*` and `rocm-*` workflows on a
pull request that touches one.

`AMD Bench Publish` writes the bench part, with
[`amd_bench_publish.py`](../scripts/amd_bench_publish.py):

- `bench/index.html` shows the latest bench run of each branch with its failed
  cases, and every run as a row of lanes; `bench/runs/<shard id>.html` is one
  run, with its failures, skips and blocked cases.
- `data/bench/v1/` holds the records behind those pages: `manifest.json`,
  `latest.json`, the matrix of each run and one directory of gzip NDJSON
  files per branch of each bench run.

The classic page links to `bench/index.html` once a bench run is published;
the link appears with the next nightly, which is what renders that page. The
layout is a contract and is described in
[amd-bench.md](amd-bench.md#the-layout-on-gh-pages).

Five jobs push to `gh-pages`, never forced: the nightly's report, the wheel
publisher, the bench publisher, the site publisher and the publish job of
`AMD KVBench`. Each stages its own
paths only: the classic page and `data/nightly/`; `wheels/` (with
`wheels/index.json`, the list of pip indexes the app's overview reads to say
how to install the wheels); `bench/` with
`data/bench/v1/`; `index.html`, `assets/` and `site.json` (the site
publisher also renders the classic page, so that it is there before the next
nightly, and removes nothing outside `assets/`); and the classic page and
`data/kvbench/`. The
first two share the job group `gh-pages`, which runs one job and lets one
more wait; the bench publisher has a group of its own, `gh-pages-bench`, so
that it can never take that waiting place from the wheel publisher, and so
has the site publisher, `gh-pages-site`, and KVBench, `gh-pages-kvbench`; a dry run of the bench publisher
writes nowhere and is in no group. The groups only keep jobs from piling
up. What keeps the branch consistent is the push:
a writer whose push is refused because another got there first starts again
from a fresh shallow clone after a random pause of 5 to 24 seconds. After five
attempts it gives up, failing its job and leaving `gh-pages` as it was. The
wheel publisher has by then uploaded the new wheels to the pre-releases; the
pip index still lists the previous night's, which are kept. The bench
publisher has by then archived the raw records, and publishes them with its
next run.

The bench publisher then checks, in a job outside its group, that the site
serves what it pushed and that the root page, `data/nightly/index.json` and
`wheels/index.html` still answer. That wait, up to 15 minutes, holds up no
other writer.

The workflows keep their files in pre-releases:

| Release | From | Assets |
| --- | --- | --- |
| `nightly-<slug>` | The wheel publisher | The nightly wheels of the wheels branch, replaced each night it passes. |
| `bench-raw-<YYYY>-<MM>` | The bench publisher | The raw records, logs and matrix of each bench run of that month. Added, never replaced. Public and permanent: see [amd-bench.md](amd-bench.md#the-raw-releases). |

The transfer rates come from emulated devices on shared runners. Each is the
bytes a check moved divided by the time the whole check took, set-up included.
They show whether something changed from one night to the next and say nothing
about real hardware.

Each branch entry of the summary has `passed`, a `reason` when it did not
pass, the `wheels_artifact` name, and under `results` that branch's
`results.json` from the wheel workflow: the result and duration of each job,
the wheels with their sizes and hashes, and every check of every test script.
The two-guest job runs one script eight times, so its entries carry a `label`
such as `stage2-initiator`.

`results.json` also has a `nixlbench` key, which takes no part in `passed`:

| Field | Holds |
| --- | --- |
| `required` | Always `false`. |
| `supported` | Whether the source has the nixlbench wheel scripts. |
| `enabled` | Whether this run was to build the wheel. |
| `result` | The result of the `nixlbench wheel` job, or `null`. |
| `artifact` | The name of the artifact with the merged wheel, or `null`. |
| `wheel` | `file`, `bytes` and `sha256` of the merged wheel, read from that artifact, or `null` when there is none. |
| `rocm` | The ROCm versions whose backend is in the merged wheel. |

Go by `wheel`, not by `result`: a job that is allowed to fail can report
success after a failure.

## Publishing to CoCo

CoCo is AMD's internal test dashboard. Its NIXL page has a card of nightly
test results that can show one source for each machine NIXL is tested on.
[`amd_coco_publish.py`](../scripts/amd_coco_publish.py) sends what this fork's
nightly published on `gh-pages` to a CoCo server, so that these runs can be
such a source. No workflow runs it: a GitHub-hosted runner cannot reach the
server, so it runs on a machine inside AMD's network, by hand or on a schedule
there.

```bash
export COCO_WEB_URL=<the server>       # or --url
export COCO_WEB_TOKEN=<an API token>   # or --token-file FILE, never an argument
export COCO_WEB_CA_FILE=<a PEM file>   # or --ca-file FILE
python3 .ci/scripts/amd_coco_publish.py publish --last 2
```

`publish` is `scrape`, which writes a report, followed by `push`, which sends
one. Run apart (`scrape --out report.json`, then `push --report report.json`)
the report can be read in between, and `--dry-run` sends nothing. The token is
made on the server's API Tokens page, and what it writes is recorded as the
user it was made for. The output names the token by its label and never by a
part of it. The PEM file is needed when the server's certificate is one it
signed itself: it is that certificate, and without it the HTTPS connection is
refused before the token is sent.

It reads `data/nightly/` and `data/bench/v1/` from a shallow fetch of
`gh-pages` into `--cache`, or from a checkout given with `--pages`. It also
asks the GitHub API once for each nightly run, for the event that started it,
and keeps the answer in `--cache`. `AMD_COCO_GITHUB_TOKEN`, when set, goes with
that question; `GITHUB_TOKEN` is not read, because a token the organisation
refuses fails a read that needs no token.

Each branch of a night that could build ROCm wheels becomes one CoCo session:

| In CoCo | From the nightly |
| --- | --- |
| Machine `gha`, job `gha-nixl-nightly-<slug>` | A job for each branch, so that a card names one build. `--machine` and `--config-template` change the names. |
| Hardware `gha-rocjitsu` | The same for every lane: GitHub's runners, with an emulated GPU and NIC. |
| Stack `rocm-<version>_nixl-<slug>` | One for each ROCm version, with the branch's commit and version as its `nixl` component. `nixl-<slug>` holds what ran with no ROCm, and `rocm-<version>_nixl-<slug>_integration` the lanes of the [integration build](amd-bench.md#the-integration-build). |
| One `nixl_ci` run | The jobs of the nightly, a result each, so that a build that failed shows as a failure and not as a night with no test. |
| `nixl_wheel` runs | Each script a wheel job ran, with its checks. |
| `nixlbench` runs | Each case of the bench lanes that [speak for the night](amd-bench.md#shards-supersession-and-the-latest-run). `crash` reads as `error` and `not-run` as `blocked`. |
| `nixl_probe` runs | The probes of each bench lane. |

- Only a nightly that GitHub says a schedule started is sent as `scheduled`,
  which is what the dashboard's cards read. One started by hand is sent as
  `manual`. One whose event GitHub did not tell is left out and the command
  exits 1, so that a later run sends it. `--trigger-kind manual` sends every
  night as `manual`: use it to try a server without anything showing on a
  card.
- Every id is derived from what it names, so a night sent again updates the
  same rows. `--last` counts the newest nightly runs, those started by hand
  included. Keep it at 2 or more: a bench run published after a night was
  first sent is added by the next send.
- No performance row is sent. The times are of emulated devices, and beside
  those of real hardware they would mislead.
- A send takes minutes. The production server needs about 0.7 seconds for a
  run, so a night of the wheels branch with its bench lanes, some 340 runs,
  takes about four minutes. A request holds at most 50 runs, as those of
  CoCo's own client do. One that gets no answer in two minutes is sent again
  as two halves, not as it was.
- The requests name version 2 of the server's payloads, the oldest that holds
  what is sent. A server refuses a version newer than its own, and the later
  ones add only tables of performance rows.
- The card is CoCo's side: its dashboard configuration names this machine and
  job as a source.
