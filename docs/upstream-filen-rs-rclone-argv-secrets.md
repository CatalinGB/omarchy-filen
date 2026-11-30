# Upstream issue (filed, fixed) — `filen`/rclone expose secrets on the command line

**Status: filed as
[`FilenCloudDienste/filen-rs#20`](https://github.com/FilenCloudDienste/filen-rs/issues/20)
and fixed in 0.3.0** (commit
[`c8bc9fb`](https://github.com/FilenCloudDienste/filen-rs/commit/c8bc9fb2969314930cb629aeb3b87b562414439f),
first shipped in 0.3.0/0.3.1). This document is kept as the historical evidence
for the 0.2.x releases; the plugin now pins 0.3.1, which uses a single
`rclone rcd` with an in-memory config and an htpasswd file instead of argv
secrets. No credentials or account data are included.

Source reviewed: [`FilenCloudDienste/filen-rs`](https://github.com/FilenCloudDienste/filen-rs),
`filen-rclone-wrapper/src/rclone_installation.rs` at tag `filen-cli@v0.2.9`
(the then-pinned build). Line numbers are from that tag.

---

## Title

`filen mount` passes the rclone RC password (and the Filen API key) as process
arguments, readable by other local users via `/proc/<pid>/cmdline`

## Environment

| | |
|---|---|
| `filen` version | `0.2.9` (also present in `0.2.8`) |
| OS | Omarchy (Arch-based), Linux 6.x, x86_64, glibc |
| Invocation | non-interactive, inside a systemd **user** unit |
| `/proc` | default mount options — **no `hidepid`** |

## Summary

Two command lines carry secrets:

1. **rclone RC password (mount lifetime).** `execute_in_background` passes the
   randomly generated RC password as `--rc-pass <password>` and the RC endpoint
   as `--rc-addr 127.0.0.1:<port>`
   (`rclone_installation.rs:108-113`). The `rclone` child runs for the whole
   mount. On a host where `/proc/<pid>/cmdline` is world-readable, any other
   local user can read the password and the port and then authenticate to the
   RC API (bound to loopback) to list or copy the mounted account's files. The
   debug log even acknowledges the sensitivity — it prints `--rc-pass (omitted)`
   — but the real argv still contains it.

2. **Filen API key (brief).** `obscure_password_for_rclone`
   (`rclone_installation.rs:341-350`) runs `rclone obscure <api_key>`, so the
   account's API key appears in that child's argv until it exits.

## Reproduction

While a `filen` mount is running:

```bash
pid=$(pgrep -f 'rclone.*--rc-pass' | head -1)
cat /proc/$pid/cmdline | tr '\0' ' '
# ... --rc --rc-user filen-rclone-wrapper --rc-pass <40-hex> --rc-addr 127.0.0.1:<port> ...
```

The file is mode `-r--r--r--` (world-readable) on a default `/proc`.

## Expected

Secrets should not be passed as arguments. Options:

- The RC password and user via the environment (`RCLONE_RC_PASS`,
  `RCLONE_RC_USER`) or a config file, not `--rc-*` flags. (`/proc/<pid>/environ`
  is owner-only, unlike `cmdline`.)
- `rclone obscure` reading the password from **stdin** instead of an argument.

## Actual

`--rc-pass <secret>` and `obscure <api_key>` appear in world-readable process
arguments.

## Impact

On a single-user desktop the exposure is within the same trust boundary the
user already holds (they can read the mount directly). On a machine with more
than one local user — or any process running as another user — it is a
confidentiality/integrity escalation: the RC password grants access to the
mounted Filen files for the life of the mount.

## Resolution

The plugin could not change the `filen`→`rclone` command line itself, so it
documented the risk and waited for an upstream fix. That fix is now in the
pinned **0.3.1**: rclone starts as one `rcd` whose argv carries only an htpasswd
**path** (the file holds a SHA-1, mode 0600), the account config is created over
the authenticated RC API and kept in memory, `RCLONE_*` variables are stripped
from the child environment, and `rclone obscure` reads the password from stdin.
See [SECURITY.md](../SECURITY.md) for the current model; rolling back below
0.3.0 reintroduces the exposure on multi-user machines.
