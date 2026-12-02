#!/usr/bin/env python3
"""Pre-flight checker for rebuilding CVAT Docker images (cvat/server:dev & cvat/ui:dev).

Verifies:
1. Docker daemon, Buildx, Compose, and free disk space.
2. Required source/build files in the repository root.
3. Base images (BuildKit manifest resolution + TLS) and cached sidecar images.
4. Host HTTPS reachability & TLS certificate trust across all build endpoints
   (prints the intercepting certificate issuer on x509 failures).
5. Unmounted clean-container DNS + TLS trust (catches host-only custom CA setups
   where `docker pull` works but in-container `RUN curl/pip/yarn` fails).
"""

from __future__ import annotations

import argparse
import concurrent.futures
import os
import shutil
import socket
import ssl
import subprocess
import sys
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
MIN_FREE_DISK_GB = 15.0

BASE_IMAGES: list[tuple[str, str, str]] = [
    ("all", "BuildKit syntax frontend", "docker/dockerfile:1"),
    ("server", "Server build & runtime base", "ubuntu:24.04"),
    ("server", "Smokescreen builder", "golang:1.27.1"),
    ("ui", "UI builder", "node:lts-slim"),
    ("ui", "UI runtime", "nginxinc/nginx-unprivileged:1.31.6-alpine3.24-slim"),
]

SIDECAR_IMAGES: list[str] = [
    "postgres:15-alpine",
    "redis:7.2.17-alpine",
    "apache/kvrocks:2.15.0",
    "traefik:v3.6",
    "openpolicyagent/opa:1.12.2",
    "clickhouse/clickhouse-server:23.11-alpine",
    "timberio/vector:0.26.0-alpine",
    "grafana/grafana-oss:10.1.2",
]

REQUIRED_FILES: list[tuple[str, str]] = [
    ("all", "docker-compose.yml"),
    ("all", "docker-compose.dev.yml"),
    ("server", "Dockerfile"),
    ("server", "cvat/requirements/production.txt"),
    ("server", "utils/dataset_manifest/requirements.txt"),
    ("ui", "Dockerfile.ui"),
    ("ui", "package.json"),
    ("ui", "yarn.lock"),
]

ENDPOINTS: list[tuple[str, str, str, str]] = [
    ("all", "Docker Registry", "registry-1.docker.io", "https://registry-1.docker.io/v2/"),
    ("all", "Docker Auth", "auth.docker.io", "https://auth.docker.io/token?service=registry.docker.io"),
    ("server", "Ubuntu Archive", "archive.ubuntu.com", "https://archive.ubuntu.com/ubuntu/"),
    ("server", "Ubuntu Security", "security.ubuntu.com", "https://security.ubuntu.com/ubuntu/"),
    ("server", "GitHub", "github.com", "https://github.com/"),
    (
        "server",
        "GitHub Codeload",
        "codeload.github.com",
        "https://codeload.github.com/cisco/openh264/tar.gz/refs/tags/v2.6.0",
    ),
    ("server", "FFmpeg Releases", "ffmpeg.org", "https://ffmpeg.org/releases/"),
    ("server", "PyPI Index", "pypi.org", "https://pypi.org/simple/"),
    ("server", "PythonHosted", "files.pythonhosted.org", "https://files.pythonhosted.org/"),
    ("server", "Go Module Proxy", "proxy.golang.org", "https://proxy.golang.org/"),
    ("server", "Go Checksum DB", "sum.golang.org", "https://sum.golang.org/"),
    ("ui", "npm Registry", "registry.npmjs.org", "https://registry.npmjs.org/corepack"),
    ("ui", "Yarn Registry", "repo.yarnpkg.com", "https://repo.yarnpkg.com/"),
]


@dataclass
class CheckResult:
    ok: bool
    name: str
    detail: str
    warn: bool = False


def matches_target(scope: str, target: str) -> bool:
    return target == "all" or scope in ("all", target)


def run_cmd(cmd: list[str], timeout: int = 15) -> tuple[int, str, str]:
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        return proc.returncode, proc.stdout.strip(), proc.stderr.strip()
    except FileNotFoundError:
        return 127, "", f"command not found: {cmd[0]}"
    except subprocess.TimeoutExpired:
        return 124, "", f"timed out after {timeout}s"


