# Full qualification on an Ubuntu runner

The hosted workflow selects Ubuntu 22.04 and explicitly installs Python 3.12.16
and bubblewrap 0.11.1. Ubuntu 24.04 remains the standalone local baseline
(Python 3.12 and pyparsing 3.1.1). Run on a fresh VM with sudo, apt access, npm registry access, and working
unprivileged user namespaces. No authentication or operator state is needed.
The install script installs bubblewrap and the suite's system/Python dependencies,
including `python3-markdown-it` for the companion overlap parser. Shell utilities
are explicitly installed through bash, coreutils, findutils, diffutils, grep,
sed, gawk, util-linux and procps; the preflight checks their executable resolution,
the five Python dependencies and libseccomp before emitting `env.sh`.
Node and npm come exclusively from the official Linux x64 Node `24.21.0` tarball.
`node-pins.json` pins that exact version, archive URL and SHA-256 from the official
release's `SHASUMS256.txt`; the release follows baloot-platform's
`.baloot-node-version` convention (there was no pilot-side Node pin).
The checksum was retrieved from nodejs.org via the browser tool on 2026-11-14
after shell DNS failed. No apt Node or apt npm is installed.
`install_node.py` verifies the committed SHA-256 before opening the archive and
uses Python's tarfile data filter to retain npm's safe internal symlinks.
Its downloads use the same no-proxy/no-redirect transport guard as Codex.
Node is verified and extracted unprivileged in `ROOT/node`, then published with
sudo into `/usr/local/lib/node-24.21.0`, owned by root and without group/other write
permission. Provisioning uses sudo to create `/usr/bin/node` and `/usr/bin/npm`
as symlinks to its `bin/node` and `bin/npm` (apt also requires sudo). Existing
installation directories are refused. The npm link is required because the
production sandbox uses `PATH=/usr/bin:/bin`.
The destination selector imports `SYSTEM_TREES` from `sup/isolation_policy.py`:
the current `/usr` bind covers `/usr/local/lib`, while `/opt` is not mounted.
If policy changes, the selector considers `/opt/node-<version>`, then
`/usr/lib/node-pinned-<version>`, and fails if none is covered by an existing bind.
`PILOT_NODE_INSTALL/bin` leads PATH, preserving bundled npm. Both the production
sandbox and outer wrapper already mount `/usr` read-only, so no extra Node bind
is needed. The former wrapper-only bind has been removed. Every existing
isolation setting and kernel preflight is retained.
Before publishing `env.sh` or success, provisioning requires the exact pinned
`node --version`, a working nonempty `npm --version`, acceptance of
`node --test-isolation=none --version`, and the same Node at `/usr/bin/node`.
In both install and local modes, `/usr/bin/node` and `/usr/bin/npm` must resolve
strictly to real files beneath existing system trees from the imported production policy;
a `/tmp` installation or dangling link fails before `env.sh` or success.
The system node/npm check runs with the production `PATH=/usr/bin:/bin` too.

The script then
queries official npm metadata for the exact `@openai/codex@0.172.0` launcher and
`0.172.0-linux-x64` native package. `codex-pins.json` records both official
tarball URLs and SHA-512 integrity values, with the metadata retrieval receipt.
Install mode currently admits only Linux x86_64. Missing metadata, any mismatch,
and every HTTP redirect fail closed. Both downloaded tarballs must match the
committed hashes before either is opened or extracted, using Python's tarfile
data filter. The verified packages are placed directly in the CLI package layout;
there is no npm dependency resolution, second fetch or lifecycle execution.
`codex-npm-metadata-{launcher,linux-x64}.json` retains fresh registry responses in
the disposable root. Update the pins, install_codex.py and prepare.py together
and requalify.
The initial receipt is a hash-verified replay of npm's public registry HTTP cache
(retrieved 2026-11-06); fresh retrieval in the repair session failed DNS. Install
mode always requires fresh matching metadata and has no cache fallback.

