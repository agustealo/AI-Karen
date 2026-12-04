"""Offline fixture contract tests. These are not live provider evidence."""
import copy
import importlib.util
from pathlib import Path
import unittest
import tempfile
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

SCRIPT = Path(__file__).resolve().parents[2] / "scripts/ci/opensandbox_trusted_fixture.py"
spec = importlib.util.spec_from_file_location("opensandbox_trusted_fixture", SCRIPT)
fixture = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fixture)

IMAGE = "registry.example/workload@sha256:" + "a" * 64
CONFIG = {
    "server": {"host": "127.0.0.1", "port": 8080},
    "runtime": {"type": "docker", "execd_image": fixture.CANDIDATE["images"]["execd"]},
    "secure_runtime": {"type": "kata", "docker_runtime": "kata-runtime"},
    "docker": {"network_mode": "bridge", "publish_host": "127.0.0.1",
               "no_new_privileges": True, "drop_capabilities": ["NET_ADMIN", "NET_RAW"],
               "pids_limit": 256},
    "egress": {"mode": "dns+nft", "image": fixture.CANDIDATE["images"]["egress"]},
}
GUEST = {
    "Image": "sha256:workload",
    "State": {"Running": True},
    "HostConfig": {
        "Runtime": "kata-runtime", "Privileged": False, "PidMode": "", "IpcMode": "private",
        "UTSMode": "", "SecurityOpt": ["no-new-privileges=true"], "CapAdd": [],
        "CapDrop": ["NET_ADMIN", "NET_RAW"], "Memory": 512 * 1024 * 1024,
        "NanoCpus": 1_000_000_000, "PidsLimit": 256,
        "NetworkMode": "container:" + "b" * 64,
    },
    "Mounts": [{"Type": "volume", "Name": "opensandbox-runtime-id"}],
}


