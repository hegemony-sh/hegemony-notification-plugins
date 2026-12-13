# SPDX-FileCopyrightText: 2025-2026 Rexonix s.r.o.
# SPDX-FileContributor: Jakub Trávník <jakub.travnik@gmail.com>
#
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Run one target's integration tests against real servers.

Starts the target's server image in Docker on free loopback ports, waits until it
answers, runs the target's tests in ``tests/integration/`` against it, and removes
the containers, whatever the outcome. CI and ``task test:integration:*`` both call
this script, so a run on a laptop is the run CI does.

    uv run python scripts/run_integration.py email --image axllent/mailpit:v1.35.0
    uv run python scripts/run_integration.py webhook
    uv run python scripts/run_integration.py shoutrrr
    uv run python scripts/run_integration.py ntfy --image binwiederhier/ntfy:v2.38.4
    uv run python scripts/run_integration.py gotify --image gotify/server:3.2.0
    uv run python scripts/run_integration.py mattermost --image mattermost/mattermost-preview:12.2.0

Every run makes a throwaway certificate authority and a server certificate for
``localhost`` and ``127.0.0.1`` signed by it. Containers that serve TLS get the
certificate mounted at ``/tls``; the tests get the paths in ``HEGEMONY_IT_TLS_CA``,
``HEGEMONY_IT_TLS_CERT`` and ``HEGEMONY_IT_TLS_KEY``. The tests also run with
``SSL_CERT_FILE`` pointing at the run's CA, as a deployment that adds a private
mail server's CA to the default trust store would; the email tests that set the
transport's own CA setting (``smtp_ca_bundle_ref``) trust public roots only.

Email runs three Mailpit servers: one in plain SMTP without authentication, one
that requires STARTTLS and SMTP AUTH, and one that speaks implicit TLS and
requires SMTP AUTH. The webhook and shoutrrr targets start no container: their
tests run an HTTP(S) receiver of their own (``tests/integration/receiver.py``).
The shoutrrr, ntfy, gotify and mattermost targets need the ``shoutrrr`` binary,
in ``.bin/`` (``task shoutrrr:install``) or on ``PATH``.

Extra arguments after ``--`` go to pytest::

    uv run python scripts/run_integration.py email -- -k starttls
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import uuid
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# SMTP AUTH account of the Mailpit servers that require one. Plainly fake on
# purpose (CONTRIBUTING.md): the servers live only for the run, on loopback.
SMTP_USER = "it-user"
SMTP_PASSWORD = "it-password"
# The ntfy account the tests publish and read with, and Gotify's first admin.
NTFY_USER = "it-ntfy"
NTFY_PASSWORD = "it-ntfy-password"
GOTIFY_ADMIN = "it-admin"
GOTIFY_ADMIN_PASSWORD = "it-admin-password"


@dataclass(frozen=True)
class Instance:
    """One container of a target, published on loopback.

    ``ports`` maps a name to a container port; the tests get each as
    ``HEGEMONY_IT_<ROLE>_<NAME>`` = ``127.0.0.1:<host port>``.
    """

    role: str
    ports: dict[str, int]
    # (port name, path): an HTTP GET there answers 200 once the server is up.
    health: tuple[str, str]
    env: dict[str, str] = field(default_factory=dict)
    command: tuple[str, ...] = ()
    # Run in the container, in order, once it is healthy.
    setup: tuple[tuple[str, ...], ...] = ()
    setup_env: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class Target:
    """What one target starts and which tests run against it."""

    test_path: str
    default_image: str = ""
    instances: tuple[Instance, ...] = ()
    needs_shoutrrr: bool = False
    test_env: dict[str, str] = field(default_factory=dict)
    startup_timeout: float = 60.0


_MAILPIT_TLS = {"MP_SMTP_TLS_CERT": "/tls/tls.crt", "MP_SMTP_TLS_KEY": "/tls/tls.key"}
_MAILPIT_AUTH = {"MP_SMTP_AUTH": f"{SMTP_USER}:{SMTP_PASSWORD}"}