```sh
export PYTHONDONTWRITEBYTECODE=1
unset GIT_DIR GIT_WORK_TREE PILOT_TEST_ROOT
bash sup/ci/provision.sh --install "$PWD" "$RUNNER_TEMP/pilot-qualification"
source "$RUNNER_TEMP/pilot-qualification/env.sh"
PILOT_TEST_LOG_DIR="$RUNNER_TEMP/selftest-logs" bash "$PILOT_TREE/sup/selftest.sh"
PILOT_TEST_LOG_DIR="$RUNNER_TEMP/e2e-logs" bash "$PILOT_TREE/sup/tests/e2e/run.sh" "$PILOT_TREE"
```

ROOT must not exist and must be outside the repository. The environment file is
created only after the real wrapper passes its namespace and read-only candidate
probe. Failure to create user namespaces is a hard error (including AppArmor or
kernel denial); there is no test skip, sysctl change, AppArmor relaxation or
unsandboxed fallback. A runner with such a denial cannot qualify this suite.

`prepare.py` reuses `landing.assemble_candidate`, which validates the complete
repository companion manifest, copies its reviewed members and applies the same
candidate overrides and runtime-directory assembly as landing. It exports
`PILOT_TEST_TOOLS_ROOT` as the resulting `generation/codex-tasks` directory.
`test-isolated.sh` binds the assembled tools read-only in the kernel for every
qualification command. Source modes are preserved so bootstrap fixtures can copy
the snapshot into their private writable hosts. The repository is not chmodded.
No tools are discovered from an operator installation.

The wrapper requires physical absolute directories for `PILOT_CODEX_INSTALL`,
`PILOT_TEST_TOOLS_ROOT`, `PILOT_TEST_HOST_HOME`, and `PILOT_TEST_HOST_CONFIG`.
The last must be the physical `.config` directory of the declared host home;
provisioning creates it if absent. That directory is masked by a private tmpfs,
just as the prior operator-specific config path was. Candidate, companion and
CLI paths cannot be underneath that mask. `PILOT_TREE` defaults only to the
wrapper's own repository. An optional `PILOT_TEST_LOG_DIR` must be absolute.
For an outer invocation the resolved host home must equal the invoking `HOME`.
For nested qualification (including `landing.check_companions`), the wrapper
sets `PILOT_TEST_CONTEXT` to a fresh random token. A matching record is mounted
read-only at `/run/pilot-test-isolation.json`; its backing directory is outside
the writable test tree and hidden by the private `/tmp`. `/run` is replaced by
this context directory. Inputs below `/run`, or covering the context backing
directory, are refused. The original host home is bound read-only before its
config mask, so its identity survives even for a test home under `/tmp`.
Nested calls require that token, the recorded physical host-home and private-HOME
device/inode identities, and an exact tmpfs mount on the original host config
(`findmnt`, supplied by util-linux). Each nested wrapper repeats the mask and
issues its own context. Clearing `PILOT_TEST_ROOT` does not affect this check.
An environment token without the read-only record is refused, including an empty
token; changing either home to a decoy or changing/removing the token also fails.
Read-only root/candidate/tools/CLI mounts, private tmp/home/state, PID namespace,
synthetic CLI login files, credential removal and the write-boundary probe are
retained. An explicit user namespace and no-bytecode setting are added. This
wrapper remains the existing filesystem boundary; E2E additionally uses its
existing network-filter entrypoint.

For an offline simulation only, copy a real installation (including its platform
package) outside the repository, use a fresh clone with the proposed changes
overlaid, and run under `env -i HOME=/tmp/... PATH=/usr/bin:/bin`:

```sh
bash sup/ci/provision.sh --local "$PWD" /tmp/qualification /tmp/codex-package
source /tmp/qualification/env.sh
```

Local mode validates the same exact package version and runs the same kernel
preflight. It also requires an already installed Node matching `node-pins.json`,
a working npm and the required isolation flag at both Node paths. It never
changes `/usr/bin/node`. It deliberately does not claim to exercise apt or retrieve npm
metadata; those remain installation checks. Neither mode runs the CLI against a
model or reads operator login/config contents.

