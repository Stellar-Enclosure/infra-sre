"""Exercise OSD plans and failure recovery with a closed PATH of command doubles."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


OPS = Path(__file__).resolve().parents[1] / "ops"
BASH = shutil.which("bash")
GIB = 2**30
OFFSET = 4 * 2**20
FSID = "15168de2-e8b0-11f1-ad19-bc2411da042e"
BY_ID = "/dev/disk/by-id/scsi-0QEMU_QEMU_HARDDISK_drive-scsi1"
HOSTS = (
    ("storage01", "6f86e4f7-33a3-48cb-b5b4-4309cb4289d7", "URXle9-BpRI-DGB9-wNe3-lK3g-1GA0-JPapEk"),
    ("storage02", "eadbef02-df99-4888-a668-12b72a132a86", "w7vdLo-BRfY-9FhA-iQO3-3pnH-7RHI-nmGegC"),
    ("storage03", "82e8d771-8786-46db-835f-6f390a00a20e", "5dJQ5Z-JFeu-RQ9T-Htny-CNI5-Z0C7-ufDQ6Y"),
)
COMMANDS = (
    "id", "hostname", "pvs", "xargs", "vgs", "readlink", "blockdev", "systemctl", "cat", "cephadm",
    "jq", "lsblk", "tee", "pvresize", "lvextend", "date",
)

# Every environment lookup and storage command is simulated. In particular, tee
# treats the sysfs path as an argument and never opens it.
SHIM = r'''
import json
import os
from pathlib import Path
import sys

name = Path(sys.argv[0]).name
args = sys.argv[1:]
state_path = Path(os.environ["FIXTURE_STATE"])
config = json.loads(state_path.read_text())
with state_path.with_suffix(".log").open("a") as log:
    log.write(json.dumps([name, *args]) + "\n")

def save():
    state_path.write_text(json.dumps(config))

if name == "id":
    assert args == ["-u"]
    print(config["uid"])
elif name == "hostname":
    assert args == ["-s"]
    print(config["node"])
elif name == "pvs":
    assert args[-1] == config["by_id"]
    print(config[args[-2]])
    if config.get("fail_query") == args[-2]:
        sys.exit(44)
elif name == "vgs":
    assert args[-1] == config["vg_name"]
    print(config[args[-2]])
elif name == "xargs":
    assert not args
    print(sys.stdin.read().strip())
elif name == "readlink":
    assert args == [config["link"]]
    print(config.get("bad_link", config["lv"]))
elif name == "blockdev":
    assert args[0] == "--getsize64"
    assert args[1] in (config["lv"], config["by_id"])
    print(config["disk" if args[1] == config["by_id"] else "block"])
elif name == "systemctl":
    assert args[-1] == config["unit"]
    action = args[0]
    if action == "is-active":
        if "--quiet" not in args:
            print("active" if config["active"] else "inactive")
        sys.exit(0 if config["active"] else 3)
    if action == "is-enabled":
        assert "--quiet" in args
        sys.exit(0 if config["enabled"] else 1)
    assert action in ("start", "stop")
    config["active"] = action == "start"
    save()
elif name == "cat":
    assert args == ["/proc/sys/kernel/random/boot_id"]
    print("fixture-boot-id")
elif name == "cephadm":
    assert args[:7] == ["shell", "--fsid", config["fsid"], "--name", config["osd"], "--", "ceph-bluestore-tool"]
    action = args[7]
    store = "/var/lib/ceph/" + config["osd"].replace("osd.", "osd/ceph-")
    if action == "show-label":
        assert args[8:] == ["--dev", store + "/block"]
        print(json.dumps({"fixture": {"size": config.get("label_size", config["block"]),
                                       "osd_uuid": config.get("bad_label_uuid", config["uuid"]),
                                       "description": config.get("label_description", "main")}}))
    else:
        assert action in ("bluefs-bdev-expand", "fsck")
        assert args[8:] == ["--path", store]
        assert not config["active"]
        if action == config.get("fail"):
            sys.exit(43)
elif name == "jq":
    assert args[:2] == ["-e", "--argjson"] and args[2] == "size"
    assert args[4:6] == ["--arg", "uuid"]
    assert ".size == $size" in args[7] and '.description == "main"' in args[7] and ".osd_uuid == $uuid" in args[7]
    rows = list(json.load(sys.stdin).values())
    sys.exit(0 if rows and all(row == {"size": int(args[3]), "osd_uuid": args[6], "description": "main"} for row in rows) else 1)
elif name == "lsblk":
    assert args == ["-dn", "-o", "KNAME", config["by_id"]]
    print(config.get("kname", "sdb"))
elif name == "tee":
    assert args == ["/sys/class/block/sdb/device/rescan"]
    assert sys.stdin.read() == "1\n"
    config["disk"] = config["target_disk"]
    save()
elif name == "pvresize":
    assert args == [config["by_id"]]
    config["pv_free"] = config.get("resized_free", config["wanted_free"])
    save()
elif name == "lvextend":
    assert args == ["-l", "+100%FREE", config["lv"], config["by_id"]]
    assert not config["active"]
    if config.get("fail") == "lvextend":
        sys.exit(42)
    config["block"] = config["target_block"]
    save()
elif name == "date":
    assert args == ["-u", "+%FT%TZ"]
    print("2026-12-03T00:00:00Z")
else:
    raise AssertionError(f"Unexpected command {name}")
'''


class ExpandOsdTest(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory(prefix="pve-osd-")
        self.addCleanup(td.cleanup)
        self.root = Path(td.name)
        self.bin = self.root / "bin"
        self.bin.mkdir()
        shim = self.bin / "shim"
        shim.write_text(f"#!{sys.executable} -S\n" + SHIM)
        shim.chmod(0o700)
        for name in COMMANDS:
            (self.bin / name).symlink_to(shim.name)
        self.state_path = self.root / "state.json"
        self.log_path = self.state_path.with_suffix(".log")

    def fixture(self, start=120, target=180, osd=0, **edits):
        node, uuid, pv_uuid = HOSTS[osd]
        state = {
            "uid": 0, "node": node, "uuid": uuid, "pv_uuid": pv_uuid, "vg_name": "fixture-vg",
            "by_id": BY_ID, "fsid": FSID, "osd": f"osd.{osd}",
            "link": f"/var/lib/ceph/{FSID}/osd.{osd}/block", "lv": f"/dev/fixture-vg/osd-block-{uuid}",
            "unit": f"ceph-{FSID}@osd.{osd}.service", "pv_count": 1, "lv_count": 1,
            "disk": target * GIB, "block": start * GIB - OFFSET,
            "target_disk": target * GIB, "target_block": target * GIB - OFFSET,
            "pv_free": (target - start) * GIB, "wanted_free": (target - start) * GIB,
            "active": True, "enabled": True,
        }
        self.state_path.write_text(json.dumps({**state, **edits}))
        self.log_path.unlink(missing_ok=True)

    def launch(self, *args, script=OPS / "expand-osd.sh", fixture=True, cwd=None):
        env = {"PATH": str(self.bin if fixture else self.root / "empty"), "FIXTURE_STATE": str(self.state_path)}
        return subprocess.run([BASH, str(script), *args], text=True, capture_output=True, env=env, cwd=cwd, timeout=20)

    def plan(self, start, target, *args, **kwargs):
        return self.launch("--from-gib", str(start), "--to-gib", str(target), *args, **kwargs)

    def operation(self, action, start=120, target=180, osd=0):
        return self.plan(start, target, action, str(osd), "--execute", "--confirm", f"{action}:osd.{osd}:{start}:{target}")

    def mutations(self):
        log = [json.loads(row) for row in self.log_path.read_text().splitlines()] if self.log_path.exists() else []
        operations = []
        for entry in log:
            name, *args = entry
            if name in {"tee", "pvresize", "lvextend"}:
                operations.append(name)
            elif name == "systemctl" and args[0] in {"stop", "start"}:
                operations.append(args[0])
            elif name == "cephadm" and args[7] in {"bluefs-bdev-expand", "fsck"}:
                operations.append(args[7])
        return operations

    def assert_ok(self, result):
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_help_and_profile_plans_have_no_host_commands(self):
        for args in ((), ("--help",)):
            result = self.launch(*args, fixture=False)
            self.assert_ok(result)
            self.assertIn("Usage:", result.stdout)
        for start, target, osd, numbers in (
            (120, 180, 0, (128849018880, 193273528320, 128844824576, 193269334016, 64424509440)),
            (180, 210, 2, (193273528320, 225485783040, 193269334016, 225481588736, 32212254720)),
        ):
            with self.subTest(start=start, target=target):
                result = self.plan(start, target, "rescan", str(osd), "--dry-run", fixture=False)
                self.assert_ok(result)
                self.assertIn(f"rescan osd.{osd} on {HOSTS[osd][0]}", result.stdout)
                self.assertIn("disk_bytes=%s -> %s block_bytes=%s -> %s expected_free_bytes=%s" % numbers, result.stdout)
        self.assertFalse(self.log_path.exists())

    def test_invalid_input_and_mutation_gates_refuse_before_host_checks(self):
        for args in (
            ("--from-gib",), ("--dry-run",), ("inspect", "0"),
            ("--from-gib", "180", "--to-gib", "120", "--dry-run", "inspect", "0"),
            ("--from-gib", "0120", "--to-gib", "180", "--dry-run", "inspect", "0"),
            ("--from-gib", "120", "--to-gib", "8388608", "--dry-run", "inspect", "0"),
            ("--from-gib", "120", "--from-gib", "120", "--to-gib", "180", "inspect", "0"),
        ):
            with self.subTest(args=args):
                self.assertEqual(self.launch(*args, fixture=False).returncode, 2)
        for args in (("inspect", "3"), ("expand", "0"), ("rescan", "2", "--execute"),
                     ("expand", "0", "--execute", "--confirm", "rescan:osd.0:120:180"),
                     ("expand", "0", "--dry-run", "--execute"), ("inspect", "0", "--execute")):
            with self.subTest(args=args):
                result = self.plan(120, 180, *args, fixture=False)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn("See --help.", result.stderr)
        self.assertFalse(self.log_path.exists())

    def test_legacy_wrapper_preserves_profile_without_bypassing_mutation_gate(self):
        wrapper = "expand-osd-180-to-210.sh"
        result = self.launch("--help", script=wrapper, cwd=OPS, fixture=False)
        self.assert_ok(result)
        self.assertIn("Usage: expand-osd-180-to-210.sh", result.stdout)
        result = self.launch("--dry-run", "expand", "1", script=wrapper, cwd=OPS, fixture=False)
        self.assert_ok(result)
        self.assertIn("expand osd.1 on storage02 (180 -> 210 GiB)", result.stdout)
        result = self.launch("expand", "1", script=wrapper, cwd=OPS, fixture=False)
        self.assertEqual(result.returncode, 2)
        self.assertIn("--execute --confirm expand:osd.1:180:210", result.stderr)
        self.fixture(180, 210, 1)
        self.assert_ok(self.launch("inspect", "1", script=wrapper, cwd=OPS))
        self.assertEqual(self.mutations(), [])

    def test_inspect_accepts_either_block_size_and_reads_labels_only(self):
        for size in (180 * GIB - OFFSET, 210 * GIB - OFFSET):
            with self.subTest(size=size):
                self.fixture(180, 210, 2, block=size)
                self.assert_ok(self.plan(180, 210, "inspect", "2"))
                self.assertEqual(self.mutations(), [])
                calls = list(map(json.loads, self.log_path.read_text().splitlines()))
                self.assertTrue(any(row[:4] == ["jq", "-e", "--argjson", "size"] and row[4] == str(size) for row in calls))

    def test_expand_rejects_bad_identity_geometry_and_labels_before_stop(self):
        for edits, message in (
            ({"uid": 1}, "run as root"), ({"node": "storage02"}, "OSD-to-host mapping"),
            ({"pv_uuid": "wrong"}, "PV UUID differs"), ({"lv_count": 2}, "exactly one LV"),
            ({"pv_count": 2}, "exactly one PV"), ({"bad_link": "/dev/wrong"}, "OSD block link differs"),
            ({"fail_query": "pv_uuid"}, ""),
            ({"disk": 179 * GIB}, "target capacity"), ({"block": 121 * GIB - OFFSET}, "prior size"),
            ({"pv_free": 59 * GIB}, "free bytes"), ({"bad_label_uuid": "wrong"}, ""),
            ({"label_size": 120 * GIB}, ""), ({"label_description": "wal"}, ""),
            ({"active": False}, ""), ({"enabled": False}, ""),
        ):
            with self.subTest(edits=edits):
                self.fixture(**edits)
                result = self.operation("expand")
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(message, result.stderr)
                self.assertEqual(self.mutations(), [])

    def test_rescan_and_pvresize_validate_sizes_on_both_profiles(self):
        for start, target, osd in ((120, 180, 0), (180, 210, 1)):
            for initial_disk in (start, target):
                with self.subTest(start=start, target=target, initial_disk=initial_disk):
                    self.fixture(start, target, osd, disk=initial_disk * GIB, pv_free=0)
                    self.assert_ok(self.operation("rescan", start, target, osd))
                    self.assertEqual(self.mutations(), (["tee"] if initial_disk == start else []) + ["pvresize"])
                    state = json.loads(self.state_path.read_text())
                    self.assertEqual(state["disk"], target * GIB)
                    self.assertEqual(state["block"], start * GIB - OFFSET)
                    self.assertEqual(state["pv_free"], (target - start) * GIB)

    def test_rescan_with_wrong_device_or_lv_does_not_write_sysfs_or_pv(self):
        for edits in ({"kname": "sda1"}, {"block": 180 * GIB - OFFSET}):
            with self.subTest(edits=edits):
                self.fixture(disk=120 * GIB, **edits)
                self.assertNotEqual(self.operation("rescan").returncode, 0)
                self.assertEqual(self.mutations(), [])

    def test_expand_sequence_and_restart_using_each_profile(self):
        for start, target, osd in ((120, 180, 0), (180, 210, 2)):
            with self.subTest(start=start, target=target):
                self.fixture(start, target, osd)
                self.assert_ok(self.operation("expand", start, target, osd))
                self.assertEqual(self.mutations(), ["stop", "lvextend", "bluefs-bdev-expand", "fsck", "start"])
                state = json.loads(self.state_path.read_text())
                self.assertTrue(state["active"])
                self.assertEqual(state["block"], target * GIB - OFFSET)

    def test_recovery_restarts_an_unchanged_lv_and_holds_after_growth(self):
        self.fixture(fail="lvextend")
        result = self.operation("expand")
        self.assertEqual(result.returncode, 42, result.stderr)
        self.assertEqual(self.mutations(), ["stop", "lvextend", "start"])
        for failure in ("bluefs-bdev-expand", "fsck"):
            with self.subTest(failure=failure):
                self.fixture(180, 210, fail=failure)
                result = self.operation("expand", 180, 210)
                self.assertEqual(result.returncode, 43, result.stderr)
                self.assertIn("Verify BlueStore expansion and fsck", result.stderr)
                self.assertNotIn("start", self.mutations())
                self.assertFalse(json.loads(self.state_path.read_text())["active"])


if __name__ == "__main__":
    unittest.main()
