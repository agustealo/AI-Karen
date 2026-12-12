"""Generate a minimal lab-only egress recipe from exact upstream source."""
from __future__ import annotations

import argparse
import hashlib
from pathlib import Path
import re
import subprocess

SOURCE = "380db891f9aa135b237a4dcc77fb95cd75394e71"
DOCKER_BLOB = "8b4b74c1f63741484004798a55ca1247f1d64477"
MAIN_BLOB = "0458903fe2af1b4fc831fc630c42f8008e624d9a"
GO_MOD_BLOB = "4c8a4bf8341d5c6215ff89cab71cb60a00a0bac5"
REDIRECT_BLOB = "15b0b631cd651293e13a3faf8cd08deffff7739d"
HERE = Path(__file__).resolve().parent


def verify_blob(path: Path, expected: str) -> str:
    data = path.read_bytes()
    blob = hashlib.sha1(f"blob {len(data)}\0".encode() + data).hexdigest()
    if blob != expected:
        raise ValueError("unexpected upstream blob")
    return data.decode("utf-8")


def replace_once(text: str, old: str, new: str) -> str:
    if text.count(old) != 1:
        raise ValueError("upstream source boundary changed")
    return text.replace(old, new)


def native_redirect_cleanup(source: str) -> str:
    """Keep native cleanup; omit legacy command removal only for native mode."""
    return replace_once(
        source, '\trules := dnsRedirectRules(port, exemptDst, "-D")\n',
        '\tif redirectBackend() == backendNft {\n'
        '\t\treturn\n'
        '\t}\n'
        '\trules := dnsRedirectRules(port, exemptDst, "-D")\n',
    )


def base(ref: str, repo: str) -> str:
    if not re.fullmatch(r"(?:docker.io/(?:library/)?)?" + repo + r"@sha256:[a-f0-9]{64}", ref):
        raise ValueError("invalid base image identity")
    return ref


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--source", type=Path, required=True)
    p.add_argument("--builder", required=True)
    p.add_argument("--runtime", required=True)
    a = p.parse_args()
    actual = subprocess.check_output(["git", "-C", str(a.source), "rev-parse", "HEAD"], text=True).strip()
    if actual != SOURCE:
        raise ValueError("upstream revision mismatch")
    egress = a.source / "components/egress"
    original = verify_blob(egress / "Dockerfile", DOCKER_BLOB)
    verify_blob(egress / "go.mod", GO_MOD_BLOB)
    main_source = verify_blob(egress / "main.go", MAIN_BLOB)
    main_source = replace_once(main_source, "func main() {\n",
        'func main() {\n\tif err := validateKarenBasicProfile(os.Getenv); err != nil {\n'
        '\t\tfmt.Fprintln(os.Stderr, "karen-basic-profile rejected:", err)\n\t\tos.Exit(78)\n\t}\n')
    # Reduced profile: the proxy's privileged SO_MARK authorizes its own
    # upstream DNS. Never merge resolver addresses into workload policy.
    # This single input feeds both setupNft and startPolicyServer.
    main_source = replace_once(main_source, "\tallowIPs := allowIps()\n",
                               "\tvar allowIPs []netip.Addr\n")
    (egress / "main.go").write_text(main_source, encoding="utf-8")
    # The strict lab profile admits only native nft redirects in fresh lab
    # namespaces. Do not invoke legacy xtables removal on graceful shutdown.
    redirect_path = egress / "pkg/iptables/redirect.go"
    redirect_source = verify_blob(redirect_path, REDIRECT_BLOB)
    redirect_source = native_redirect_cleanup(redirect_source)
    redirect_path.write_text(redirect_source, encoding="utf-8")
    for name in ("karen_basic_profile.go", "karen_basic_profile_test.go"):
        (egress / name).write_bytes((HERE / name).read_bytes())
    delimiter = "\nFROM debian:bookworm-slim\n"
    if original.count(delimiter) != 1:
        raise ValueError("upstream builder boundary changed")
    stage = original.split(delimiter)[0]
    stage = replace_once(stage, "FROM golang:1.26.11-bookworm AS builder",
                         "FROM " + base(a.builder, "golang") + " AS builder")
    stage = replace_once(stage, "COPY components/egress ./\n",
                         "COPY components/egress ./\n"
                         "RUN GOFLAGS= go get golang.org/x/net@v0.62.0 && go mod verify "
                         "&& test \"$(go list -m -f '{{.Version}}' golang.org/x/net)\" = v0.62.0 "
                         "&& go list -m all\n"
                         "RUN go test -mod=readonly -run '^TestKarenBasicProfile$' -count=1 -v .\n")
    (egress / "karen_remove_mount.sh").write_bytes((HERE / "remove_mount.sh").read_bytes())
    runtime = """
FROM """ + base(a.runtime, "debian") + """
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \\
    nftables ca-certificates libzstd1=1.5.7+dfsg-1+deb13u1 libc6=2.41-12+deb13u6 libc-bin=2.41-12+deb13u6 \\
    && rm -rf /var/lib/apt/lists/*
COPY components/egress/karen_remove_mount.sh /tmp/karen_remove_mount.sh
RUN sh /tmp/karen_remove_mount.sh && rm /tmp/karen_remove_mount.sh
COPY --from=builder /out/egress /opt/opensandbox-egress/egress
COPY --from=builder /out/opensandbox-supervisor /opt/opensandbox-egress/supervisor
COPY --from=builder /out/egress-trace /opt/opensandbox-egress/egress-trace
COPY components/egress/third_party /opt/opensandbox-egress/licenses
COPY LICENSE /opt/opensandbox-egress/licenses/upstream-LICENSE
COPY components/egress/scripts/cleanup.sh /opt/opensandbox-egress/cleanup.sh
RUN chmod 0755 /opt/opensandbox-egress/cleanup.sh \\
    && ln -s /opt/opensandbox-egress/egress /egress \\
    && ln -s /opt/opensandbox-egress/egress-trace /usr/local/bin/egress-trace
# Lab-only native redirect profile; no automatic xtables fallback.
ENV OPENSANDBOX_EGRESS_REDIRECT_BACKEND=nft
# Lab-only entrypoint: no restart supervisor until restart-fence proof exists.
ENTRYPOINT ["/opt/opensandbox-egress/egress"]
"""
    (egress / "Dockerfile.karen-basic").write_text(stage + "\n" + runtime, encoding="utf-8")


if __name__ == "__main__":
    main()