`land.sh --dry-run` still requires a committed, clean candidate and a retained
active-generation receipt. That deployment qualification is separate from a
fresh runner's selftest/E2E commands; do not bypass its clean-tree or deployment
checks. The hosted workflow below provides fresh-runner qualification.

## GitHub pull-request gate (G01)

`.github/workflows/pilot-qualification.yml` runs the existing complete selftest
and connected E2E on opened, reopened, ready_for_review and synchronize of an open, non-draft,
same-repository pull request into main (owner decision 2026-12-02), and when `pilot-qualification` is added
by hand. It uses a fresh Ubuntu 22.04 runner,
immutable action commits, read-only
repository permission and no persisted checkout credential. The policy anchor
comes from GitHub's PR base, never from candidate code. Full history
is fetched and `PILOT_SIZE_GIT_ROOT` names that checkout for the Git-free
assembly. Provisioning, namespace enforcement and pinned dependency checks are
mandatory; there is no skip or unsandboxed fallback. E2E still runs after a
selftest failure if provisioning succeeded, while the job remains failed.
Logs are retained on success and failure. No model request or deployment runs.

### Reviewed label release gate (historical, superseded 2026-12-02)

Owner decision 2026-12-02 (public repository, free hosted runners): qualification now starts on every push to a
non-draft PR; the label is optional and re-runs by hand. The label-only sequence below is kept for history. A
push cancels the older run of the same PR, so a stale head cannot set `pilot-gate` on the new head.

Create each new PR as a draft. Complete static checks and explicitly request
GitHub Codex review on the final head while it is still draft; request that review
manually if automatic review does not run on drafts. Resolve all actionable
findings and re-review any changed head. Then mark the PR ready for review and
wait for the official automatic Codex review triggered by that transition.
Only after that review is complete with no unresolved findings on the current
head, add the `pilot-qualification` label to start one full hosted qualification.
The workflow condition checks the event label, open state and draft state; it does not query
or replace the supervisor's review/head verification.

This sequencing addresses an observed cost failure on PR #82: a clean manually
requested draft review was followed by another automatic Codex review at Ready,
which found an additional P2 after qualification had already started. That CI run
was cancelled. Ready now starts no qualification runner, allowing its automatic
review to finish first. Adding the release label starts CI after that review;
it does not itself request another Codex review. This changes scheduling only,
not the complete suite, isolation, artifacts, required job name or merge gates.

Before any further edit or push, remove `pilot-qualification` and convert the PR
back to draft. Wait for GitHub to reflect draft state and cancellation of any old
qualification, then push the changes and repeat static checks, draft review,
Ready automatic review, and label release for the new head. A label already
present on a draft does not launch CI when the PR becomes ready: remove and re-add
it only after the Ready review is clean. A PR opened directly as ready must first
return to draft and follow this same sequence. There is no duplicate qualification
on a push to main after merge.

The workflow listens to `ready_for_review`, `converted_to_draft`, `synchronize`,
`closed` and `labeled`. Only a `labeled` event for `pilot-qualification` whose PR
is open and not draft admits `Pilot selftest and E2E`. Ready and the other lifecycle events
share the qualification concurrency group, cancelling obsolete work while their
job is skipped before runner allocation. Unrelated label events use a separate
`-metadata` group: adding an unrelated label must not cancel legitimate CI.
Different PRs have different groups. Labeling a closed PR never admits the heavy
job. Removing a label alone is not a cancellation
event; the required draft transition provides cancellation before further edits.

GitHub does not promise concurrency event ordering. Do not toggle draft/ready,
push or add the release label rapidly: wait for the current head, Ready review
and lifecycle events to settle. A late Ready/synchronize event can cancel a
qualification run. Inspect the event/head and current PR state before a deliberate
recovery; an unrelated label cannot be used to release or cancel qualification.

