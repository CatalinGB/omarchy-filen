#!/usr/bin/env python3
"""Tests for bin/setup.

Written with unittest (stdlib) so the suite runs without extra dependencies;
pytest collects unittest.TestCase classes unchanged.
"""

import fcntl
import json
import os
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
SETUP = REPO / "bin" / "setup"
MARKER = "# Managed by the io.github.catalingb.filen Omarchy plugin; do not edit."
FILEN_VERSION = "0.3.1"
RCLONE_VERSION = "1.74.4"

FAKE_FILEN = """#!/usr/bin/env bash
case "$*" in
  *"stat /a/one.txt")
    echo '{"name":"one.txt","type":"file","size":10,"modified":"2026-01-02T03:04:05Z","created":null,"uuid":"u1"}' ;;
  *"stat /a/two.txt")
    echo '{"name":"two.txt","type":"file","size":20,"modified":1700000000,"created":null,"uuid":"u2"}' ;;
  *"list-recents")
    echo '[{"name":"a","type":"directory","path":"/a","created":null,"favorited":false,"uuid":"d1"},{"name":"one.txt","type":"file","path":"/a/one.txt","size":10,"modified":"2026-01-02T03:04:05Z","created":null,"favorited":false,"uuid":"u1"},{"name":"two.txt","type":"file","path":"/a/two.txt","size":20,"modified":1700000000,"created":null,"favorited":false,"uuid":"u2"}]' ;;
  *"stat /")
    echo '{"type":"drive","usedStorage":1000,"totalStorage":4000,"files":3,"directories":1}' ;;
  *)
    echo "unexpected: $*" >&2; exit 1 ;;
esac
"""

# 0.2.x emitted a {"directories","files"} object; the helper still accepts it
# during an in-flight upgrade or a rollback.
FAKE_FILEN_LEGACY_RECENTS = """#!/usr/bin/env bash
case "$*" in
  *"stat /a/one.txt")
    echo '{"name":"one.txt","type":"file","size":10,"modified":"2026-01-02T03:04:05Z","created":null,"uuid":"u1"}' ;;
  *"stat /a/two.txt")
    echo '{"name":"two.txt","type":"file","size":20,"modified":1700000000,"created":null,"uuid":"u2"}' ;;
  *"list-recents")
    echo '{"directories":["/a"],"files":["/a/one.txt","/a/two.txt"]}' ;;
  *"stat /")
    echo '{"type":"drive","usedStorage":1000,"totalStorage":4000,"files":3,"directories":1}' ;;
  *)
    echo "unexpected: $*" >&2; exit 1 ;;
esac
"""

# Stands in for `filen export-auth-config` during provisioning: it writes the
# plaintext auth config into --config-dir, varying it by FAKE_PLAINTEXT so a
# re-provision can be told apart.
FAKE_PROVISION_FILEN = """#!/usr/bin/env bash
config=""; prev=""
for arg in "$@"; do
  [[ "$prev" == "--config-dir" ]] && config="$arg"
  prev="$arg"
done
case "$*" in
  *export-auth-config)
    [[ -z "${FAKE_EXPORT_FAILS:-}" ]] || exit 1
    mkdir -p "$config"
    printf '%s\\n' "${FAKE_PLAINTEXT:-secret}" > "$config/filen-cli-auth-config.txt"
    exit 0 ;;
  *logout)
    [[ -z "${FAKE_LOGOUT_FAILS:-}" ]] || exit 1
    [[ -z "${FAKE_LOGOUT_MARKER:-}" ]] || : > "$FAKE_LOGOUT_MARKER"
    exit 0 ;;
esac
exit 0
"""


def write_exec(path, body):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
    path.chmod(0o755)
    return path


FAKE_FINDMNT = """#!/usr/bin/env bash
case "$*" in
  *"ID,FSTYPE,SOURCE,MAJ:MIN"*) printf '%s\\n' "${FAKE_FINDMNT_LINE:-}" ;;
  *"-o ID"*) printf '%s\\n' "${FAKE_FINDMNT_ID:-60}" ;;
  *) exit 1 ;;
esac
"""


def install_fake_findmnt(harness, line="", mount_id="60"):
    write_exec(harness.fake_bin / "findmnt", FAKE_FINDMNT)
    harness.env["FAKE_FINDMNT_LINE"] = line
    harness.env["FAKE_FINDMNT_ID"] = mount_id


def write_fake_proc(root, pid=4321, start=999, mount_id=358, device="0:132",
                    target="/mnt/filen", child=None, child_minor=None):
    """Build a /proc-shaped fixture for pid, mountinfo and a FUSE child.

    The main process gets a stat line with the requested start time and a
    mountinfo entry for the mount. The child, when given, holds /dev/fuse on fd
    3 with a fuse_connection equal to child_minor (defaulting to the mount's
    minor).
    """
    root = Path(root)
    proc = root / str(pid)
    (proc / "task" / str(pid)).mkdir(parents=True, exist_ok=True)
    after = ["S"] + ["0"] * 18 + [str(start)] + ["0"] * 30
    (proc / "stat").write_text(f"{pid} (setup) " + " ".join(after) + "\n",
                               encoding="utf-8")
    (proc / "mountinfo").write_text(
        f"{mount_id} 60 {device} / {target} rw,nosuid,nodev - fuse.rclone Filen rw\n",
        encoding="utf-8",
    )
    if child is not None:
        (proc / "task" / str(pid) / "children").write_text(f"{child}\n",
                                                            encoding="utf-8")
        cdir = root / str(child)
        (cdir / "fd").mkdir(parents=True, exist_ok=True)
        link = cdir / "fd" / "3"
        if link.is_symlink():
            link.unlink()
        os.symlink("/dev/fuse", link)
        (cdir / "fdinfo").mkdir(parents=True, exist_ok=True)
        minor = device.split(":")[1] if child_minor is None else child_minor
        (cdir / "fdinfo" / "3").write_text(
            "pos:\t0\nflags:\t02100002\nmnt_id:\t30\nino:\t87\n"
            f"fuse_connection:\t{minor}\n",
            encoding="utf-8",
        )
    return proc


def mount_state_fields(path):
    fields = {}
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        if "=" in line:
            key, value = line.split("=", 1)
            fields[key] = value
    return fields


