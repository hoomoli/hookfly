#!/usr/bin/env python3
"""Verify API and event-stream proxy recovery after a Docker DNS address change."""

import argparse
import ipaddress
import json
from pathlib import Path
import subprocess
import tempfile
import time
import urllib.request
import uuid


def docker(*args):
    return subprocess.check_output(["docker", *args], text=True, stderr=subprocess.STDOUT).strip()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image", default="nginxinc/nginx-unprivileged:alpine")
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    prefix = "hookfly-dns-" + uuid.uuid4().hex[:10]
    network, frontend, backend = prefix, prefix + "-web", prefix + "-api"
    paths = ["/api/probe?value=a%2Fb&next=two", "/api/v1/notifications/stream?cursor=one", "/api/v1/changes/stream?cursor=two"]
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    created = []
    network_created = False
    try:
        docker("network", "create", network)
        network_created = True
        info = json.loads(docker("network", "inspect", network))[0]
        subnet = ipaddress.ip_network(info["IPAM"]["Config"][0]["Subnet"])
        with tempfile.TemporaryDirectory(prefix=prefix) as directory:
            fixtures = Path(directory)
            for generation in (1, 2):
                (fixtures / f"backend-{generation}.conf").write_text(
                    'server { listen 8081; default_type text/event-stream; '
                    f'return 200 "{generation} $request_method $request_uri $http_x_probe\\n"; }}\n'
                )
            # Start before the upstream exists: DNS must not be resolved at config load.
            docker("run", "-d", "--pull=missing", "--name", frontend, "--network", network,
                   "--publish", "127.0.0.1::8080", "--env", "HOOKFLY_ADMIN_UPSTREAM=http://backend:8081",
                   "--env", "NGINX_ENVSUBST_FILTER=^HOOKFLY_ADMIN_UPSTREAM$",
                   "--mount", f"type=bind,src={root / 'web/nginx/default.conf.template'},dst=/etc/nginx/templates/default.conf.template,readonly",
                   args.image)
            created.append(frontend)
            port = docker("port", frontend, "8080/tcp").rsplit(":", 1)[1]
            time.sleep(1)
            docker("exec", frontend, "nginx", "-t")
            frontend_id = docker("inspect", "--format", "{{.Id}}", frontend)
            started_at = docker("inspect", "--format", "{{.State.StartedAt}}", frontend)

            def start_backend(generation):
                address = str(subnet.network_address + 10 + generation)
                docker("run", "-d", "--pull=missing", "--name", backend, "--network", network,
                       "--network-alias", "backend", "--ip", address,
                       "--mount", f"type=bind,src={fixtures / f'backend-{generation}.conf'},dst=/etc/nginx/conf.d/default.conf,readonly",
                       "--entrypoint", "nginx", args.image, "-g", "daemon off;")
                created.append(backend)
                return address

            def verify(generation):
                for path in paths:
                    request = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=b"probe", headers={"X-Probe": "preserved"})
                    expected = f"{generation} POST {path} preserved\n"
                    deadline = time.monotonic() + 35
                    last_error = None
                    while time.monotonic() < deadline:
                        try:
                            with opener.open(request, timeout=2) as response:
                                actual = response.read().decode()
                                assert response.headers.get_content_type() == "text/event-stream"
                                assert actual == expected, (actual, expected)
                            break
                        except (OSError, AssertionError) as error:
                            last_error = error
                            time.sleep(1)
                    else:
                        raise AssertionError(f"Generation {generation} did not recover for {path}: {last_error}")

            first = start_backend(1)
            verify(1)
            docker("rm", "-f", backend)
            created.remove(backend)
            second = start_backend(2)
            assert first != second
            verify(2)
            assert docker("inspect", "--format", "{{.Id}}", frontend) == frontend_id
            assert docker("inspect", "--format", "{{.State.StartedAt}}", frontend) == started_at
            print("PASS: API and both event-stream routes recover after backend IP change without frontend restart; methods, query strings and headers preserved.")
    except Exception:
        for name in created:
            print(docker("logs", "--tail", "15", name))
        raise
    finally:
        for name in reversed(created):
            subprocess.run(["docker", "rm", "-f", name], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if network_created:
            subprocess.run(["docker", "network", "rm", network], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


if __name__ == "__main__":
    main()