TARGETS: dict[str, Target] = {
    "email": Target(
        test_path="tests/integration/test_email_integration.py",
        default_image="axllent/mailpit:latest",
        instances=(
            Instance(
                role="PLAIN",
                ports={"SMTP": 1025, "API": 8025},
                health=("API", "/livez"),
            ),
            Instance(
                role="STARTTLS",
                ports={"SMTP": 1025, "API": 8025},
                health=("API", "/livez"),
                env={**_MAILPIT_TLS, **_MAILPIT_AUTH, "MP_SMTP_REQUIRE_STARTTLS": "true"},
            ),
            Instance(
                role="TLS",
                ports={"SMTP": 1025, "API": 8025},
                health=("API", "/livez"),
                env={**_MAILPIT_TLS, **_MAILPIT_AUTH, "MP_SMTP_REQUIRE_TLS": "true"},
            ),
        ),
        test_env={"HEGEMONY_IT_SMTP_USER": SMTP_USER, "HEGEMONY_IT_SMTP_PASSWORD": SMTP_PASSWORD},
    ),
    "webhook": Target(
        test_path="tests/integration/test_webhook_integration.py",
        test_env={"HEGEMONY_IT_RECEIVER": "1"},
    ),
    "shoutrrr": Target(
        test_path="tests/integration/test_shoutrrr_integration.py",
        needs_shoutrrr=True,
        test_env={"HEGEMONY_IT_RECEIVER": "1"},
    ),
    "ntfy": Target(
        test_path="tests/integration/test_ntfy_integration.py",
        default_image="binwiederhier/ntfy:latest",
        needs_shoutrrr=True,
        instances=(
            Instance(
                role="NTFY",
                ports={"HTTP": 80},
                health=("HTTP", "/v1/health"),
                command=("serve",),
                env={
                    # Access control on, nothing readable or writable anonymously:
                    # every message the tests read was published with the account.
                    "NTFY_AUTH_FILE": "/tmp/user.db",
                    "NTFY_AUTH_DEFAULT_ACCESS": "deny-all",
                    "NTFY_BASE_URL": "http://localhost",
                },
                setup=(("ntfy", "user", "add", "--role=admin", NTFY_USER),),
                setup_env={"NTFY_PASSWORD": NTFY_PASSWORD},
            ),
        ),
        test_env={"HEGEMONY_IT_NTFY_USER": NTFY_USER, "HEGEMONY_IT_NTFY_PASSWORD": NTFY_PASSWORD},
    ),
    "gotify": Target(
        test_path="tests/integration/test_gotify_integration.py",
        default_image="gotify/server:latest",
        needs_shoutrrr=True,
        instances=(
            Instance(
                role="GOTIFY",
                ports={"HTTP": 80},
                health=("HTTP", "/health"),
                env={
                    "GOTIFY_DEFAULTUSER_NAME": GOTIFY_ADMIN,
                    "GOTIFY_DEFAULTUSER_PASS": GOTIFY_ADMIN_PASSWORD,
                },
            ),
        ),
        test_env={
            "HEGEMONY_IT_GOTIFY_ADMIN": GOTIFY_ADMIN,
            "HEGEMONY_IT_GOTIFY_ADMIN_PASSWORD": GOTIFY_ADMIN_PASSWORD,
        },
    ),
    "mattermost": Target(
        test_path="tests/integration/test_mattermost_integration.py",
        # The all-in-one image (server and its PostgreSQL in one container); the
        # API under test is the same as in a production deployment.
        default_image="mattermost/mattermost-preview:latest",
        needs_shoutrrr=True,
        instances=(
            Instance(
                role="MATTERMOST",
                ports={"HTTP": 8065},
                health=("HTTP", "/api/v4/system/ping"),
                env={"MM_SERVICESETTINGS_ENABLEINCOMINGWEBHOOKS": "true"},
            ),
        ),
        # The first start initializes the database and loads plugins.
        startup_timeout=300.0,
    ),
}


def _docker(*args: str, capture: bool = False) -> str:
    result = subprocess.run(
        ["docker", *args],
        check=True,
        text=True,
        stdout=subprocess.PIPE if capture else None,
    )
    return (result.stdout or "").strip()