A skipped or cancelled workflow/job is not qualification evidence, even if
GitHub presents its check as non-blocking or successful. Require the actual
successful provisioning, full selftest, connected E2E and identity/artifact
checks for the current head. Draft/ready state, the label and a green summary
alone are not the merge gate. Later skipped metadata bookkeeping does not replace
or invalidate an independently verified full successful run on the unchanged
head; it must never hide a failed or cancelled qualification. Recheck current
head, final review and fresh
base/tree integration proof immediately before merging.

Rerun a failed or cancelled qualification only for a recorded, understood
transient infrastructure/cancellation reason, with unchanged candidate head,
PR still ready, release label present, and the final Ready-triggered review clean.
A rerun uses the original labeled-event snapshot; do not rerun an old head or treat
it as qualification of a new one. Test, source or review failures require the
remove-label/draft/edit/review/Ready-review/release cycle, not automatic retries.
Keep the reason and run-attempt identity with the final evidence. This policy
is not active until its workflow change is published and does not retroactively
remove already queued runs.

The main-push trigger is absent. If an older workflow still queues a duplicate
post-merge run, the supervisor may suppress only that duplicate using `[skip ci]`
in the final merge commit message, after complete same-head qualification and
clean review, under the fresh base/tree proof below. Verify the actual merged
tree afterward. Never put a skip directive in a candidate commit, use it instead
of required head qualification, or bypass an actual required merge/main check.

Qualification checks out the release-label event's exact PR head,
not the default pull-request merge ref. Before provisioning it verifies the
checkout against that event-provided SHA and retains
`pilot-logs/qualification-identity.json` with the candidate, actual checkout,
trusted base, event SHA, run ID and attempt. The event SHA can still identify a
synthetic merge commit; it must not be confused with the tested checkout.
This qualifies the candidate itself, not its integration with a newer main.

An unchanged qualified head may retain its evidence when the CI-recorded trusted
base is its ancestor, that base's tree equals current main's tree, and a clean
three-way merge with current main produces exactly the qualified candidate tree.
Record the commit/tree identities and merge calculation; recheck head and main
immediately before merging and verify the actual merged tree afterward. This
supplies integration evidence without claiming another SHA was reviewed or
qualified. Repository ancestry or merge-queue requirements still apply if enabled.
Otherwise integrate changed source normally and obtain review and qualification
for the new candidate head.

For merge review, inspect the existing run and its identity artifact, require
successful provisioning, complete selftest and connected E2E, then compare the
candidate SHA with the PR's current head again. A changed head needs new evidence.
A missing artifact, skipped/failed step or inaccessible run does not establish
qualification. Require a Codex review for that same head with no unresolved
error findings before merging, as directed by the owner. A review of an older
head is not sufficient. Run `43621355633` on
`aa86b9b5103c2ba0639a5163bfc2c83435c87b5b` is historical evidence only.

The Codex cloud development environment is deliberately limited to editing,
review and static checks. Local bubblewrap failure does not block that work or
trusted static tool installation, but prohibits application execution and
sandbox-dependent tests. Do not run `provision.sh` there or weaken isolation;
use this hosted workflow for runtime qualification. Do not import production
state/secrets, start the live pilot, invoke paid model calls or deploy as part of
this development workflow. The static-only scope remains in force even if a
later prerequisite probe succeeds; that alone does not qualify runtime use.

After a successful real run, repository administration must require the check
`Pilot selftest and E2E` for main, require reviewed changes, and disallow direct
unreviewed updates. Workflow installation alone does not establish branch
protection. A failed provisioning or qualification run must block the merge;
do not rename, bypass or downgrade the check to make a candidate pass.

The last observed enforcement state is recorded in [ROADMAP.md](../../ROADMAP.md).
Main was observed as unprotected with no repository rulesets. The owner authorized
the supervisor to complete the plan while manually enforcing exact-head GitHub
Codex review and qualification before every merge. This process does not enable
GitHub branch protection; preserve the administration gap until new API evidence
establishes a change.