class Harness:
    def __init__(self, root):
        self.tmp = Path(root)
        self.home = self.tmp / "home"
        self.config = self.tmp / "config"
        self.data = self.tmp / "data"
        self.runtime = self.tmp / "run"
        self.fake_bin = self.tmp / "fake-bin"
        for directory in (self.home, self.config, self.data, self.runtime, self.fake_bin):
            directory.mkdir(parents=True, exist_ok=True)

        self.exec_log = self.tmp / "exec.log"
        self.env = os.environ.copy()
        for key in list(self.env):
            if key.startswith("OMARCHY_FILEN_"):
                del self.env[key]
        self.env.update(
            {
                "HOME": str(self.home),
                "XDG_CONFIG_HOME": str(self.config),
                "XDG_DATA_HOME": str(self.data),
                "XDG_RUNTIME_DIR": str(self.runtime),
                "PATH": f"{self.fake_bin}{os.pathsep}{self.env.get('PATH', '')}",
                "OMARCHY_FILEN_MOUNT_ROOT": str(self.home / "Filen"),
                "OMARCHY_FILEN_CACHE_SIZE": "4G",
                "OMARCHY_FILEN_RECENTS": "2",
                "SYSTEMCTL_LOG": str(self.exec_log),
            }
        )
        self._install_fakes()

    @property
    def unit_dir(self):
        return self.config / "systemd" / "user"

    @property
    def data_dir(self):
        return self.data / "omarchy-filen"

    @property
    def filen_bin(self):
        return self.data_dir / "bin" / "filen"

    @property
    def credential(self):
        return self.config / "credstore.encrypted" / "filen-auth"

    @property
    def settings_file(self):
        return self.config / "omarchy-filen" / "settings.conf"

    @property
    def provision_dir(self):
        return self.data_dir / "provision"

    def _install_fakes(self):
        write_exec(
            self.fake_bin / "systemctl",
            "#!/usr/bin/env bash\n"
            'echo "systemctl $*" >> "$SYSTEMCTL_LOG"\n'
            'if [[ "$1" == "--user" && "$2" == "show" && "$3" == "-p" ]]; then\n'
            '  case "$4" in\n'
            '    ActiveState) echo "${FAKE_ACTIVESTATE:-}" ;;\n'
            '    Result) echo "${FAKE_RESULT:-}" ;;\n'
            '    ExecMainStatus) echo "${FAKE_EXECMAINSTATUS:-}" ;;\n'
            "  esac\n"
            "fi\n"
            "exit 0\n",
        )
        write_exec(
            self.fake_bin / "systemd-creds",
            "#!/usr/bin/env bash\n"
            'if [[ "$1" == "--version" ]]; then echo "systemd 261 (261.1)"; fi\n'
            'if [[ "$1" == "encrypt" ]]; then\n'
            '  src="${@: -2:1}"; dst="${@: -1}"\n'
            "  printf 'ENC:' > \"$dst\"\n"
            '  cat "$src" >> "$dst"\n'
            "fi\n"
            "exit 0\n",
        )
        write_exec(self.fake_bin / "fusermount3", "#!/usr/bin/env bash\nexit 0\n")
        write_exec(
            self.fake_bin / "mountpoint",
            '#!/usr/bin/env bash\nexit "${FAKE_MOUNTPOINT_RC:-1}"\n',
        )
        write_exec(
            self.fake_bin / "curl",
            '#!/usr/bin/env bash\necho "curl $*" >> "$SYSTEMCTL_LOG"\nexit 1\n',
        )

    def seed_binaries(self):
        target = self.run("rclone-target").stdout.strip()
        write_exec(self.filen_bin, "#!/usr/bin/env bash\nexit 0\n")
        write_exec(self.data_dir / "rclone" / target, "#!/usr/bin/env bash\nexit 0\n")
        (self.data_dir / "filen.version").write_text(
            FILEN_VERSION + "\n", encoding="utf-8"
        )

    def calls(self):
        if not self.exec_log.exists():
            return []
        return self.exec_log.read_text(encoding="utf-8").splitlines()

    def run(self, *args):
        return subprocess.run(
            [str(SETUP), *args],
            capture_output=True,
            text=True,
            env=self.env,
            stdin=subprocess.DEVNULL,
            timeout=30,
        )

    def run_tty(self, *args):
        """Run setup with a pseudo-terminal so the interactive guard passes.

        Returns (returncode, combined_output). All commands setup invokes are
        fakes on PATH, so nothing touches the real system.
        """
        import pty

        master, slave = pty.openpty()
        try:
            proc = subprocess.Popen(
                [str(SETUP), *args],
                stdin=slave,
                stdout=slave,
                stderr=slave,
                env=self.env,
                close_fds=True,
            )
            os.close(slave)
            chunks = []
            while True:
                try:
                    data = os.read(master, 4096)
                except OSError:
                    break
                if not data:
                    break
                chunks.append(data)
            proc.wait(timeout=30)
            return proc.returncode, b"".join(chunks).decode(errors="replace")
        finally:
            os.close(master)


