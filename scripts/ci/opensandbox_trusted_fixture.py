"""KWS-01B trusted-fixture qualification; not a production execution path."""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import importlib.metadata
import ipaddress
import json
import os
import platform
import re
import shlex
import subprocess
import sys
import time
import tomllib
import uuid
from datetime import timedelta
from pathlib import Path
from urllib.parse import urlsplit

CANDIDATE = json.loads(Path(__file__).with_name("opensandbox_candidate.json").read_text(encoding="utf-8"))
SDK_VERSION = CANDIDATE["release"]
DIGEST = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9./:_-]*@sha256:[0-9a-f]{64}")
RUN_LABEL = "karen.qual.run"
ID_LABEL = "opensandbox.io/id"
HEADER = "OPEN-SANDBOX-API-KEY"
KATA_RUNTIMES = {"kata-runtime", "kata-qemu", "kata-clh", "kata-fc"}
PAYLOAD = b"karen-opensandbox-fixture\n"


class QualificationError(RuntimeError):
    pass


def require(condition: bool, reason: str) -> None:
    if not condition:
        raise QualificationError(reason)


def pinned_image(value: str) -> str:
    require(isinstance(value, str) and DIGEST.fullmatch(value) is not None,
            "image_digest_required")
    return value


def verify_sdk_wheel(path: Path) -> None:
    expected = CANDIDATE["wheels"]["sdk"]
    require(path.name == expected["name"] and path.is_file(), "sdk_wheel_required")
    require(path.stat().st_size <= 2 * 1024 * 1024, "sdk_wheel_size_limit")
    with path.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    require(digest == expected["sha256"], "sdk_wheel_hash_mismatch")


def canonical_image(ref: str) -> str:
    return pinned_image(ref).removeprefix("docker.io/")


def validate_config(config: dict) -> tuple[str, str, str, str]:
    server = config.get("server", {})
    docker = config.get("docker", {})
    runtime = config.get("runtime", {})
    secure = config.get("secure_runtime", {})
    egress = config.get("egress", {})
    require(runtime.get("type") == "docker", "docker_profile_required")
    require(secure.get("type") == "kata", "kata_required_no_fallback")
    name = secure.get("docker_runtime")
    require(name in KATA_RUNTIMES, "explicit_kata_runtime_required")
    require(server.get("host") == "127.0.0.1", "loopback_server_required")
    port = server.get("port")
    require(type(port) is int and 1 <= port <= 65535, "server_port_required")
    require(docker.get("network_mode") == "bridge", "bridge_required")
    require(docker.get("publish_host") == "127.0.0.1", "private_guest_ports_required")
    require(docker.get("no_new_privileges") is True, "no_new_privileges_required")
    caps = {str(c).upper() for c in docker.get("drop_capabilities", [])}
    require("ALL" in caps or {"NET_ADMIN", "NET_RAW"} <= caps, "network_caps_required")
    pids = docker.get("pids_limit")
    require(type(pids) is int and 0 < pids <= 4096, "pids_limit_required")
    require(not docker.get("sandbox_binds"), "host_binds_forbidden")
    require(not config.get("storage", {}).get("allowed_host_paths"),
            "host_paths_forbidden")
    require(egress.get("mode") in ("dns+nft", "dns"), "explicit_egress_mode_required")
    # DNS-only policy cannot establish direct-IP denial.
    require(egress.get("mode") == "dns+nft", "direct_ip_egress_fence_required")
    require(not egress.get("upstream_proxy"), "unexpected_upstream_proxy")
    execd = pinned_image(runtime.get("execd_image", ""))
    egress_ref = pinned_image(egress.get("image", ""))
    require(canonical_image(execd) == canonical_image(CANDIDATE["images"]["execd"]),
            "execd_candidate_digest_mismatch")
    require(canonical_image(egress_ref) == canonical_image(CANDIDATE["images"]["egress"]),
            "egress_candidate_digest_mismatch")
    return (f"127.0.0.1:{port}", name, execd, egress_ref)


def docker_json(*args: str):
    env = {k: v for k, v in os.environ.items() if not k.startswith("DOCKER_")}
    proc = subprocess.run(
        ["docker", "--host", "unix:///var/run/docker.sock", *args],
        env=env, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        text=True, timeout=15, check=True,
    )
    return json.loads(proc.stdout)


def inspect_image(ref: str, arch: str) -> str:
    row, = docker_json("image", "inspect", pinned_image(ref))
    require(canonical_image(ref) in {canonical_image(d) for d in (row.get("RepoDigests") or [])},
            "local_image_digest_mismatch")
    require(row.get("Os") == "linux" and row.get("Architecture") == arch,
            "native_image_architecture_mismatch")
    return row["Id"]