The hosted 24.04 image denied the mandatory bubblewrap UID mapping. Hosted
26.04 passed an outer namespace but denied nested namespaces in the actual suite.
The 22.04 image needs newer runtimes: its Python 3.10 lacks hashlib.file_digest
and bubblewrap 0.6.1 lacks --disable-userns. Hosted provisioning therefore builds
bubblewrap 0.11.1 from its SHA-256-verified official release archive, unprivileged,
then installs the binary root-owned with mode 0755. Python is pinned separately.
No sysctl, AppArmor, setuid or sandbox flag changes are made. Provisioning now
requires two nested real wrappers to pass before publishing its environment.

Selftest streams the enforcement suite into both its retained file and the CI
log. The workflow bounds selftest to 45 minutes (timeout is failure), leaving
time for mandatory E2E and evidence upload within the 55-minute job limit.
These are stop limits, not scheduled durations or permission to retry failures.
The qualified 3,741-test baseline in run 43775255165 took 1,875.353 seconds.
Run 43794157536 hit the former 35-minute cap after starting 3,312 of the
candidate's estimated 3,817 tests. At the same last baseline method, the
qualified baseline still had about 640 seconds remaining; its earlier prefix
cost about 1,235 seconds, comparable to the candidate's prefix after excluding
the new methods' approximately 852 seconds of emitted-header gaps. Header gaps
include setup and buffering and are not exact benchmarks. The 35-minute cap
could therefore not cover the full suite even after removing several minutes
of duplicate fixture work. The candidate now shares genuine historical fixture
evidence while retaining fresh Tasks, all current full Completion checks and
every negative case, and uses the existing broker through a smaller client.
The bounded headroom avoids paying for another predictably incomplete full
run. Draft/manual-review/Ready-review gates still permit only one full release
per final candidate, without automatic reruns. Every per-test, writer and
isolation limit is unchanged; every required test and assertion must pass.

Python is pinned to 3.12.16 with setup-python under
`/usr/local/lib/pilot-python`, an existing production read-only system bind.
The interpreter and eight direct/transitive dependency versions are fixed in
`qualify_python.sh`, preserving the Python 3.12 AST inventory and parser baseline.
After apt finishes, the cache is root-owned and not group/other writable, and
`/usr/bin/python3` resolves to that exact runtime. No `/opt` mount is added.
The enforcement runner retains complete unittest discovery and exit semantics,
prints failures immediately, and emits a traceback every 120 seconds inside a
long-running test so blocked subprocess calls are diagnosable.

Standalone `--install` retains distro Python and bubblewrap and the same mandatory
preflights. `--local` remains offline. Hosted Actions requires PILOT_CI_PYTHON;
only that explicit setup-python path (or GITHUB_ACTIONS=true) selects hosted
runtime installation. A hosted run missing its pin fails closed. Standalone
Ubuntu 24.04 must itself permit both namespace levels to qualify.

The Python shared library is registered with ldconfig after ownership is locked.
The existing production `/etc/ld.so.cache` bind resolves it without inheriting
setup-python's LD_LIBRARY_PATH; a cleared-environment import probe is mandatory.
Nested provisioning invokes the assembled wrapper, so a source checkout below
`/tmp` remains valid after the private tmpfs hides the original source path.
The pilot-flow fixture rewrites the actual heavy.sh root assignment and gives
its private lock acquisition a two-second deadline; it never waits on host locks.

### Merge queue (owner decision 61, 2026-11-28)

The repository moved to `KhalidWorks/Autopilot-tooling` (GitHub redirects the old
`Khalid9814/baloot-pilot-tooling` URLs). The ruleset `main-up-to-date` now enables a merge queue in place of strict
up-to-date checks. `pilot-qualification.yml` also runs on `merge_group` (`checks_requested`):
- **Shards and aggregator:** the four shards and the required aggregator `Pilot selftest and E2E` run on the merge
  group commit, with `merge_group.base_sha` as the trusted base.
