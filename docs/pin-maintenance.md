# Dependency-pin maintenance

`io.github.catalingb.filen` pins the two runtimes it downloads and runs them exactly as
pinned. This is the runbook for moving a pin safely. The `filen` CLI is a public
beta, so the pin moves deliberately rather than tracking `/releases/latest`.

## Why the pin is what it is

The plugin previously pinned **0.2.9** to dodge the 0.2.8 mount panic; that
history is kept in
[upstream-filen-rs-0.2.8-mount-panic.md](upstream-filen-rs-0.2.8-mount-panic.md).
The current pin is **0.3.1**, the current stable release, which includes:

- the fix for [filen-rs#20](https://github.com/FilenCloudDienste/filen-rs/issues/20):
  rclone RC credentials and the Filen API key no longer appear in process
  arguments;
- the single-`rclone rcd` mount (in-memory config, no `rclone.conf`);
- the 0.3 JSON contract: `list-recents` is an array of item objects, while
  `stat` and `stat /` keep the shapes the helper already parses.

`bin/setup` fetches the pinned tag directly
(`releases/download/${FILEN_VERSION}/…`) and verifies the download against a
**SHA-256 pinned in `bin/setup`** (`FILEN_CHECKSUM_*`, one per arch/libc). The
install fails closed: a mismatch — or a missing pin — refuses to install rather
than running unverified bytes. `OMARCHY_FILEN_SHA256` overrides the pin for an
out-of-band build.

## Where the pins live

| Pin | Value | Source of truth |
|---|---|---|
| `filen` version | `FILEN_VERSION="0.3.1"` | `bin/setup` |
| `filen` source repo | `FILEN_SOURCE_REPO="FilenCloudDienste/filen-rs"` | `bin/setup` (read only by the upstream-pin check) |
| rclone version | `RCLONE_VERSION="1.74.4"` | `bin/setup` |
| rclone checksums | `RCLONE_CHECKSUM_LINUX_AMD64` / `_ARM64` | `bin/setup` |
| `filen` checksums | `FILEN_CHECKSUM_{X86_64,AARCH64}_{GNU,MUSL}` | `bin/setup` (from the release asset `digest`) |

The docs mirrors are listed in [release.md](release.md#keeping-the-pins-consistent);
update them in the same change.

## Bumping `filen`

1. **Find the release.** On
   `github.com/FilenCloudDienste/filen-cli-releases/releases`, pick the target
   tag. Read the release notes for the fix or feature you need. If upstream
   marks a release as a pre-release, fetch the tag directly rather than relying
   on `/releases/latest`.
2. **Confirm the assets.** They are `filen-cli-<version>-<arch>-unknown-linux-<libc>`
   for x86_64/aarch64 × gnu/musl. A missing asset for a supported arch blocks
   the bump.
3. **Get the checksums.** Each release asset carries a `sha256:` digest, visible
   in the GitHub API:
   ```bash
   curl -fsSL \
     "https://api.github.com/repos/FilenCloudDienste/filen-cli-releases/releases/tags/<version>" \
     | python3 -c 'import json,sys; [print(a["name"], a.get("digest")) for a in json.load(sys.stdin)["assets"]]'
   ```
   Every supported asset (x86_64/aarch64 × gnu/musl) must have one.
4. **Edit `bin/setup`:** set `FILEN_VERSION="<version>"` and update the four
   `FILEN_CHECKSUM_*` constants to the matching `sha256:` digests. There is no
   runtime lookup: the install verifies against these pins and refuses to
   install on a mismatch or a missing pin.
5. **Update the docs mirrors** ([release.md](release.md#keeping-the-pins-consistent)).
6. **Run the automated suite:**
   ```bash
   python3 -m unittest discover -s tests
   python3 -m unittest discover -s tests/integration
   node tests/model.test.js
   ```
   Asset-name and version tests fail loudly if the pin is inconsistent.
7. **Live smoke mount** on a real box:
   ```bash
   bin/setup update          # re-download the pin and regenerate units
   bin/setup doctor          # must print 'ok filen <version> (installed)' and end 'healthy'
   # optional full pass:
   tests/e2e/live.sh
   ```
   Confirm `~/Filen` mounts and a file round-trips. This is the check CI cannot
   do.
8. **Check the CLI contract.** 0.3.x changed `list-recents` from
   `{"directories","files"}` to an array of item objects and moved the mount to
   one `rclone rcd`. The helper accepts both `list-recents` shapes, but a future
   major release may need parser changes; run `tests/e2e/live.sh` and confirm
   the panel still shows recents and quota.
9. **Commit** the `bin/setup` and docs changes together.

## Bumping rclone

rclone's version and checksums are **embedded** in `bin/setup` (copied from
filen-rs's own `managed.rs`), so a mismatch means the mount's rclone is
re-downloaded or rejected — neither is fatal, but the pre-seed silently stops
working.

The weekly upstream check does **not** compare against the newest rclone release:
it reads the rclone version the pinned `filen` vendors
(`FILEN_SOURCE_REPO` → `filen-sdk-rs/src/rclone/binary/managed.rs` at tag
`filen-cli@v$FILEN_VERSION`; older tags fall back to
`filen-rclone-wrapper/src/rclone_installation.rs`) and flags the pin only when it
disagrees with that. A newer rclone release on its own is not actionable —
rclone ships far more often than filen-rs, and the plugin only ever runs the
vendored build.

1. Check which rclone version the target `filen` release pins
   (`managed.rs` upstream; with `filen rclone-info` on the installed binary as a
   cross-check). The plugin must pre-seed the **same** version, or `filen`
   ignores the seed and downloads its own.
2. Fetch the published `rclone-v<version>-linux-{amd64,arm64}.zip.sha256`.
3. Update `RCLONE_VERSION`, `RCLONE_CHECKSUM_LINUX_AMD64`, and
   `RCLONE_CHECKSUM_LINUX_ARM64` in `bin/setup`.
4. Repeat steps 5–9 from the `filen` bump.

## How `setup doctor` reports health

`bin/setup doctor` is the single health read-out and exits non-zero when
unhealthy, so it can gate scripts:

```
ok      filen 0.3.1 (installed)        # installed marker matches the pin
stale   filen pinned 0.3.1, installed 0.2.9   # marker disagrees → run 'setup update'
missing filen binary at …/bin/filen (run 'setup install')
ok      rclone seed rclone-v1.74.4-linux-amd64
missing rclone seed …                  # pre-seed absent → mount re-downloads
ok      unit omarchy-filen-mount.service
missing unit … (run 'setup install')
ok      credential present / missing credential (run 'setup provision')
mount   omarchy-filen-mount.service: active
doctor: healthy                        # or 'doctor: unhealthy' (exit 1)
```

A `stale` line means the installed binary is older than the pin.
`bin/setup update` fixes it. `setup doctor` is the first command to run after
any bump and the acceptance check for this runbook.

## Rolling back

If a new pin misbehaves, revert `FILEN_VERSION` (and the docs) to the last known
good value, run `bin/setup update`, confirm `doctor: healthy`, and re-run the
live smoke mount. Record why in the changelog and link the upstream report.
Do not roll back below 0.3.0 on a multi-user machine: 0.2.x has the
rclone-argv exposure described in
[upstream-filen-rs-rclone-argv-secrets.md](upstream-filen-rs-rclone-argv-secrets.md).