def _host_port(container: str, container_port: int) -> int:
    ports = json.loads(
        _docker("inspect", "--format", "{{json .NetworkSettings.Ports}}", container, capture=True)
    )
    for binding in ports.get(f"{container_port}/tcp") or []:
        if binding.get("HostIp") in ("127.0.0.1", "0.0.0.0", ""):
            return int(binding["HostPort"])
    raise RuntimeError(f"container {container} publishes no port for {container_port}/tcp")


def _openssl(*args: str) -> None:
    subprocess.run(["openssl", *args], check=True, capture_output=True)


def make_certificates(directory: Path) -> dict[str, Path]:
    """A throwaway CA and a server certificate it signs for localhost, valid two days.

    The extensions are the ones Python's strict verification (the default from
    3.13) asks for, so a client that verifies normally accepts the chain.
    """
    ca_key, ca_cert = directory / "ca.key", directory / "ca.crt"
    key, csr, cert = directory / "tls.key", directory / "tls.csr", directory / "tls.crt"
    _openssl(
        "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2",
        "-subj", "/CN=Hegemony integration test CA",
        "-addext", "basicConstraints=critical,CA:TRUE",
        "-addext", "keyUsage=critical,keyCertSign,cRLSign",
        "-addext", "subjectKeyIdentifier=hash",
        "-keyout", str(ca_key), "-out", str(ca_cert),
    )  # fmt: skip
    _openssl(
        "req", "-newkey", "rsa:2048", "-nodes", "-subj", "/CN=localhost",
        "-keyout", str(key), "-out", str(csr),
    )  # fmt: skip
    extensions = directory / "server.ext"
    extensions.write_text(
        "basicConstraints=critical,CA:FALSE\n"
        "keyUsage=critical,digitalSignature,keyEncipherment\n"
        "extendedKeyUsage=serverAuth\n"
        "subjectKeyIdentifier=hash\n"
        "authorityKeyIdentifier=keyid,issuer\n"
        "subjectAltName=DNS:localhost,IP:127.0.0.1\n"
    )
    _openssl(
        "x509", "-req", "-in", str(csr), "-CA", str(ca_cert), "-CAkey", str(ca_key),
        "-CAcreateserial", "-days", "2", "-sha256", "-extfile", str(extensions),
        "-out", str(cert),
    )  # fmt: skip
    # The servers may run as a user other than ours; the key is made for this run only.
    key.chmod(0o644)
    directory.chmod(0o755)
    return {"ca": ca_cert, "cert": cert, "key": key}


def _wait_healthy(url: str, timeout_s: float) -> None:
    deadline = time.monotonic() + timeout_s
    last_error = "no answer"
    # Loopback: never through a proxy the environment may set.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    while time.monotonic() < deadline:
        try:
            with opener.open(url, timeout=2) as response:
                if response.status == 200:
                    return
                last_error = f"HTTP {response.status}"
        except (urllib.error.URLError, ConnectionError, TimeoutError, OSError) as e:
            last_error = str(e)
        time.sleep(0.5)
    raise RuntimeError(f"server at {url} did not become healthy in {timeout_s:.0f}s: {last_error}")