def docker_lines(*args: str) -> list[str]:
    # Read only fixed, local Docker observations.
    env = {k: v for k, v in os.environ.items() if not k.startswith("DOCKER_")}
    proc = subprocess.run(
        ["docker", "--host", "unix:///var/run/docker.sock", *args],
        env=env, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        text=True, timeout=15, check=True,
    )
    return proc.stdout.splitlines()


def containers_for(label: str) -> list[dict]:
    ids = docker_lines("ps", "-aq", "--no-trunc", "--filter", f"label={label}")
    return docker_json("container", "inspect", *ids) if ids else []


def private_ports(row: dict) -> bool:
    ports = row.get("NetworkSettings", {}).get("Ports") or {}
    bindings = [b for entries in ports.values() for b in (entries or [])]
    return bool(bindings) and all(b.get("HostIp") == "127.0.0.1" for b in bindings)


def verify_guest(row: dict, runtime: str, image_id: str, sandbox_id: str) -> str:
    h = row["HostConfig"]
    require(row.get("Image") == image_id, "workload_image_mismatch")
    require(row.get("State", {}).get("Running") is True, "guest_not_running")
    require(h.get("Runtime") == runtime, "runtime_downgrade")
    require(h.get("Privileged") is False, "privileged_guest")
    require(not h.get("PidMode") and h.get("IpcMode") != "host" and
            h.get("UTSMode") != "host", "shared_host_namespace")
    require(not h.get("Devices") and not h.get("DeviceRequests"), "guest_devices_forbidden")
    opts = h.get("SecurityOpt") or []
    require(any(x in ("no-new-privileges", "no-new-privileges=true", "no-new-privileges:true")
                for x in opts), "guest_privilege_fence_missing")
    require(not any("unconfined" in x for x in opts), "unconfined_guest")
    drops = set(h.get("CapDrop") or [])
    require(not h.get("CapAdd") and ("ALL" in drops or {"NET_ADMIN", "NET_RAW"} <= drops),
            "guest_capability_fence_missing")
    require(0 < h.get("Memory", 0) <= 512 * 1024 * 1024, "guest_memory_limit_missing")
    require(0 < h.get("NanoCpus", 0) <= 1_000_000_000, "guest_cpu_limit_missing")
    require(0 < (h.get("PidsLimit") or 0) <= 4096, "guest_pids_limit_missing")
    mounts = row.get("Mounts") or []
    require(all(m.get("Type") == "volume" and
                m.get("Name") == f"opensandbox-runtime-{sandbox_id}" for m in mounts),
            "unexpected_guest_mount")
    network = h.get("NetworkMode", "")
    require(network.startswith("container:"), "egress_sidecar_missing")
    sidecar = network.removeprefix("container:")
    require(re.fullmatch(r"[0-9a-f]{64}", sidecar) is not None,
            "invalid_sidecar_identity")
    return sidecar


def verify_timeout_result(result, state, elapsed: float) -> None:
    # Pinned upstream foreground path classifies delivered deadline kills as
    # CommandTimeout. The detached/background path does not classify them.
    require(bool(result.id) and state.id == result.id, "timeout_identity_mismatch")
    require(result.error is not None and result.error.name == "CommandTimeout" and
            result.error.exit_code == -1 and result.complete is None,
            "explicit_timeout_evidence_required")
    require(state.running is False and state.exit_code == -1 and
            isinstance(state.error, str) and state.error.startswith("command timed out after 5s: "),
            "timeout_terminal_status_required")
    require(4.5 <= elapsed <= 15, "timeout_elapsed_outside_bound")
    require(state.started_at is not None and state.finished_at is not None and
            4.5 <= (state.finished_at - state.started_at).total_seconds() <= 12,
            "timeout_provider_duration_outside_bound")