class FixtureContractTests(unittest.TestCase):
    def test_pinned_candidate(self):
        self.assertEqual(fixture.validate_config(CONFIG),
                         ("127.0.0.1:8080", "kata-runtime",
                          fixture.CANDIDATE["images"]["execd"], fixture.CANDIDATE["images"]["egress"]))

    def test_reject_unrelated_digest_pinned_components(self):
        for section, key in (("runtime", "execd_image"), ("egress", "image")):
            config = copy.deepcopy(CONFIG)
            config[section][key] = IMAGE
            with self.subTest(section=section), self.assertRaises(fixture.QualificationError):
                fixture.validate_config(config)

    def test_docker_hub_name_normalization_does_not_change_digest(self):
        config = copy.deepcopy(CONFIG)
        config["runtime"]["execd_image"] = config["runtime"]["execd_image"].removeprefix("docker.io/")
        fixture.validate_config(config)
        config["runtime"]["execd_image"] = "evil.example/" + config["runtime"]["execd_image"]
        with self.assertRaises(fixture.QualificationError):
            fixture.validate_config(config)

    def test_sdk_wheel_hash_denies_wrong_bytes(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / fixture.CANDIDATE["wheels"]["sdk"]["name"]
            path.write_bytes(b"not the published wheel")
            with self.assertRaisesRegex(fixture.QualificationError, "sdk_wheel_hash_mismatch"):
                fixture.verify_sdk_wheel(path)

    def test_timeout_requires_explicit_classification_and_duration(self):
        start = datetime(2026, 1, 1, tzinfo=timezone.utc)
        error = SimpleNamespace(name="CommandTimeout", exit_code=-1)
        result = SimpleNamespace(id="command-1", error=error, complete=None)
        status = SimpleNamespace(id="command-1", running=False, exit_code=-1,
                                 error="command timed out after 5s: signal: killed",
                                 started_at=start, finished_at=start + timedelta(seconds=5))
        fixture.verify_timeout_result(result, status, 5.1)
        for wrong in (
            dict(error=SimpleNamespace(name="CommandExecError", exit_code=-1)),
            dict(error=SimpleNamespace(name="CommandTimeout", exit_code=7)),
            dict(error=None), dict(complete=object()), dict(id="other"),
        ):
            modified = SimpleNamespace(**(vars(result) | wrong))
            with self.subTest(wrong=wrong), self.assertRaises(fixture.QualificationError):
                fixture.verify_timeout_result(modified, status, 5.1)
        for wrong in (
            dict(error="signal: killed"), dict(error="command timed out after 2s: signal: killed"),
            dict(running=True), dict(exit_code=7), dict(id="other"),
            dict(finished_at=start + timedelta(milliseconds=100)),
            dict(finished_at=None),
        ):
            modified = SimpleNamespace(**(vars(status) | wrong))
            with self.subTest(wrong=wrong), self.assertRaises(fixture.QualificationError):
                fixture.verify_timeout_result(result, modified, 5.1)
        for elapsed in (0.1, 30):
            with self.assertRaises(fixture.QualificationError):
                fixture.verify_timeout_result(result, status, elapsed)

    def test_reject_mutable_and_malformed_images(self):
        for value in ("python:latest", "python@sha256:abc", "-evil@sha256:" + "a" * 64,
                      IMAGE + "\n", ""):
            with self.subTest(value=value), self.assertRaises(fixture.QualificationError):
                fixture.pinned_image(value)

    def test_reject_unsafe_configuration(self):
        for section, key, value in [
            ("secure_runtime", "type", "gvisor"),
            ("secure_runtime", "docker_runtime", "runc"),
            ("server", "host", "0.0.0.0"),
            ("server", "port", True),
            ("docker", "publish_host", "0.0.0.0"),
            ("docker", "network_mode", "host"),
            ("docker", "no_new_privileges", False),
            ("docker", "drop_capabilities", ["NET_ADMIN"]),
            ("docker", "pids_limit", 0),
            ("docker", "sandbox_binds", ["/:/host"]),
            ("egress", "mode", "dns"),
            ("egress", "image", "egress:latest"),
            ("runtime", "execd_image", "execd:latest"),
        ]:
            config = copy.deepcopy(CONFIG)
            config[section][key] = value
            with self.subTest(section=section, key=key), self.assertRaises(fixture.QualificationError):
                fixture.validate_config(config)

    def test_accept_observed_guest(self):
        self.assertEqual(fixture.verify_guest(GUEST, "kata-runtime", "sha256:workload", "id"),
                         "b" * 64)

    def test_reject_unsafe_observed_guest(self):
        for key, value in [
            ("Runtime", "runc"), ("Privileged", True), ("PidMode", "host"),
            ("IpcMode", "host"), ("UTSMode", "host"), ("Devices", [{"PathOnHost": "/dev/kvm"}]),
            ("SecurityOpt", []), ("SecurityOpt", ["no-new-privileges=true", "seccomp=unconfined"]),
            ("CapAdd", ["NET_ADMIN"]), ("CapDrop", ["NET_ADMIN"]),
            ("Memory", 0), ("NanoCpus", 0), ("PidsLimit", -1),
            ("NetworkMode", "host"), ("NetworkMode", "container:invalid"),
        ]:
            guest = copy.deepcopy(GUEST)
            guest["HostConfig"][key] = value
            with self.subTest(key=key, value=value), self.assertRaises(fixture.QualificationError):
                fixture.verify_guest(guest, "kata-runtime", "sha256:workload", "id")

    def test_reject_mount_and_image_drift(self):
        guest = copy.deepcopy(GUEST)
        guest["Mounts"].append({"Type": "bind", "Source": "/", "Destination": "/host"})
        with self.assertRaises(fixture.QualificationError):
            fixture.verify_guest(guest, "kata-runtime", "sha256:workload", "id")
        with self.assertRaises(fixture.QualificationError):
            fixture.verify_guest(GUEST, "kata-runtime", "sha256:other", "id")

    def test_ports_must_be_observed_private(self):
        for value in ("0.0.0.0", "::", "", "192.168.1.2"):
            row = {"NetworkSettings": {"Ports": {"44772/tcp": [{"HostIp": value}]}}}
            self.assertFalse(fixture.private_ports(row))
        self.assertFalse(fixture.private_ports({}))
        self.assertTrue(fixture.private_ports(
            {"NetworkSettings": {"Ports": {"44772/tcp": [{"HostIp": "127.0.0.1"}]}}}))


if __name__ == "__main__":
    unittest.main()