def _start(
    name: str, instance: Instance, image: str, tls_dir: Path, timeout_s: float
) -> dict[str, str]:
    """Start one instance, wait for it and run its setup; return the tests' variables."""
    env_args = [arg for k, v in instance.env.items() for arg in ("-e", f"{k}={v}")]
    publish = [
        arg for port in instance.ports.values() for arg in ("--publish", f"127.0.0.1::{port}")
    ]
    print(f"Starting {image} as {name}", flush=True)
    _docker(
        "run",
        # No --rm: a server that exits at startup must keep its log until the
        # failure path has printed it; the caller removes the container.
        "--detach",
        "--name",
        name,
        # Loopback only, on ports Docker picks: nothing outside the host reaches
        # the server, and parallel runs do not collide.
        *publish,
        "--volume",
        f"{tls_dir}:/tls:ro",
        *env_args,
        image,
        *instance.command,
        capture=True,
    )
    variables = {
        f"HEGEMONY_IT_{instance.role}_{port_name}": (
            f"127.0.0.1:{_host_port(name, container_port)}"
        )
        for port_name, container_port in instance.ports.items()
    }
    health_port, health_path = instance.health
    address = variables[f"HEGEMONY_IT_{instance.role}_{health_port}"]
    _wait_healthy(f"http://{address}{health_path}", timeout_s)
    setup_env = [arg for k, v in instance.setup_env.items() for arg in ("-e", f"{k}={v}")]
    for command in instance.setup:
        # Not _docker(): its error would print the command's output.
        result = subprocess.run(
            ["docker", "exec", *setup_env, name, *command],
            check=False,
            capture_output=True,
            text=True,
        )
        if result.returncode != 0:
            raise RuntimeError(f"setup {command[:2]} failed in {name}: {result.stderr[-300:]}")
    print(f"{image} is up as {instance.role} at {variables}", flush=True)
    return variables


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("target", choices=sorted(TARGETS))
    parser.add_argument(
        "--image", help="server image to test against (default: the target's latest)"
    )
    parser.add_argument(
        "--startup-timeout",
        type=float,
        default=None,
        help="seconds to wait for each server (default: the target's own, 60 for most)",
    )
    # Split off what follows "--" by hand: with a "*" positional, argparse before
    # Python 3.13 rejects "--image X -- -k name" as unrecognized arguments.
    argv = sys.argv[1:] if argv is None else argv
    pytest_args: list[str] = []
    if "--" in argv:
        split = argv.index("--")
        argv, pytest_args = argv[:split], argv[split + 1 :]
    args = parser.parse_args(argv)

    target = TARGETS[args.target]
    if args.image and not target.instances:
        parser.error(f"{args.target} starts no container, so it takes no --image")
    image = args.image or target.default_image
    timeout_s = target.startup_timeout if args.startup_timeout is None else args.startup_timeout
    # Where scripts/install_shoutrrr.py puts the binary, ahead of the rest of PATH.
    os.environ["PATH"] = f"{ROOT / '.bin'}{os.pathsep}{os.environ.get('PATH', '')}"
    if target.needs_shoutrrr and shutil.which("shoutrrr") is None:
        print(
            "shoutrrr is not on PATH: install it with `task shoutrrr:install`",
            file=sys.stderr,
        )
        return 2

    run_id = uuid.uuid4().hex[:8]
    containers: list[str] = []
    with tempfile.TemporaryDirectory(prefix="hegemony-it-tls-") as tls_name:
        tls_dir = Path(tls_name)
        certificates = make_certificates(tls_dir)
        test_env = {
            **os.environ,
            **target.test_env,
            "HEGEMONY_IT_TLS_CA": str(certificates["ca"]),
            "HEGEMONY_IT_TLS_CERT": str(certificates["cert"]),
            "HEGEMONY_IT_TLS_KEY": str(certificates["key"]),
            # Clients that use the default trust store (the email transport) trust
            # the run's CA, and only it: nothing in a run leaves the host.
            "SSL_CERT_FILE": str(certificates["ca"]),
        }
        if image:
            test_env["HEGEMONY_IT_IMAGE"] = image
        try:
            for instance in target.instances:
                name = f"hegemony-it-notify-{args.target}-{instance.role.lower()}-{run_id}"
                containers.append(name)
                test_env.update(_start(name, instance, image, tls_dir, timeout_s))
            result = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "pytest",
                    target.test_path,
                    "-v",
                    "--tb=short",
                    *pytest_args,
                ],
                cwd=ROOT,
                env=test_env,
                check=False,
            )
            return result.returncode
        except Exception:
            # The server's own log is the first thing to read when it never came up.
            for name in containers:
                subprocess.run(["docker", "logs", "--tail", "50", name], check=False)
            raise
        finally:
            for name in containers:
                subprocess.run(
                    ["docker", "rm", "--force", "--volumes", name], check=False, capture_output=True
                )


if __name__ == "__main__":
    sys.exit(main())