- **No secret:** `publish-gate` never runs for `merge_group`, so a merge-group run holds no secret.
- **Concurrency:** the per-shard concurrency group falls back to `github.ref`, which is unique per merge group.
- **App installation:** the `pilot-gate` App (`baloot-pilot-gate-khalid`) is installed on the KhalidWorks
  organization for selected repositories, and `publish-gate` has published `pilot-gate` here since the move.
- **Live ruleset:** `main-up-to-date` is the only ruleset. It has deletion and non-fast-forward protection, the
  required check `Pilot selftest and E2E` with strict up-to-date off, and the merge queue (squash, all-green
  grouping, up to 3 entries built, 90-minute check timeout). It does not require `pilot-gate`, approvals,
  resolved conversations or linear history; the supervisor gate checks those before queueing.

### `pilot-gate` status and the `main` ruleset (owner decision F-1, 2026-11-17)

Historical: the ruleset described in this paragraph was replaced. The live ruleset is described in "Merge queue"
above. The publisher design below still applies.

The `main` ruleset (no bypass) requires a pull request with 0 approvals, the commit status `pilot-gate` published
only by the dedicated GitHub App (strict up-to-date off), resolved conversations and linear history, and blocks
force pushes and deletion. `pilot-gate` is qualification evidence only; the supervisor gate is unchanged (Codex and
Sonnet clean on the same head, threads resolved, mergeable, `PUT /merge` with `sha=`).

Hosted pilot-qualification runs on `pull_request_target` for PRs into main, so the definition comes from main and
a pull request cannot edit the publisher. The App secret and client id live in the `pilot-gate` environment, whose
deployment-branch policy admits only main, so a workflow loaded from another base branch cannot read them. The
qualification job runs same-repository PRs only and must never gain a cache or artifact that a later job consumes.
It publishes success/failure from `needs.qualification.result` in a separate
`publish-gate` job on a fresh runner that never runs candidate code; only that job references the App secret and
mints the token (`actions/create-github-app-token` v3.3.0, `permission-statuses: write`, variable
`PILOT_GATE_CLIENT_ID`, secret `PILOT_GATE_PRIVATE_KEY`). The qualification job holds a never-cancelled
concurrency group per PR (owner decision 2026-11-20), so different PRs qualify in parallel; within one PR GitHub keeps
one pending job, so a third queued run for the same PR displaces the older pending one, which then publishes `failure`
(cancelled): do not relabel a PR while its qualification is queued. `sup/ci/local_qual.sh <PR>` must run from a clean
checkout of current main (checked). It refuses a PR that is not open, ready and based on `main`, classifies the exact
`git diff --no-renames main..HEAD` (current main) of the checked-out head (renames count as delete plus add) and refuses any path
outside `sup/tests/` (excluding `runtime-entry-inventory.json`) and `docs/**/*.md` or any sealed member. It then
publishes pending, qualifies, re-reads the PR head, and publishes success/failure; a caught interruption, moved head or failed final
post leaves `error` (a signal is handled after the running step; SIGKILL can leave `pending`, which never satisfies
the ruleset). `sup/ci/gate_status.py` mints the App token with PyJWT
(scope checked and revoked after use, redirects refused; config `~/.config/pilot-gate/{client-id,key.pem}`, masked
from candidate tests by the isolation wrapper and not overridable from `local_qual.sh`, read
without following links, directory 0700, key 0600, owned by the user). Nothing secret is printed or written.

A push to a same-repository PR or applying the `pilot-qualification` label starts a hosted run, so write
permission and label permission are part of this trust boundary.
Activation order: first create the `pilot-gate` environment (deployment branches: selected, exactly `main`), put
`PILOT_GATE_PRIVATE_KEY` and `PILOT_GATE_CLIENT_ID` in it and delete both repository-level copies (a surviving
repository secret is readable by a workflow on any branch); then merge this tooling while `main` is unprotected; prove one
hosted and one local `pilot-gate` on exact test heads; create the ruleset with the App as the required status
source; read back the effective rules and test one SHA-bound merge. Until then, merges keep the current manual gate.
The hosted steps and `local_qual.sh` arrive in part 2 of this change.
