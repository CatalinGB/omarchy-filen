# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to
[Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.2.13] - 2026-12-05

### Security

- Cleanup no longer detaches a mount from an unverified pre-0.2.12 record.
  State written before the mount-ID/PID proof has no identity this release can
  trust, so it is discarded and any mount at the recorded target is left alone.
  A stale mount from 0.2.11 therefore needs a manual unmount. New records still
  require the exact mount ID and device before cleanup detaches anything.

## [0.2.12] - 2026-12-05

### Security

- Mount ownership is now proven before a mount is recorded. `mount-run` refuses
  to start when the target is already a mount point, records the service PID,
  its start time and the covering mount ID, and `record-mount` accepts the
  mount only when its mount ID is new, it is in the service process's mount
  namespace, and a descendant of that process serves the exact `/dev/fuse`
  connection. Cleanup detaches only that mount ID and device. Device-only state
  written by 0.2.11 and earlier is still accepted for the upgrade path.
- The mount unit clears stale recorded state in `ExecStartPre` before the new
  state is written, so the post-start hook can never read the previous run's
  identity.
- `provision` and `uninstall` now share a per-user lock around the fixed
  provisioning directory. A second operation fails instead of logging out or
  deleting a live sign-in, or treating it as an abandoned retry target.

## [0.2.11] - 2026-12-05

### Fixed

- `record-mount` now waits briefly for `mount-run` to write the mount state
  before concluding there is nothing to record. ExecStartPost can start a few
  milliseconds first; in 0.2.10 that left the recorded device empty and made
  cleanup correctly refuse to detach a stale mount instead of identifying it.

## [0.2.10] - 2026-12-05

### Security

- Provisioning now uses a fixed, private config directory and retains it when
  the temporary CLI keyring login cannot be removed. That case fails
  provisioning, prints the exact retry command, and the next `setup provision`
  retries the logout before prompting for a new login. A failed sign-in,
  encryption or logout can no longer silently leave a plaintext login in the
  passwordless keyring.
- Mount cleanup records the exact target and the kernel `major:minor` device of
  the mount at startup. The stop hook, pre-start cleanup and uninstall detach
  only that recorded mount instance; a changed settings path or a different
  mount at the old target is left alone.

## [0.2.9] - 2026-12-05

### Fixed

- The mount's pre-start cleanup now uses the same ownership check as the
  stop hook and uninstall. In 0.2.8 that one call site still detached whatever
  was at the mount folder, so a dead mount left there by another application
  was removed before Filen started. The regression test for this now counts the
  unmount call sites in `bin/setup`; the earlier version of that test matched
  only the wording of two of the three sites and passed against 0.2.8.

## [0.2.8] - 2026-12-05

### Security

- Provisioning removes the temporary CLI keyring login on **every** exit path,
  including a failed sign-in, a failed encryption and a failed logout. Cleanup
  now runs from the exit trap using script-level state, so a failed provision
  can no longer leave a plaintext login in the keyring.
- A recent-file click only opens a path that resolves inside a nonempty mount
  root. Drive paths containing `..`, an empty segment, a backslash, a NUL or a
  leading drive letter are refused, so a crafted recent-file entry cannot send
  the file manager to unrelated local content.
- The Filen and rclone downloads now have a connection timeout, a total
  transfer deadline and a byte ceiling that is enforced before the checksum
  is checked, so a stalled or oversized response cannot park setup or fill the
  disk.
- The mount is only detached when it is the plugin's own rclone mount. Cleanup
  and uninstall verify the filesystem type and source first, so a failed start
  or a changed mount folder cannot detach another application's mount.

## [0.2.7] - 2026-12-04

### Security

- `setup provision` now removes the temporary login that the CLI's “Keep me
  logged in?” prompt may store in the system keyring. `filen` 0.3.x scopes that
  entry to the throwaway `--config-dir`; without cleanup a plaintext keyring
  copy survived after the encrypted systemd credential was stored. The entry is
  deleted with `filen logout --yes` after the auth config has been encrypted.

## [0.2.6] - 2026-12-04

### Changed

- Qualified the remaining `Color.*` references in `BarWidget.qml`, `Panel.qml`
  and `SettingsWindow.qml` as `Commons.Color.*`, so Qt 6.12/Omarchy 4.5+ cannot
  shadow them with its own `QtQuick.Color` type. This clears the marketplace's
  informational `qt612-unqualified-color` compatibility warning.

### Fixed

- The rclone pre-seed now unpacks the downloaded zip with `bsdtar` after the
  pinned SHA-256 check instead of passing it to Python. The marketplace static
  baseline reads the old path as download-and-execute (`curl-pipe-shell`); this
  keeps the same checksum-bound result without that pattern.

## [0.2.5] - 2026-11-30

### Changed