async def run_fixture(args, report: dict) -> None:
    config = tomllib.loads(Path(args.config).read_text(encoding="utf-8"))
    domain, runtime, execd_ref, egress_ref = validate_config(config)
    arch = {"x86_64": "amd64", "aarch64": "arm64"}.get(platform.machine())
    require(arch == args.arch, "native_host_architecture_required")
    verify_sdk_wheel(Path(args.sdk_wheel))
    report["sdk_wheel_hash"] = "matched_published_metadata"
    require(importlib.metadata.version("opensandbox") == SDK_VERSION, "sdk_version_mismatch")
    import httpx
    from opensandbox.config import ConnectionConfig
    from opensandbox.models.execd import RunCommandOpts
    from opensandbox.models.sandboxes import NetworkPolicy
    from opensandbox.sandbox import Sandbox

    ip = str(ipaddress.IPv4Address(args.canary_ip))
    require(any(ipaddress.IPv4Address(ip) in ipaddress.IPv4Network(n)
                for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")),
            "private_host_canary_required")
    key = os.environ.get("OPEN_SANDBOX_API_KEY", "")
    require(bool(key.strip()), "api_key_required")
    info = docker_json("info", "--format", "{{json .}}")
    require(runtime in info.get("Runtimes", {}), "kata_runtime_unavailable")
    require(info.get("OSType") == "linux", "linux_docker_required")
    workload_id = inspect_image(args.image, arch)
    inspect_image(execd_ref, arch)
    egress_id = inspect_image(egress_ref, arch)
    report["preflight"] = "passed"
    report["image"] = args.image
    report["arch"] = arch
    report["runtime"] = runtime

    async def local_request(request):
        url = urlsplit(str(request.url))
        require(url.scheme == "http" and url.hostname == "127.0.0.1",
                "non_loopback_sdk_endpoint")

    transport = httpx.AsyncHTTPTransport(retries=0, trust_env=False)
    sandbox = None
    sidecar_id = None
    created = False
    run_id = report["run_id"]
    label = f"{RUN_LABEL}={run_id}"
    config_sdk = ConnectionConfig(
        domain=domain, protocol="http", api_key=key,
        request_timeout=timedelta(seconds=10), transport=transport,
        event_hooks={"request": [local_request]},
        follow_redirects=False, disable_metrics=True,
    )
    async with httpx.AsyncClient(trust_env=False, follow_redirects=False, timeout=10) as client:
        url = f"http://{domain}/v1/sandboxes"
        require((await client.get(url)).status_code == 401, "unauthenticated_lifecycle_not_denied")
        require((await client.get(url, headers={HEADER: "invalid-" + run_id})).status_code == 401,
                "invalid_key_not_denied")
        require((await client.get(url, headers={HEADER: key})).status_code == 200,
                "authenticated_lifecycle_unavailable")
        report["lifecycle_auth"] = "passed"

        async def command(text: str, *, seconds: int = 10):
            return await sandbox.commands.run(text, opts=RunCommandOpts(timeout=timedelta(seconds=seconds)))

        def success(result, expected: str) -> None:
            require(result.error is None and result.exit_code == 0 and result.complete is not None,
                    "command_terminal_success_missing")
            require("".join(m.text for m in result.logs.stdout).strip() == expected,
                    "command_output_mismatch")

        async def stopped(command_id: str) -> None:
            async with asyncio.timeout(12):
                while True:
                    state = await sandbox.commands.get_command_status(command_id)
                    if state.running is False:
                        require(state.exit_code is not None and state.exit_code != 0,
                                "command_stop_not_verified")
                        return
                    await asyncio.sleep(0.2)

        try:
            async with asyncio.timeout(120):
                # Creation can have an uncertain result. Never automatically retry.
                report["allocation_attempted"] = True
                sandbox = await Sandbox.create(
                    pinned_image(args.image), connection_config=config_sdk,
                    timeout=timedelta(minutes=5), ready_timeout=timedelta(seconds=45),
                    metadata={RUN_LABEL: run_id}, resource={"cpu": "1", "memory": "512Mi"},
                    network_policy=NetworkPolicy(default_action="deny", egress=[]),
                )
                created = True
                report["sandbox_id"] = sandbox.id
                observed = await sandbox.get_info()
                require(observed.id == sandbox.id and observed.expires_at is not None and
                        (observed.metadata or {}).get(RUN_LABEL) == run_id,
                        "resource_binding_mismatch")
                require(observed.status.state.lower() == "running", "sandbox_not_running")
                rows = containers_for(label)
                require(len(rows) == 1, "unique_workload_binding_required")
                require(rows[0]["Config"]["Labels"].get(ID_LABEL) == sandbox.id,
                        "docker_resource_binding_mismatch")
                sidecar_id = verify_guest(rows[0], runtime, workload_id, sandbox.id)
                sidecar, = docker_json("container", "inspect", sidecar_id)
                require(sidecar.get("Image") == egress_id and private_ports(sidecar),
                        "egress_image_or_port_mismatch")
                policy = await sandbox.get_egress_policy()
                require(policy.default_action == "deny" and not policy.egress, "egress_readback_mismatch")
                report["runtime_observation"] = "passed"

                # Trusted fixed fixture only; never accept caller-generated code.
                success(await command("python3 -c 'print(sum(range(1,101)))'"), "5050")
                report["computation"] = "passed"
                path = f"/tmp/karen-{run_id}.txt"
                await sandbox.files.write_file(path, PAYLOAD, mode=0o600)
                buf = bytearray()
                stream = sandbox.files.read_bytes_stream(path, chunk_size=64)
                try:
                    async for chunk in stream:
                        require(len(buf) + len(chunk) <= 1024, "file_transfer_limit_exceeded")
                        buf.extend(chunk)
                finally:
                    await stream.aclose()
                require(bytes(buf) == PAYLOAD, "file_readback_mismatch")
                report["file_sha256"] = hashlib.sha256(buf).hexdigest()
                report["file_roundtrip"] = "passed"

                # A host-owned TCP canary; positive host control then guest denial.
                connections = 0
                async def handle(_reader, writer):
                    nonlocal connections
                    connections += 1
                    writer.close()
                    await writer.wait_closed()
                server = await asyncio.start_server(handle, ip, 0)
                async with server:
                    port = server.sockets[0].getsockname()[1]
                    _, writer = await asyncio.open_connection(ip, port)
                    writer.close()
                    await writer.wait_closed()
                    await asyncio.sleep(0.1)
                    require(connections == 1, "canary_positive_control_failed")
                    code = ("import socket\n"
                            f"try:\n s=socket.create_connection(({ip!r},{port}),2)\n"
                            "except OSError:\n print('denied')\n"
                            "else:\n s.close(); print('reachable')\n")
                    success(await command("python3 -c " + shlex.quote(code)), "denied")
                    await asyncio.sleep(0.1)
                    require(connections == 1, "guest_reached_host_canary")
                report["single_tcp_canary"] = "passed"

                started = time.monotonic()
                async with asyncio.timeout(15):
                    timed = await command("sleep 30", seconds=5)
                    elapsed = time.monotonic() - started
                    require(bool(timed.id), "timeout_command_id_missing")
                    timeout_state = await sandbox.commands.get_command_status(timed.id)
                verify_timeout_result(timed, timeout_state, elapsed)
                report["provider_timeout"] = "passed"
                running = await sandbox.commands.run(
                    "sleep 30", opts=RunCommandOpts(background=True, timeout=timedelta(seconds=25)))
                require(bool(running.id), "interrupt_command_id_missing")
                state = await sandbox.commands.get_command_status(running.id)
                require(state.running is True, "interrupt_fixture_not_running")
                await sandbox.commands.interrupt(running.id)
                await stopped(running.id)
                report["provider_interrupt"] = "passed"
        finally:
            report["cleanup"] = "unconfirmed" if report.get("allocation_attempted") else "not_needed"
            try:
                if sandbox is not None:
                    async with asyncio.timeout(25):
                        await sandbox.destroy()
                    async with asyncio.timeout(25):
                        while True:
                            response = await client.get(f"{url}/{sandbox.id}", headers={HEADER: key})
                            rows = containers_for(label)
                            sidecar_exists = bool(sidecar_id and sidecar_id in docker_lines(
                                "ps", "-aq", "--no-trunc", "--filter", f"id={sidecar_id}"))
                            volume_exists = f"opensandbox-runtime-{sandbox.id}" in docker_lines(
                                "volume", "ls", "-q")
                            if response.status_code == 404 and not rows and not sidecar_exists and not volume_exists:
                                report["cleanup"] = ("observed_resources_absent" if sidecar_id
                                                     else "auxiliary_identity_unconfirmed")
                                break
                            require(response.status_code in (200, 404), "cleanup_readback_failed")
                            await asyncio.sleep(0.5)
                elif report.get("allocation_attempted"):
                    report["cleanup"] = "allocation_uncertain_ttl_reconciliation_required"
            finally:
                await transport.aclose()
        require(created and report["cleanup"] == "observed_resources_absent", "cleanup_unconfirmed")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True, help="Dedicated host's OpenSandbox TOML config")
    parser.add_argument("--image", required=True, help="Pre-pulled, reviewed Python image by digest")
    parser.add_argument("--sdk-wheel", required=True, help="Local published SDK wheel used for lab installation")
    parser.add_argument("--arch", choices=("amd64", "arm64"), required=True)
    parser.add_argument("--canary-ip", required=True, help="Dedicated lab host's private IPv4 address")
    parser.add_argument("--dedicated-lab", action="store_true", required=True,
                        help="Confirm isolated test host without customer workloads")
    args = parser.parse_args()
    report = {"schema": "kws.trusted-fixture.v1", "run_id": uuid.uuid4().hex,
              "sdk_candidate": SDK_VERSION, "status": "failed",
              "production_acceptance": False}
    try:
        asyncio.run(run_fixture(args, report))
        report["status"] = "trusted_fixture_passed"
    except QualificationError as exc:
        report["error"] = str(exc)
    except Exception as exc:
        report["error"] = type(exc).__name__
    except KeyboardInterrupt:
        report["error"] = "interrupted"
    print(json.dumps(report, sort_keys=True))
    return 0 if report["status"] == "trusted_fixture_passed" else 1


if __name__ == "__main__":
    sys.exit(main())