def inspect_unverified_cert_issuer(host: str, timeout: int) -> str:
    if shutil.which("openssl"):
        try:
            proc = subprocess.run(
                ["openssl", "s_client", "-connect", f"{host}:443", "-servername", host],
                input="",
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
            )
            lines = [
                ln.strip()
                for ln in (proc.stdout + "\n" + proc.stderr).splitlines()
                if ln.strip().startswith(("depth=", "verify error:", "subject=", "issuer="))
            ]
            if lines:
                return "; ".join(lines[:4])
        except Exception:
            pass

    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    try:
        with socket.create_connection((host, 443), timeout=timeout) as sock:
            with ctx.wrap_socket(sock, server_hostname=host) as ssock:
                der = ssock.getpeercert(binary_form=True) or b""
                ascii_runs = "".join(chr(b) if 32 <= b < 127 else " " for b in der)
                parts = [p.strip() for p in ascii_runs.split("  ") if len(p.strip()) >= 4]
                return " | ".join(parts[:5])
    except Exception as exc:
        return f"socket error: {exc}"


def probe_https(label: str, host: str, url: str, timeout: int) -> CheckResult:
    req = urllib.request.Request(url, method="HEAD", headers={"User-Agent": "cvat-rebuild-check/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return CheckResult(True, f"{label} ({host})", f"TLS OK, HTTP {resp.status}")
    except urllib.error.HTTPError as err:
        # 401/403/404/405 proves DNS + TCP + verified TLS handshake succeeded
        return CheckResult(True, f"{label} ({host})", f"TLS OK, HTTP {err.code}")
    except Exception as err:
        cert_info = inspect_unverified_cert_issuer(host, timeout)
        return CheckResult(False, f"{label} ({host})", f"{err} [{cert_info}]")


def print_section(title: str) -> None:
    print(f"\n=== {title} ===")


def print_result(res: CheckResult) -> None:
    tag = "WARN" if (res.ok and res.warn) else ("PASS" if res.ok else "FAIL")
    print(f"[{tag}] {res.name:<48} {res.detail}")


def check_tooling_and_disk(timeout: int) -> tuple[list[CheckResult], set[str]]:
    results: list[CheckResult] = []
    cached_images: set[str] = set()

    rc, out, err = run_cmd(
        ["docker", "info", "--format", "{{.DockerRootDir}}|{{.HTTPProxy}}|{{.HTTPSProxy}}"],
        timeout=timeout,
    )
    if rc != 0:
        results.append(CheckResult(False, "Docker daemon", err or "unreachable"))
        return results, cached_images

    parts = out.split("|")
    docker_root = parts[0] if parts else "/var/lib/docker"
    d_http_proxy = parts[1] if len(parts) > 1 else ""
    d_https_proxy = parts[2] if len(parts) > 2 else ""
    results.append(CheckResult(True, "Docker daemon", f"running (root={docker_root})"))

    for label, cmd in [
        ("Docker Compose", ["docker", "compose", "version", "--short"]),
        ("Docker Buildx", ["docker", "buildx", "version"]),
    ]:
        c_rc, c_out, c_err = run_cmd(cmd, timeout=timeout)
        results.append(CheckResult(c_rc == 0, label, c_out if c_rc == 0 else c_err))

    # Disk space check on repo root (and Docker root if readable)
    checked_devs: set[int] = set()
    for label, path_str in [("Workspace disk", str(REPO_ROOT)), ("Docker root disk", docker_root)]:
        p = Path(path_str)
        probe_path = p if p.exists() else p.parent
        try:
            st = probe_path.stat()
            if st.st_dev in checked_devs:
                continue
            checked_devs.add(st.st_dev)
            usage = shutil.disk_usage(probe_path)
            free_gb = usage.free / (1024**3)
            ok = free_gb >= MIN_FREE_DISK_GB
            results.append(
                CheckResult(
                    ok,
                    f"{label} ({probe_path})",
                    f"{free_gb:.1f} GB free (recommended >= {MIN_FREE_DISK_GB:.0f} GB)",
                )
            )
        except PermissionError:
            continue

    # Proxy consistency check
    env_proxies = {
        k: os.environ[k]
        for k in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy")
        if os.environ.get(k)
    }
    if env_proxies or d_http_proxy or d_https_proxy:
        detail = f"daemon=({d_http_proxy or '-'}, {d_https_proxy or '-'}), env={env_proxies or 'none'}"
        results.append(CheckResult(True, "Proxy configuration", detail, warn=True))

    rc_img, out_img, _ = run_cmd(
        ["docker", "image", "ls", "--format", "{{.Repository}}:{{.Tag}}"],
        timeout=timeout,
    )
    if rc_img == 0 and out_img:
        cached_images = {line.strip() for line in out_img.splitlines() if line.strip()}

    return results, cached_images


def check_repo_files(target: str) -> list[CheckResult]:
    results: list[CheckResult] = []
    for scope, rel_path in REQUIRED_FILES:
        if not matches_target(scope, target):
            continue
        full = REPO_ROOT / rel_path
        results.append(CheckResult(full.is_file(), f"File: {rel_path}", "present" if full.is_file() else "MISSING"))
    return results


def check_images(target: str, cached_images: set[str], timeout: int) -> list[CheckResult]:
    results: list[CheckResult] = []

    def check_base(item: tuple[str, str, str]) -> CheckResult:
        _, role, image = item
        is_cached = image in cached_images
        rc, _, err = run_cmd(["docker", "buildx", "imagetools", "inspect", image], timeout=timeout)
        cache_state = "cached locally" if is_cached else "not cached"
        if rc == 0:
            return CheckResult(True, f"Base: {image}", f"{role} ({cache_state}, registry TLS & manifest OK)")
        if is_cached:
            return CheckResult(
                True,
                f"Base: {image}",
                f"{role} (cached locally, but registry check failed: {err.splitlines()[-1] if err else 'err'})",
                warn=True,
            )
        short_err = err.splitlines()[-1] if err else "manifest lookup failed"
        return CheckResult(False, f"Base: {image}", f"{role} ({cache_state}; {short_err})")

    scoped_bases = [b for b in BASE_IMAGES if matches_target(b[0], target)]
    with concurrent.futures.ThreadPoolExecutor(max_workers=5) as pool:
        results.extend(pool.map(check_base, scoped_bases))

    missing_sidecars = [img for img in SIDECAR_IMAGES if img not in cached_images]
    if not missing_sidecars:
        results.append(
            CheckResult(True, f"Sidecar images ({len(SIDECAR_IMAGES)})", "all cached locally")
        )
    else:
        for img in missing_sidecars:
            rc, _, err = run_cmd(["docker", "buildx", "imagetools", "inspect", img], timeout=timeout)
            results.append(
                CheckResult(
                    rc == 0,
                    f"Sidecar: {img}",
                    "not cached, pullable from registry" if rc == 0 else f"not cached & blocked: {err}",
                )
            )
    return results


def check_container_tls(target: str, cached_images: set[str], timeout: int) -> list[CheckResult]:
    probe_urls = [url for scope, _, _, url in ENDPOINTS if matches_target(scope, target)]

    # Pick a cached image with python3 or curl so we don't pull anything for this test
    python_candidates = ["python:3.10-slim", "cvat/server:dev"]
    chosen_image = next((img for img in python_candidates if img in cached_images), None)
    if not chosen_image:
        return [
            CheckResult(
                True,
                "Clean-container TLS probe",
                "skipped (no cached python/cvat image available yet)",
                warn=True,
            )
        ]

    py_bin = "/opt/venv/bin/python" if chosen_image == "cvat/server:dev" else "python3"
    inline_script = (
        "import concurrent.futures, sys, time, urllib.request, urllib.error\n"
        f"TIMEOUT = {max(timeout, 12)}\n"
        "def check(u):\n"
        "    last_err = None\n"
        "    for attempt in range(2):\n"
        "        req = urllib.request.Request(u, method='HEAD', headers={'User-Agent': 'curl/8.0'})\n"
        "        try:\n"
        "            urllib.request.urlopen(req, timeout=TIMEOUT)\n"
        "            return None\n"
        "        except urllib.error.HTTPError:\n"
        "            return None\n"
        "        except Exception as e:\n"
        "            last_err = e\n"
        "            time.sleep(0.5)\n"
        "    return f'{u} -> {last_err}'\n"
        "with concurrent.futures.ThreadPoolExecutor(max_workers=8) as p:\n"
        "    failed = [r for r in p.map(check, sys.argv[1:]) if r]\n"
        "if failed:\n"
        "    print(f'{len(failed)}/{len(sys.argv)-1} failed (e.g. {failed[0]})')\n"
        "    sys.exit(1)\n"
        "print(f'all {len(sys.argv) - 1} endpoints verified with container-default CAs')\n"
    )
    cmd = [
        "docker",
        "run",
        "--rm",
        "--entrypoint",
        py_bin,
        chosen_image,
        "-c",
        inline_script,
        *probe_urls,
    ]
    rc, out, err = run_cmd(cmd, timeout=max(timeout * 4, 45))
    detail = out if rc == 0 else (out or err or "container TLS probe failed")
    return [CheckResult(rc == 0, f"Container TLS & DNS ({chosen_image})", detail)]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--target",
        choices=["all", "server", "ui"],
        default="all",
        help="Check requirements for building all images, server only, or ui only (default: all).",
    )
    parser.add_argument(
        "--skip-container-check",
        action="store_true",
        help="Skip ephemeral `docker run` TLS check.",
    )
    parser.add_argument(
        "--timeout",
        type=int,
        default=10,
        help="Per-check network/command timeout in seconds (default: 10).",
    )
    args = parser.parse_args()

    all_results: list[CheckResult] = []

    print_section("1. Docker Daemon, Tooling & Disk")
    tooling_results, cached_images = check_tooling_and_disk(args.timeout)
    for r in tooling_results:
        print_result(r)
    all_results.extend(tooling_results)

    print_section(f"2. Repository Build Files (target={args.target})")
    file_results = check_repo_files(args.target)
    for r in file_results:
        print_result(r)
    all_results.extend(file_results)

    if any(not r.ok and r.name == "Docker daemon" for r in tooling_results):
        print("\nABORTED: Docker daemon is not reachable.")
        return 1

    print_section(f"3. Base & Sidecar Images via BuildKit (target={args.target})")
    image_results = check_images(args.target, cached_images, args.timeout)
    for r in image_results:
        print_result(r)
    all_results.extend(image_results)

    print_section(f"4. Host Outbound HTTPS & TLS Trust (target={args.target})")
    scoped_endpoints = [ep for ep in ENDPOINTS if matches_target(ep[0], args.target)]
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        ep_results = list(
            pool.map(lambda ep: probe_https(ep[1], ep[2], ep[3], args.timeout), scoped_endpoints)
        )
    for r in ep_results:
        print_result(r)
    all_results.extend(ep_results)

    if not args.skip_container_check:
        print_section(f"5. In-Container Outbound DNS & TLS Trust (target={args.target})")
        cont_results = check_container_tls(args.target, cached_images, args.timeout)
        for r in cont_results:
            print_result(r)
        all_results.extend(cont_results)

    failures = [r for r in all_results if not r.ok]
    warnings = [r for r in all_results if r.ok and r.warn]

    print("\n" + "=" * 72)
    if failures:
        print(f"RESULT: NOT READY ({len(failures)} failed, {len(warnings)} warnings)")
        combined = "\n".join(f.detail for f in failures)
        if "VG-AuthenticationRequired" in combined or "mwg-internal" in combined:
            print(
                "DIAGNOSIS: Network Web Gateway requires authentication "
                "(401 VG-AuthenticationRequired via 10.148.254.11:9090 / CN=Vingroup Web Gateway).\n"
                "           Open a browser to complete gateway login, then re-run this script."
            )
        elif "CERTIFICATE_VERIFY_FAILED" in combined or "unknown authority" in combined:
            print(
                "DIAGNOSIS: Outbound HTTPS is intercepted by an untrusted TLS proxy CA.\n"
                "           Authenticate/bypass the gateway or install its Root CA on host + Dockerfiles."
            )
        for f in failures[:8]:
            print(f"  - {f.name}: {f.detail.splitlines()[0][:140]}")
        if len(failures) > 8:
            print(f"  ... and {len(failures) - 8} more failed checks (see sections above).")
        return 1

    print(f"RESULT: READY TO REBUILD ({len(all_results)} checks passed, {len(warnings)} warnings)")
    if args.target == "ui":
        print(
            "Run: docker compose -p cvat --project-directory "
            f"{REPO_ROOT} -f docker-compose.yml -f docker-compose.dev.yml "
            "-f features/airgap/docker-compose.nobuild.yml up -d --build cvat_ui"
        )
    else:
        svc = " cvat_server" if args.target == "server" else ""
        print(
            "Run: docker compose -p cvat --project-directory "
            f"{REPO_ROOT} -f docker-compose.yml -f docker-compose.dev.yml up -d --build{svc}"
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())