- Pin `filen` **0.3.1** (from 0.2.9) and its vendored rclone **1.74.4** (from
  1.74.2). 0.3.1 is the current stable release and the first line with the
  single-`rclone rcd` mount, the 0.3 JSON contract, and the upstream
  rclone-argv fix.
- The mount unit now allows `filen`'s 30-second upload drain before systemd
  escalates (`TimeoutStopSec=45`).

### Fixed

- The status fragment producer accepts the 0.3.x `list-recents` array (filtering
  directory entries and using each item's absolute `path`) as well as the legacy
  0.2.x `{"directories","files"}` object. This keeps upgrades and rollbacks
  working.
- The weekly upstream-pin check reads the vendored rclone version from
  `filen-sdk-rs/src/rclone/binary/managed.rs` in 0.3.x, with a fallback to the
  old wrapper path.
- `setup mount-run` recreates the mount folder before starting `filen`. The
  live E2E found that `uninstall` removes an empty mount folder and the
  subsequent reinstall then failed with `the mount point is not a usable
  directory ... (missing)`.
- The live E2E now enables and starts the mount unit when a credential is
  already present instead of skipping straight to a wait that could never
  succeed.

### Security

- `filen` 0.3.1 includes the fix for
  [filen-rs#20](https://github.com/FilenCloudDienste/filen-rs/issues/20): rclone
  RC credentials and the Filen API key are no longer passed in process
  arguments. 0.2.9 (the previous pin) was affected. [SECURITY.md](SECURITY.md)
  and [the historical write-up](docs/upstream-filen-rs-rclone-argv-secrets.md)
  are updated.

## [0.2.4] - 2026-10-09

### Security

- Document the upstream `filen`/`rclone` command-line exposure: the pinned
  `filen` 0.2.9 runs rclone with the RC password as `--rc-pass` (and the Filen
  API key as an `obscure` argument), which other local users can read from a
  world-readable `/proc/<pid>/cmdline`. This is a `filen-rs` defect, not the
  plugin's; it is documented in [SECURITY.md](SECURITY.md) with the `hidepid=2`
  mitigation and a draft report
  ([docs/upstream-filen-rs-rclone-argv-secrets.md](docs/upstream-filen-rs-rclone-argv-secrets.md)).

### Fixed

- `bin/setup` now quotes `$` in unit `ExecStart` arguments (`$$`), so systemd
  cannot expand a variable out of a path.

## [0.2.3] - 2026-10-09

### Security

- `setup install` now verifies the downloaded `filen` binary against SHA-256
  checksums pinned in `bin/setup` (`FILEN_CHECKSUM_*`) and **fails closed**: a
  checksum lookup that returned nothing used to warn and install unverified
  bytes, and the digest was fetched over HTTP at install time. The release
  `digest` is now embedded per arch/libc (verified with
  `bin/setup filen-checksum`), and `OMARCHY_FILEN_SHA256` still overrides it for
  an out-of-band build.

### Fixed

- The `CI` workflow's `shellcheck` step no longer fails on `FILEN_SOURCE_REPO`,
  which is read only by the upstream-pin workflow.

## [0.2.2] - 2026-10-09

### Fixed

- Recent files opened in Nautilus at their **Filen-drive** path (e.g.
  `/a/one.txt`) instead of the mounted local path under the configured mount
  folder. The panel now joins the drive path with `mountPath` before opening it
  (`Model.localFilePath`).
- The weekly upstream-pin check no longer flags the `rclone` pin when it matches
  the version the pinned `filen` vendors. It now reads that version from
  `FILEN_SOURCE_REPO` (`FilenCloudDienste/filen-rs`,
  `filen-rclone-wrapper/src/rclone_installation.rs`) at the `filen-cli@vX.Y.Z`
  tag instead of comparing against the newest rclone release, which ships far
  more often than `filen-rs` and is never what the plugin runs.

## [0.2.1] - 2026-10-09

### Added

- [`docs/testing-standard.md`](docs/testing-standard.md) — the "prove a test
  fails against broken code" rule the suites follow.
- ADRs [0006](docs/adr/0006-settings-window.md) (separate settings window) and
  [0007](docs/adr/0007-namespaced-id.md) (the namespaced plugin id).
- A tag-triggered **draft** release workflow, and an agent skill under
  [`skills/`](skills/io.github.catalingb.filen/SKILL.md) documenting the plugin's
  IPC surface.

### Changed

- Dependabot is monthly and grouped (minor/patch together, majors alone); CI
  jobs gained a timeout and current action versions.
- The repository preview (`preview.png`) is now a real screenshot of the panel.

### Fixed

- A successful status refresh now stamps `checkedAt` to the current time; it was
  only carried forward from the previous fragment, so the panel treated freshly
  fetched quota and recent files as permanently stale.

## [0.2.0] - 2026-10-04

### Added

- A cogwheel in the panel opens a separate **Settings** window — storage /
  refresh / panel options, mount-at-login, and **Reset to defaults** — dismissed
  by Esc, a click outside, or its close button.

- `setup doctor` — reports pinned vs installed `filen`, the rclone seed, the unit
  files, the credential, and the mount unit state; exits non-zero when unhealthy.
- A hermetic integration suite (`tests/integration/`) covering
  `install → mount-run → export-fragment → status → uninstall` with fake tooling,
  plus a "no plaintext credential" canary test.
- A live end-to-end script (`tests/e2e/live.sh`) that automates the deterministic
  parts of the verification checklist and prompts once for sign-in.
- CI now runs the integration suite, shellcheck, and qmllint/qmlformat where
  available.
- Docs: [supported environments](docs/supported-environments.md), a
  [troubleshooting](docs/troubleshooting.md) state → cause → action matrix with
  known limitations, [pin maintenance](docs/pin-maintenance.md),
  [release runbook](docs/release.md), and a
  [draft upstream issue](docs/upstream-filen-rs-0.2.8-mount-panic.md) for the
  0.2.8 mount panic; `verification.md` is rewritten as the live E2E checklist.
- Provisioning runs a post-start mount smoke check and reports an actionable
  failure instead of raw systemd internals.
- The panel's Settings section is now editable: mount folder, cache limit,
  refresh cadences, the bar label, and a new **Show recent files** toggle
  (`showRecents`). Changes write the plugin's own `shell.json` entry and take
  effect immediately.
- [docs/architecture.md](docs/architecture.md) Mermaid diagrams (component and
  provisioning), a [CONTRIBUTING.md](CONTRIBUTING.md), and a
  [VM testing](docs/vm-testing.md) guide with
  [`scripts/omarchy-filen-vm.sh`](scripts/omarchy-filen-vm.sh) for running the
  live E2E on a fresh QEMU/KVM Omarchy.
- CI reports `bin/status` line coverage (~93%); Dependabot and a weekly
  upstream-pin check keep tracked dependencies current.

### Changed

- Renamed the plugin id from `filen.storage` to `io.github.catalingb.filen`,
  matching the Omarchy marketplace's namespaced, globally-unique id rule.
  Existing installs must be removed and re-added (see the README); the encrypted
  credential is reused.
- Pin `filen` **0.2.9** (a pre-release); 0.2.8 panics on mount.
- Generated units no longer declare `RuntimeDirectory=`; `ExecStartPre` creates
  the tmpfs config dir instead, avoiding the systemd credential
  `File exists` collision (ADR-0005).

### Removed

- The raw systemd unit state (`active`/`inactive`) from the panel — both the
  hero suffix and the `Unit` row. It is systemd jargon that duplicates the
  derived **Status**; the state stays in the status contract for diagnostics.

### Fixed

- The bar widget reserves width for its optional text label, so enabling
  **Show text in bar** no longer overlaps the neighbouring widget.
- Bound mount restarts with `StartLimitIntervalSec`/`StartLimitBurst`, so a
  failing mount lands in `failed` instead of storming the user manager.
- The status helper distinguishes a rejected credential (`needs-auth`) from
  offline (`quotaKnown:false`, stale `checkedAt`) and always emits one valid JSON
  object on malformed input.
- Uninstall lazily detaches a stale FUSE mount that `mountpoint` cannot see.

## [0.1.0] - 2026-10-04

### Added

- An Omarchy shell plugin (`filen.storage`) with a bar widget and panel for
  Filen mount status, storage quota, and recent files.
- Two-step panel setup: **Install Filen** (pinned `filen` binary, rclone, and
  systemd units) then **Set up Filen** (sign in and store the credential).
- A systemd-supervised FUSE mount (`omarchy-filen-mount.service`) plus a credentialed
  `filen-status.{timer,service}` producer; the panel stays credential-free.
- A machine-bound **systemd credential** at
  `~/.config/credstore.encrypted/filen-auth`; plaintext is shredded and keys
  never persist outside tmpfs.
- Mount / Unmount and Mount-at-login controls, and recent files that open in
  Nautilus.
- Live **Mount folder** and **Cache size limit** settings, written to
  `~/.config/omarchy-filen/settings.conf` and applied by restarting the mount.
- `bin/setup` (`install`, `provision`, `update`, `uninstall`) and the
  credential-free `bin/status` helper.
- Docs: the [status contract](docs/status-contract.md),
  [prerequisites](docs/prerequisites.md), and [security model](SECURITY.md).

### Fixed

- Setup now describes the real two-step Install → Set up flow, and states that
  the drive mounts at login after Set up.
- Install instructions point at the canonical repository
  (`https://github.com/CatalinGB/omarchy-filen.git`).