class SetupTest(unittest.TestCase):
    def setUp(self):
        self._tempdir = tempfile.TemporaryDirectory()
        self.h = Harness(self._tempdir.name)

    def tearDown(self):
        self._tempdir.cleanup()

    # ----------------------------------------------------------- pure helpers

    def test_asset_name_gnu(self):
        result = self.h.run("asset-name", "x86_64", "gnu")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            result.stdout.strip(),
            f"filen-cli-{FILEN_VERSION}-x86_64-unknown-linux-gnu",
        )

    def test_asset_name_arm_musl(self):
        result = self.h.run("asset-name", "aarch64", "musl")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            result.stdout.strip(),
            f"filen-cli-{FILEN_VERSION}-aarch64-unknown-linux-musl",
        )

    def test_asset_name_rejects_unknown_architecture(self):
        result = self.h.run("asset-name", "sparc", "gnu")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("unsupported architecture", result.stderr)

    def test_rclone_target_arch_mapping(self):
        self.assertEqual(
            self.h.run("rclone-target", "x86_64").stdout.strip(),
            f"rclone-v{RCLONE_VERSION}-linux-amd64",
        )
        self.assertEqual(
            self.h.run("rclone-target", "aarch64").stdout.strip(),
            f"rclone-v{RCLONE_VERSION}-linux-arm64",
        )

    def test_filen_checksum_pins_each_platform(self):
        expected = {
            ("x86_64", "gnu"): "f2d1fc83b2c4fc3805528f5dec4d86faefb8b665c5e20d780ad6278a19e3de3f",
            ("x86_64", "musl"): "061f57c74fc64cf8075a49d84b10a6633369e36a8262eec49ad3b9f42084bb6c",
            ("aarch64", "gnu"): "a24acec9e94d7e11c72d46387192ac8de8c6e0c1ef8e9a891a24d55fa385d6ab",
            ("aarch64", "musl"): "a6064e3fc0f4e57bb0b437e125aa6c0a23aa6bdfc5d3bd19b560c9731ff5f5e8",
        }
        for (arch, libc), digest in expected.items():
            result = self.h.run("filen-checksum", arch, libc)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout.strip(), digest, f"{arch}/{libc}")

    def test_filen_checksum_rejects_unknown_platform(self):
        result = self.h.run("filen-checksum", "sparc", "gnu")
        self.assertNotEqual(result.returncode, 0)

    def test_filen_checksum_override_wins(self):
        env = dict(self.h.env)
        env["OMARCHY_FILEN_SHA256"] = "f" * 64
        result = subprocess.run(
            [str(SETUP), "filen-checksum", "x86_64", "gnu"],
            capture_output=True,
            text=True,
            env=env,
            stdin=subprocess.DEVNULL,
            timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "f" * 64)

    def test_marker_detection(self):
        managed = self.h.tmp / "managed.service"
        managed.write_text(MARKER + "\n[Service]\n", encoding="utf-8")
        foreign = self.h.tmp / "foreign.service"
        foreign.write_text("[Service]\n", encoding="utf-8")

        self.assertEqual(self.h.run("check-marker", str(managed)).returncode, 0)
        self.assertNotEqual(self.h.run("check-marker", str(foreign)).returncode, 0)
        self.assertNotEqual(
            self.h.run("check-marker", str(self.h.tmp / "absent.service")).returncode, 0
        )

    # ------------------------------------------------------------ unit render

    def test_mount_unit_render(self):
        result = self.h.run("render-unit", "filen-mount")
        self.assertEqual(result.returncode, 0, result.stderr)
        unit = result.stdout
        for token in (
            MARKER,
            "Type=simple",
            "After=graphical-session.target",
            "PartOf=graphical-session.target",
            "WantedBy=graphical-session.target",
            "Restart=on-failure",
            "KillMode=mixed",
            "KillSignal=SIGINT",
            "TimeoutStopSec=45",
            "ExecStopPost=",
            "LoadCredentialEncrypted=filen-auth",
            "ConditionPathExists=%E/credstore.encrypted/filen-auth",
            "mount-run --config-dir %t/filen --auth-config-path %d/filen-auth",
        ):
            self.assertIn(token, unit)
        # The rclone pre-seed happens inside the wrapper (filen-rs looks under
        # <config-dir>/rclone/); the unit only creates the tmpfs config dir.
        self.assertIn("ExecStartPre=/usr/bin/mkdir -p %t/filen", unit)
        self.assertNotIn("rclone-v", unit)
        # Do NOT reintroduce RuntimeDirectory: on systemd 261 it breaks
        # credential setup for a unit that also uses LoadCredentialEncrypted.
        self.assertNotIn("RuntimeDirectory=", unit)
        # The mount root and cache size are now live settings, not baked in.
        self.assertNotIn("--cache-size", unit)
        self.assertNotIn(str(self.h.home / "Filen"), unit)
        self.assertIn(str(SETUP), unit)

    # H01: no generated unit may combine RuntimeDirectory= with
    # LoadCredentialEncrypted=; on systemd 261 that fails credential setup
    # ("File exists"). See docs/adr/0005-mount-unit-credential-quirks.md.
    def test_no_unit_combines_runtime_directory_and_credential(self):
        for name in ("filen-mount", "filen-status.service", "filen-status.timer"):
            unit = self.h.run("render-unit", name).stdout
            self.assertFalse(
                "RuntimeDirectory=" in unit and "LoadCredentialEncrypted=" in unit,
                f"{name} combines RuntimeDirectory= with LoadCredentialEncrypted=",
            )

    # H02: bound the restart storm and the first mount attempt.
    def test_mount_unit_restart_bounds(self):
        unit = self.h.run("render-unit", "filen-mount").stdout
        self.assertIn("StartLimitIntervalSec=60", unit)
        self.assertIn("StartLimitBurst=5", unit)
        # TimeoutStartSec is inert under Type=simple; the StartLimit bound is
        # the real protection, so the unit must not imply a readiness bound.
        self.assertNotIn("TimeoutStartSec", unit)

    def test_status_unit_render(self):
        unit = self.h.run("render-unit", "filen-status.service").stdout
        self.assertIn(MARKER, unit)
        self.assertIn("Type=oneshot", unit)
        self.assertIn("LoadCredentialEncrypted=filen-auth", unit)
        self.assertIn("ConditionPathExists=%E/credstore.encrypted/filen-auth", unit)
        self.assertIn("export-fragment", unit)
        self.assertIn("--out %t/filen/api-status.json", unit)
        self.assertIn("ExecStartPre=/usr/bin/mkdir -p %t/filen", unit)
        # The mount unit owns RuntimeDirectory=filen; the oneshot must not
        # declare it or stopping it would delete the live mount's tmpfs.
        self.assertNotIn("RuntimeDirectory=", unit)

    def test_status_timer_render(self):
        unit = self.h.run("render-unit", "filen-status.timer").stdout
        self.assertIn(MARKER, unit)
        self.assertIn("OnUnitActiveSec=10min", unit)
        self.assertIn("Unit=filen-status.service", unit)
        self.assertIn("WantedBy=timers.target", unit)

    def test_status_timer_render_uses_api_refresh_min(self):
        self.h.run("settings", "API_REFRESH_MIN=30")

        unit = self.h.run("render-unit", "filen-status.timer").stdout

        self.assertIn("OnUnitActiveSec=30min", unit)
        self.assertNotIn("OnUnitActiveSec=10min", unit)

    def test_unknown_unit_is_rejected(self):
        self.assertNotEqual(self.h.run("render-unit", "definitely-not-a-unit").returncode, 0)

    # -------------------------------------------------------- mount smoke check

    def test_wait_mount_reports_mounted(self):
        self.h.env["FAKE_MOUNTPOINT_RC"] = "0"
        result = self.h.run("wait-mount", str(self.h.tmp / "mnt"), "2")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Mounted:", result.stdout)

    def test_wait_mount_times_out_actionably_and_bounded(self):
        self.h.env["FAKE_MOUNTPOINT_RC"] = "1"
        result = self.h.run("wait-mount", str(self.h.tmp / "mnt"), "1")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("did not come up", result.stderr)
        self.assertIn("journalctl --user -u omarchy-filen-mount.service", result.stderr)

    def test_wait_mount_gives_up_early_when_unit_failed(self):
        self.h.env["FAKE_MOUNTPOINT_RC"] = "1"
        self.h.env["FAKE_ACTIVESTATE"] = "failed"
        result = self.h.run("wait-mount", str(self.h.tmp / "mnt"), "30")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("did not come up", result.stderr)

    # ------------------------------------------------------------ mount ownership

    def test_cleanup_only_detaches_the_plugins_own_mount(self):
        unit = self.h.run("render-unit", "filen-mount").stdout
        self.assertIn("ExecStartPre=", unit)
        self.assertIn("cleanup-stale", unit)
        self.assertIn("ExecStartPost=", unit)
        self.assertIn("record-mount", unit)
        self.assertIn("ExecStopPost=", unit)
        setup_text = SETUP.read_text(encoding="utf-8")
        self.assertIn("detach_recorded_mount", setup_text)
        self.assertIn("mount_identity_matches", setup_text)
        self.assertIn("MOUNT_STATE", setup_text)
        # Every unmount goes through the recorded-identity guard: the only raw
        # fusermount left is the one inside detach_recorded_mount.
        unmounts = [line for line in setup_text.splitlines() if "fusermount3 -uz" in line]
        self.assertEqual(len(unmounts), 1, unmounts)
        self.assertIn('fusermount3 -uz "$MOUNT_STATE_TARGET"', unmounts[0])
        self.assertEqual(setup_text.count("detach_recorded_mount"), 5)

    def test_mount_run_refuses_a_preexisting_mountpoint(self):
        self.h.seed_binaries()
        self.h.env["FAKE_MOUNTPOINT_RC"] = "0"

        result = self.h.run(
            "mount-run",
            "--config-dir",
            str(self.h.runtime / "filen"),
            "--auth-config-path",
            str(self.h.tmp / "auth"),
        )

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("already a mount point", result.stderr)
        self.assertFalse((self.h.data_dir / "mount-state").exists())

    def test_record_mount_requires_the_service_process_tree_to_serve_the_mount(self):
        target = self.h.home / "Filen"
        state = self.h.data_dir / "mount-state"
        state.parent.mkdir(parents=True, exist_ok=True)
        proc = self.h.tmp / "proc"
        write_fake_proc(proc, target=str(target), child=4322)
        install_fake_findmnt(self.h, line="358 fuse.rclone Filen 0:132")
        self.h.env["OMARCHY_FILEN_PROC_ROOT"] = str(proc)
        self.h.env["OMARCHY_FILEN_RECORD_MOUNT_TRIES"] = "1"
        state.write_text(
            "version=2\n"
            f"target={target}\n"
            "instance=instance-1\n"
            "pid=4321\n"
            "pid_start=999\n"
            "base_id=60\n"
            "mount_id=\n"
            "device=\n",
            encoding="utf-8",
        )

        self.assertEqual(self.h.run("record-mount").returncode, 0)

        fields = mount_state_fields(state)
        self.assertEqual(fields["mount_id"], "358")
        self.assertEqual(fields["device"], "0:132")

        # A mount observed at the target, but served by a FUSE connection other
        # than the recorded device, is not this invocation's mount.
        write_fake_proc(proc, target=str(target), child=4322, child_minor="999")
        state.write_text(
            "version=2\n"
            f"target={target}\n"
            "instance=instance-2\n"
            "pid=4321\n"
            "pid_start=999\n"
            "base_id=60\n"
            "mount_id=\n"
            "device=\n",
            encoding="utf-8",
        )
        self.assertEqual(self.h.run("record-mount").returncode, 0)
        fields = mount_state_fields(state)
        self.assertEqual(fields["mount_id"], "")
        self.assertEqual(fields["device"], "")

        # A recycled PID (same number, different start time) is refused too.
        state.write_text(
            "version=2\n"
            f"target={target}\n"
            "instance=instance-3\n"
            "pid=4321\n"
            "pid_start=111\n"
            "base_id=60\n"
            "mount_id=\n"
            "device=\n",
            encoding="utf-8",
        )
        self.assertEqual(self.h.run("record-mount").returncode, 0)
        fields = mount_state_fields(state)
        self.assertEqual(fields["mount_id"], "")
        self.assertEqual(fields["device"], "")

    def test_record_mount_requires_the_mount_in_the_service_namespace(self):
        target = self.h.home / "Filen"
        state = self.h.data_dir / "mount-state"
        state.parent.mkdir(parents=True, exist_ok=True)
        proc = self.h.tmp / "proc"
        write_fake_proc(proc, target=str(target), child=4322)
        # The target appears in the namespace, but at a different mount ID than
        # the one findmnt reports. The device alone is not enough.
        (proc / "4321" / "mountinfo").write_text(
            f"399 60 0:132 / {target} rw - fuse.rclone Filen rw\n",
            encoding="utf-8",
        )
        install_fake_findmnt(
            self.h, line="358 fuse.rclone Filen 0:132"
        )
        self.h.env["OMARCHY_FILEN_PROC_ROOT"] = str(proc)
        self.h.env["OMARCHY_FILEN_RECORD_MOUNT_TRIES"] = "1"
        state.write_text(
            "version=2\n"
            f"target={target}\n"
            "instance=instance-1\n"
            "pid=4321\n"
            "pid_start=999\n"
            "base_id=60\n"
            "mount_id=\n"
            "device=\n",
            encoding="utf-8",
        )

        self.assertEqual(self.h.run("record-mount").returncode, 0)

        fields = mount_state_fields(state)
        self.assertEqual(fields["mount_id"], "")
        self.assertEqual(fields["device"], "")

    def test_cleanup_requires_both_mount_id_and_device(self):
        target = self.h.home / "Filen"
        state = self.h.data_dir / "mount-state"
        state.parent.mkdir(parents=True, exist_ok=True)
        log = self.h.tmp / "fusermount.log"
        write_exec(
            self.h.fake_bin / "fusermount3",
            '#!/usr/bin/env bash\nprintf "%s\\n" "$*" >> "$FUSERMOUNT_LOG"\n',
        )
        self.h.env["FUSERMOUNT_LOG"] = str(log)

        def write_state(mount_id, device):
            state.write_text(
                "version=2\n"
                f"target={target}\n"
                "instance=instance-1\n"
                "pid=4321\n"
                "pid_start=999\n"
                "base_id=60\n"
                f"mount_id={mount_id}\n"
                f"device={device}\n",
                encoding="utf-8",
            )

        # Matching mount ID and device: detach.
        install_fake_findmnt(self.h, line="358 fuse.rclone Filen 0:132")
        write_state("358", "0:132")
        self.assertEqual(self.h.run("cleanup").returncode, 0)
        self.assertIn(f"-uz {target}", log.read_text(encoding="utf-8"))
        self.assertFalse(state.exists())

        # Same device, different mount ID: leave it alone.
        log.unlink()
        write_state("359", "0:132")
        self.assertEqual(self.h.run("cleanup").returncode, 0)
        self.assertFalse(log.exists(), "a different mount instance must not be detached")
        self.assertFalse(state.exists())

        # Version 1 state has no verified mount identity, so it is discarded
        # without detaching even when its device matches.
        self.h.env["FAKE_MOUNTPOINT_RC"] = "0"
        state.write_text(f"{target}\ninstance-legacy\n0:132\n", encoding="utf-8")
        result = self.h.run("cleanup")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(log.exists(), "unverified legacy state must not detach")
        self.assertIn("unverified 0.2.11 mount state", result.stderr)
        self.assertFalse(state.exists())

    # -------------------------------------------------------------- settings

    def test_settings_round_trip_writes_marker_and_mode(self):
        root = self.h.tmp / "custom-root"
        result = self.h.run("settings", f"MOUNT_ROOT={root}", "CACHE_SIZE=2G")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(self.h.settings_file.exists())
        self.assertEqual(self.h.settings_file.stat().st_mode & 0o777, 0o600)
        text = self.h.settings_file.read_text(encoding="utf-8")
        self.assertIn(MARKER, text)
        self.assertIn(f'MOUNT_ROOT="{root}"', text)
        self.assertIn('CACHE_SIZE="2G"', text)

    def test_settings_refuses_foreign_settings_file(self):
        # A settings.conf without our marker is not ours to overwrite; the
        # write must refuse, exactly as write_unit does.
        self.h.settings_file.parent.mkdir(parents=True, exist_ok=True)
        original = 'MOUNT_ROOT="/somewhere"\n'
        self.h.settings_file.write_text(original, encoding="utf-8")

        result = self.h.run("settings", "CACHE_SIZE=2G")

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("refusing", result.stderr)
        self.assertEqual(self.h.settings_file.read_text(encoding="utf-8"), original)

    def test_settings_preserves_unspecified_keys(self):
        root = self.h.tmp / "root"
        self.h.run("settings", f"MOUNT_ROOT={root}", "CACHE_SIZE=2G")

        result = self.h.run("settings", "CACHE_SIZE=8G")

        self.assertEqual(result.returncode, 0, result.stderr)
        text = self.h.settings_file.read_text(encoding="utf-8")
        self.assertIn(f'MOUNT_ROOT="{root}"', text)
        self.assertIn('CACHE_SIZE="8G"', text)

    def test_settings_defaults_when_file_missing(self):
        result = self.h.run("settings")
        self.assertEqual(result.returncode, 0, result.stderr)
        text = self.h.settings_file.read_text(encoding="utf-8")
        self.assertIn(f'MOUNT_ROOT="{self.h.home / "Filen"}"', text)
        self.assertIn('CACHE_SIZE="4G"', text)
        self.assertIn('API_REFRESH_MIN="10"', text)

    def test_settings_accepts_api_refresh_min(self):
        result = self.h.run("settings", "API_REFRESH_MIN=30")

        self.assertEqual(result.returncode, 0, result.stderr)
        text = self.h.settings_file.read_text(encoding="utf-8")
        self.assertIn('API_REFRESH_MIN="30"', text)

    def test_settings_rejects_non_positive_api_refresh_min(self):
        for bad in ("0", "-5", "abc", ""):
            with self.subTest(value=bad):
                result = self.h.run("settings", f"API_REFRESH_MIN={bad}")
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("API_REFRESH_MIN", result.stderr)

    def test_settings_rejects_unknown_key(self):
        result = self.h.run("settings", "NOPE=1")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("unknown key", result.stderr)

    def test_refresh_timer_renders_and_applies(self):
        self.h.run("settings", "API_REFRESH_MIN=25")

        result = self.h.run("refresh-timer")

        self.assertEqual(result.returncode, 0, result.stderr)
        unit = (self.h.unit_dir / "filen-status.timer").read_text(encoding="utf-8")
        self.assertIn(MARKER, unit)
        self.assertIn("OnUnitActiveSec=25min", unit)
        calls = "\n".join(self.h.calls())
        self.assertIn("daemon-reload", calls)
        self.assertIn("restart filen-status.timer", calls)

    def test_mount_run_argument_construction(self):
        root = self.h.tmp / "mount-root"
        self.h.run("settings", f"MOUNT_ROOT={root}", "CACHE_SIZE=2G")

        result = self.h.run(
            "mount-run",
            "--print",
            "--config-dir",
            "/run/user/1000/filen",
            "--auth-config-path",
            "/run/creds/filen-auth",
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            result.stdout.splitlines(),
            [
                str(self.h.filen_bin),
                "--skip-update",
                "--config-dir",
                "/run/user/1000/filen",
                "--auth-config-path",
                "/run/creds/filen-auth",
                "mount",
                "--cache-size",
                "2G",
                str(root),
            ],
        )

    def test_mount_run_expands_leading_tilde(self):
        self.h.run("settings", "MOUNT_ROOT=~/Cloud", "CACHE_SIZE=4G")

        result = self.h.run(
            "mount-run",
            "--print",
            "--config-dir",
            "/tmp/cfg",
            "--auth-config-path",
            "/tmp/auth",
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines()[-1], str(self.h.home / "Cloud"))

    def test_mount_run_requires_config_dir_and_auth(self):
        result = self.h.run("mount-run", "--print", "--config-dir", "/tmp/cfg")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("--auth-config-path is required", result.stderr)

    # ---------------------------------------------------------------- install

    def test_install_is_idempotent(self):
        self.h.seed_binaries()

        first = self.h.run("install")
        self.assertEqual(first.returncode, 0, first.stderr)
        rendered = {path.name: path.read_text(encoding="utf-8") for path in self.h.unit_dir.iterdir()}
        self.assertEqual(
            set(rendered),
            {"omarchy-filen-mount.service", "filen-status.service", "filen-status.timer"},
        )
        for name, body in rendered.items():
            self.assertIn(MARKER, body, name)

        second = self.h.run("install")
        self.assertEqual(second.returncode, 0, second.stderr)
        again = {path.name: path.read_text(encoding="utf-8") for path in self.h.unit_dir.iterdir()}
        self.assertEqual(again, rendered)
        self.assertNotIn("curl", "\n".join(self.h.calls()))

    def test_install_refuses_foreign_unit(self):
        self.h.seed_binaries()
        self.h.unit_dir.mkdir(parents=True, exist_ok=True)
        foreign = self.h.unit_dir / "omarchy-filen-mount.service"
        original = "# someone else's unit\n[Service]\n"
        foreign.write_text(original, encoding="utf-8")

        result = self.h.run("install")

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("refusing", result.stderr)
        self.assertEqual(foreign.read_text(encoding="utf-8"), original)

    def test_install_skips_download_when_version_marker_matches(self):
        self.h.seed_binaries()

        result = self.h.run("install")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("curl", "\n".join(self.h.calls()))
        self.assertEqual(
            (self.h.data_dir / "filen.version").read_text(encoding="utf-8").strip(),
            FILEN_VERSION,
        )

    def test_install_redownloads_when_version_marker_differs(self):
        self.h.seed_binaries()
        (self.h.data_dir / "filen.version").write_text("0.2.0\n", encoding="utf-8")

        result = self.h.run("install")

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("curl", "\n".join(self.h.calls()))

    def test_install_writes_default_settings(self):
        self.h.seed_binaries()

        result = self.h.run("install")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(self.h.settings_file.exists())

    def test_update_dispatches_install(self):
        self.h.seed_binaries()

        result = self.h.run("update")

        self.assertEqual(result.returncode, 0, result.stderr)
        for name in ("omarchy-filen-mount.service", "filen-status.service", "filen-status.timer"):
            self.assertTrue((self.h.unit_dir / name).exists(), name)

    def test_repair_is_an_update_alias(self):
        self.h.seed_binaries()

        result = self.h.run("repair")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((self.h.unit_dir / "omarchy-filen-mount.service").exists())

    # -------------------------------------------------------------- uninstall

    def test_uninstall_keeps_credential_by_default(self):
        self.h.seed_binaries()
        self.h.run("install")
        self.h.credential.parent.mkdir(parents=True, exist_ok=True)
        self.h.credential.write_text("blob", encoding="utf-8")

        result = self.h.run("uninstall")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(list(self.h.unit_dir.iterdir()), [])
        self.assertTrue(self.h.credential.exists())

    def test_uninstall_purge_removes_credential(self):
        self.h.seed_binaries()
        self.h.run("install")
        self.h.credential.parent.mkdir(parents=True, exist_ok=True)
        self.h.credential.write_text("blob", encoding="utf-8")

        result = self.h.run("uninstall", "--purge")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(list(self.h.unit_dir.iterdir()), [])
        self.assertFalse(self.h.credential.exists())

    def test_uninstall_flag_keeps_credential_by_default(self):
        self.h.seed_binaries()
        self.h.run("install")
        self.h.credential.parent.mkdir(parents=True, exist_ok=True)
        self.h.credential.write_text("blob", encoding="utf-8")

        result = self.h.run("--uninstall")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(list(self.h.unit_dir.iterdir()), [])
        self.assertTrue(self.h.credential.exists())

    def test_uninstall_flag_with_purge_removes_credential(self):
        self.h.seed_binaries()
        self.h.run("install")
        self.h.credential.parent.mkdir(parents=True, exist_ok=True)
        self.h.credential.write_text("blob", encoding="utf-8")

        result = self.h.run("--uninstall", "--purge")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(list(self.h.unit_dir.iterdir()), [])
        self.assertFalse(self.h.credential.exists())

    def test_uninstall_refuses_to_drop_pending_keyring_retry(self):
        self.h.seed_binaries()
        write_exec(self.h.filen_bin, "#!/usr/bin/env bash\nexit 1\n")
        (self.h.provision_dir / "config").mkdir(parents=True, exist_ok=True)

        result = self.h.run("uninstall")

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("temporary CLI keyring login is still pending", result.stderr)
        self.assertTrue(self.h.provision_dir.exists(), "retry target is kept")
        self.assertTrue(self.h.data_dir.exists(), "plugin data is kept")

    def test_uninstall_refuses_foreign_unit(self):
        self.h.unit_dir.mkdir(parents=True, exist_ok=True)
        foreign = self.h.unit_dir / "omarchy-filen-mount.service"
        foreign.write_text("# someone else's unit\n", encoding="utf-8")

        result = self.h.run("uninstall")

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("refusing", result.stderr)
        self.assertTrue(foreign.exists())

    def test_uninstall_removes_plugin_data_and_settings(self):
        self.h.seed_binaries()
        self.h.run("install")
        self.assertTrue(self.h.data_dir.exists())
        self.assertTrue(self.h.settings_file.exists())

        result = self.h.run("uninstall")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(self.h.data_dir.exists())
        self.assertFalse((self.h.config / "omarchy-filen").exists())

    def test_uninstall_removes_empty_mount_folder_only(self):
        self.h.seed_binaries()
        self.h.run("install")
        mount = self.h.home / "Filen"
        mount.mkdir(parents=True, exist_ok=True)

        self.assertEqual(self.h.run("uninstall").returncode, 0)
        self.assertFalse(mount.exists())

        self.h.run("install")
        mount.mkdir(parents=True, exist_ok=True)
        (mount / "keep.txt").write_text("data", encoding="utf-8")

        self.assertEqual(self.h.run("uninstall").returncode, 0)
        self.assertTrue((mount / "keep.txt").exists())

    def test_uninstall_leaves_the_filen_cli_config_alone(self):
        self.h.seed_binaries()
        self.h.run("install")
        cli_config = self.h.config / "filen-cli" / "filen-cli-auth-config.txt"
        cli_config.parent.mkdir(parents=True, exist_ok=True)
        cli_config.write_text("secret", encoding="utf-8")

        self.assertEqual(self.h.run("uninstall").returncode, 0)
        self.assertTrue(cli_config.exists())

    # -------------------------------------------------------- check / provision

    def test_check_reports_prerequisites(self):
        result = self.h.run("check")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("ok      fuse3", result.stdout)
        self.assertIn("ok      python3", result.stdout)
        self.assertIn("systemd 261", result.stdout)

    # ------------------------------------------------------------------ doctor

    def test_doctor_reports_healthy_after_install(self):
        self.h.seed_binaries()
        self.h.run("install")
        self.h.credential.parent.mkdir(parents=True, exist_ok=True)
        self.h.credential.write_text("blob", encoding="utf-8")

        result = self.h.run("doctor")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("doctor: healthy", result.stdout)
        self.assertIn(f"ok      filen {FILEN_VERSION}", result.stdout)
        self.assertIn("ok      rclone seed", result.stdout)
        self.assertIn("ok      credential present", result.stdout)

    def test_doctor_reports_unhealthy_when_not_installed(self):
        result = self.h.run("doctor")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("doctor: unhealthy", result.stdout)
        self.assertIn("missing filen binary", result.stdout)

    def test_doctor_flags_stale_pin(self):
        self.h.seed_binaries()
        self.h.run("install")
        self.h.credential.parent.mkdir(parents=True, exist_ok=True)
        self.h.credential.write_text("blob", encoding="utf-8")
        (self.h.data_dir / "filen.version").write_text("0.2.0\n", encoding="utf-8")

        result = self.h.run("doctor")

        self.assertNotEqual(result.returncode, 0)
        self.assertIn(
            f"stale   filen pinned {FILEN_VERSION}, installed 0.2.0",
            result.stdout,
        )

    def test_doctor_reports_last_mount_result(self):
        self.h.seed_binaries()
        self.h.run("install")
        self.h.credential.parent.mkdir(parents=True, exist_ok=True)
        self.h.credential.write_text("blob", encoding="utf-8")
        self.h.env["FAKE_ACTIVESTATE"] = "active"
        self.h.env["FAKE_RESULT"] = "success"
        self.h.env["FAKE_EXECMAINSTATUS"] = "0"

        result = self.h.run("doctor")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Result=success ExecMainStatus=0", result.stdout)

    def test_doctor_reports_fragment_checked_at(self):
        self.h.seed_binaries()
        self.h.run("install")
        self.h.credential.parent.mkdir(parents=True, exist_ok=True)
        self.h.credential.write_text("blob", encoding="utf-8")
        self.h.env["FAKE_ACTIVESTATE"] = "active"
        fragment = self.h.runtime / "filen" / "api-status.json"
        fragment.parent.mkdir(parents=True, exist_ok=True)
        fragment.write_text(
            json.dumps({"ok": True, "checkedAt": 1700000000}), encoding="utf-8"
        )

        result = self.h.run("doctor")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("checkedAt=1700000000", result.stdout)

    def test_doctor_omits_refresh_line_without_fragment(self):
        self.h.seed_binaries()
        self.h.run("install")
        self.h.credential.parent.mkdir(parents=True, exist_ok=True)
        self.h.credential.write_text("blob", encoding="utf-8")
        self.h.env["FAKE_ACTIVESTATE"] = "active"

        result = self.h.run("doctor")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("checkedAt=", result.stdout)

    def test_provision_requires_a_terminal(self):
        self.h.seed_binaries()

        result = self.h.run("provision")

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("interactive", result.stderr)

    def test_provision_and_uninstall_share_one_lock(self):
        self.h.seed_binaries()
        write_exec(self.h.filen_bin, FAKE_PROVISION_FILEN)
        self.h.run("install")
        (self.h.provision_dir / "config").mkdir(parents=True, exist_ok=True)
        lock = self.h.runtime / "omarchy-filen-provision.lock"
        lock.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(lock, os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)

            rc, out = self.h.run_tty("provision")
            self.assertNotEqual(rc, 0)
            self.assertIn("already running", out)

            result = self.h.run("uninstall")
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("already running", result.stderr)
            self.assertTrue(self.h.data_dir.exists(), "locked uninstall must not remove data")
            self.assertTrue(self.h.provision_dir.exists(), "retry target is kept")
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)

        # The lock is advisory and released on exit, so the next operation works.
        self.h.env["FAKE_MOUNTPOINT_RC"] = "0"
        rc, out = self.h.run_tty("provision")
        self.assertEqual(rc, 0, out)

    # ------------------------------------------------------------- provision

    def test_provision_stores_credential_and_confirms_mount(self):
        self.h.seed_binaries()
        write_exec(self.h.filen_bin, FAKE_PROVISION_FILEN)
        self.h.env["FAKE_PLAINTEXT"] = "secret-one"
        self.h.env["FAKE_MOUNTPOINT_RC"] = "0"
        self.h.env["FAKE_LOGOUT_MARKER"] = str(self.h.tmp / "logout-called")

        rc, out = self.h.run_tty("provision")

        self.assertEqual(rc, 0, out)
        self.assertTrue(self.h.credential.exists())
        self.assertIn("secret-one", self.h.credential.read_text(encoding="utf-8"))
        self.assertIn("Mounted:", out)
        self.assertTrue(
            (self.h.tmp / "logout-called").exists(),
            "provisioning clears the temporary CLI keyring login",
        )

    def test_provision_failure_still_clears_temporary_keyring_login(self):
        self.h.seed_binaries()
        write_exec(self.h.filen_bin, FAKE_PROVISION_FILEN)
        self.h.env["FAKE_PLAINTEXT"] = "secret"
        self.h.env["FAKE_EXPORT_FAILS"] = "1"
        self.h.env["FAKE_LOGOUT_MARKER"] = str(self.h.tmp / "logout-called")

        rc, out = self.h.run_tty("provision")

        self.assertNotEqual(rc, 0)
        self.assertFalse(self.h.credential.exists())
        self.assertTrue(
            (self.h.tmp / "logout-called").exists(),
            "a failed provision still removes the temporary CLI keyring login",
        )

    def test_provision_logout_failure_is_reported_and_retained_for_retry(self):
        self.h.seed_binaries()
        write_exec(self.h.filen_bin, FAKE_PROVISION_FILEN)
        self.h.env["FAKE_PLAINTEXT"] = "secret-one"
        self.h.env["FAKE_MOUNTPOINT_RC"] = "0"
        self.h.env["FAKE_LOGOUT_FAILS"] = "1"

        rc, out = self.h.run_tty("provision")

        self.assertNotEqual(rc, 0)
        self.assertTrue(self.h.credential.exists())
        self.assertTrue(self.h.provision_dir.exists())
        # The encrypted credential is stored, but provisioning must not claim
        # success while the keyring login remains. The fixed config dir is kept
        # so the printed command and the next provision can retry the logout.
        self.assertIn("could not remove the temporary CLI login", out)
        self.assertIn("--config-dir", out)

        del self.h.env["FAKE_LOGOUT_FAILS"]
        self.h.env["FAKE_PLAINTEXT"] = "secret-two"
        rc, out = self.h.run_tty("provision")
        self.assertEqual(rc, 0, out)
        self.assertIn("secret-two", self.h.credential.read_text(encoding="utf-8"))
        self.assertFalse(self.h.provision_dir.exists())

    def test_provision_rerun_replaces_credential(self):
        self.h.seed_binaries()
        write_exec(self.h.filen_bin, FAKE_PROVISION_FILEN)
        self.h.env["FAKE_MOUNTPOINT_RC"] = "0"

        self.h.env["FAKE_PLAINTEXT"] = "secret-one"
        self.assertEqual(self.h.run_tty("provision")[0], 0)
        first = self.h.credential.read_text(encoding="utf-8")

        self.h.env["FAKE_PLAINTEXT"] = "secret-two"
        self.assertEqual(self.h.run_tty("provision")[0], 0)
        second = self.h.credential.read_text(encoding="utf-8")

        self.assertIn("secret-two", second)
        self.assertNotIn("secret-one", second)
        self.assertNotEqual(first, second)

    def test_provision_reports_smoke_check_failure(self):
        self.h.seed_binaries()
        write_exec(self.h.filen_bin, FAKE_PROVISION_FILEN)
        self.h.env["FAKE_PLAINTEXT"] = "secret"
        self.h.env["FAKE_MOUNTPOINT_RC"] = "1"
        self.h.env["FAKE_ACTIVESTATE"] = "failed"

        rc, out = self.h.run_tty("provision")

        self.assertNotEqual(rc, 0)
        # The smoke check's own actionable hint ...
        self.assertIn("did not come up", out)
        self.assertIn("journalctl --user -u omarchy-filen-mount.service", out)
        # ... and the explicit failure from provision, so the exit is not
        # incidental to `set -e`.
        self.assertIn("setup: error:", out)

    # -------------------------------------------------------- fragment producer

    def test_export_fragment_builds_contract(self):
        fake = write_exec(self.h.tmp / "filen-fake", FAKE_FILEN)
        out = self.h.runtime / "filen" / "api-status.json"

        result = self.h.run(
            "export-fragment",
            "--filen",
            str(fake),
            "--config-dir",
            str(self.h.runtime / "filen"),
            "--auth-config-path",
            str(self.h.tmp / "auth"),
            "--out",
            str(out),
            "--recents",
            "2",
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        fragment = json.loads(out.read_text(encoding="utf-8"))
        self.assertIs(fragment["ok"], True)
        self.assertIs(fragment["authenticated"], True)
        self.assertEqual(fragment["usedBytes"], 1000)
        self.assertEqual(fragment["quotaBytes"], 4000)
        self.assertIs(fragment["quotaKnown"], True)
        self.assertEqual(fragment["usagePercent"], 25.0)
        self.assertIsInstance(fragment["checkedAt"], int)
        self.assertEqual([item["name"] for item in fragment["files"]], ["one.txt", "two.txt"])
        self.assertEqual(fragment["files"][0]["folder"], "/a")
        self.assertEqual(fragment["files"][0]["modifiedTs"], 1767323045)
        self.assertEqual(fragment["files"][1]["sizeBytes"], 20)
        self.assertEqual(out.stat().st_mode & 0o777, 0o600)

    def test_export_fragment_accepts_legacy_recents_shape(self):
        fake = write_exec(self.h.tmp / "filen-legacy", FAKE_FILEN_LEGACY_RECENTS)
        out = self.h.runtime / "filen" / "api-status.json"

        result = self.h.run(
            "export-fragment",
            "--filen",
            str(fake),
            "--config-dir",
            str(self.h.runtime / "filen"),
            "--auth-config-path",
            str(self.h.tmp / "auth"),
            "--out",
            str(out),
            "--recents",
            "2",
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        fragment = json.loads(out.read_text(encoding="utf-8"))
        self.assertIs(fragment["ok"], True)
        self.assertEqual(
            [item["name"] for item in fragment["files"]],
            ["one.txt", "two.txt"],
        )

    def test_export_fragment_failure_writes_valid_json(self):
        fake = write_exec(
            self.h.tmp / "filen-fail",
            "#!/usr/bin/env bash\necho boom >&2\nexit 1\n",
        )
        out = self.h.tmp / "api-status.json"

        result = self.h.run(
            "export-fragment",
            "--filen",
            str(fake),
            "--config-dir",
            str(self.h.tmp),
            "--out",
            str(out),
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        fragment = json.loads(out.read_text(encoding="utf-8"))
        self.assertIs(fragment["ok"], False)
        self.assertIn("error", fragment)
        self.assertIsInstance(fragment["checkedAt"], int)

    def test_export_fragment_marks_rejected_credential(self):
        fake = write_exec(
            self.h.tmp / "filen-rejected",
            "#!/usr/bin/env bash\necho 'invalid password or 2FA required' >&2\nexit 2\n",
        )
        out = self.h.tmp / "api-status.json"

        result = self.h.run(
            "export-fragment",
            "--filen",
            str(fake),
            "--config-dir",
            str(self.h.tmp),
            "--out",
            str(out),
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        fragment = json.loads(out.read_text(encoding="utf-8"))
        self.assertIs(fragment["ok"], False)
        self.assertIs(fragment["authenticated"], False)

    def test_export_fragment_marks_missing_auth_config(self):
        fake = write_exec(
            self.h.tmp / "filen-missing-auth",
            "#!/usr/bin/env bash\n"
            'echo \'{"error":{"message":"Auth config file not found: /run/creds/filen-auth","kind":"failure","exitCode":1}}\' >&2\n'
            "exit 1\n",
        )
        out = self.h.tmp / "api-status.json"

        result = self.h.run(
            "export-fragment",
            "--filen",
            str(fake),
            "--config-dir",
            str(self.h.tmp),
            "--out",
            str(out),
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        fragment = json.loads(out.read_text(encoding="utf-8"))
        self.assertIs(fragment["ok"], False)
        self.assertIs(fragment["authenticated"], False)

    def test_export_fragment_omits_authenticated_on_network_failure(self):
        fake = write_exec(
            self.h.tmp / "filen-offline",
            "#!/usr/bin/env bash\necho 'connection timed out' >&2\nexit 1\n",
        )
        out = self.h.tmp / "api-status.json"

        result = self.h.run(
            "export-fragment",
            "--filen",
            str(fake),
            "--config-dir",
            str(self.h.tmp),
            "--out",
            str(out),
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        fragment = json.loads(out.read_text(encoding="utf-8"))
        self.assertIs(fragment["ok"], False)
        self.assertNotIn("authenticated", fragment)

    def test_export_fragment_does_not_treat_oauth_network_error_as_auth(self):
        # "oauth" contains the substring "auth"; a bare substring match would
        # misclassify this transport failure as a rejected credential.
        fake = write_exec(
            self.h.tmp / "filen-oauth",
            "#!/usr/bin/env bash\necho 'request to oauth endpoint failed: i/o timeout' >&2\nexit 1\n",
        )
        out = self.h.tmp / "api-status.json"

        result = self.h.run(
            "export-fragment",
            "--filen",
            str(fake),
            "--config-dir",
            str(self.h.tmp),
            "--out",
            str(out),
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        fragment = json.loads(out.read_text(encoding="utf-8"))
        self.assertIs(fragment["ok"], False)
        self.assertNotIn("authenticated", fragment)

    def test_export_fragment_carries_prior_quota_when_offline(self):
        out = self.h.tmp / "api-status.json"
        out.write_text(
            json.dumps(
                {
                    "ok": True,
                    "authenticated": True,
                    "usedBytes": 1500,
                    "quotaBytes": 4000,
                    "usagePercent": 37.5,
                    "quotaKnown": True,
                    "files": [
                        {"name": "old.txt", "path": "/old.txt", "folder": "/",
                         "modifiedTs": 1, "sizeBytes": 5}
                    ],
                    "checkedAt": 1700000000,
                }
            ),
            encoding="utf-8",
        )
        fake = write_exec(
            self.h.tmp / "filen-offline",
            "#!/usr/bin/env bash\necho 'connection timed out' >&2\nexit 1\n",
        )

        result = self.h.run(
            "export-fragment",
            "--filen",
            str(fake),
            "--config-dir",
            str(self.h.tmp),
            "--out",
            str(out),
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        fragment = json.loads(out.read_text(encoding="utf-8"))
        self.assertIs(fragment["ok"], False)
        self.assertIn("error", fragment)
        self.assertEqual(fragment["usedBytes"], 1500)
        self.assertEqual(fragment["quotaBytes"], 4000)
        self.assertIs(fragment["quotaKnown"], True)
        self.assertEqual(fragment["usagePercent"], 37.5)
        self.assertEqual(fragment["files"][0]["name"], "old.txt")
        self.assertEqual(fragment["checkedAt"], 1700000000)

    def test_export_fragment_offline_with_no_prior_stamps_now(self):
        out = self.h.tmp / "api-status.json"
        fake = write_exec(
            self.h.tmp / "filen-offline",
            "#!/usr/bin/env bash\necho 'connection timed out' >&2\nexit 1\n",
        )
        before = int(time.time())

        result = self.h.run(
            "export-fragment",
            "--filen",
            str(fake),
            "--config-dir",
            str(self.h.tmp),
            "--out",
            str(out),
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        fragment = json.loads(out.read_text(encoding="utf-8"))
        self.assertIs(fragment["ok"], False)
        self.assertGreaterEqual(fragment["checkedAt"], before)

    def test_export_fragment_success_stamps_checked_at_now(self):
        # Regression: a successful probe must advance checkedAt, or the panel
        # treats a freshly refreshed fragment as stale forever (only the
        # offline and first-run paths stamped it before).
        out = self.h.tmp / "api-status.json"
        out.write_text(
            json.dumps({"ok": True, "checkedAt": 1700000000, "usedBytes": 1}),
            encoding="utf-8",
        )
        fake = write_exec(self.h.tmp / "filen-fake", FAKE_FILEN)
        before = int(time.time())

        result = self.h.run(
            "export-fragment",
            "--filen",
            str(fake),
            "--config-dir",
            str(self.h.tmp),
            "--out",
            str(out),
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        fragment = json.loads(out.read_text(encoding="utf-8"))
        self.assertIs(fragment["ok"], True)
        self.assertGreaterEqual(fragment["checkedAt"], before)
        self.assertNotEqual(fragment["checkedAt"], 1700000000)


if __name__ == "__main__":
    unittest.main()
