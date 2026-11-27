#!/usr/bin/env python3
"""Serve a network resource management panel."""

import hashlib
import ipaddress
import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from traffic import TrafficError, TrafficManager, validate_target


ROOT = Path(__file__).resolve().parent
MAX_BODY = 16384
DNS_LABEL = re.compile(r"^[a-z0-9](?:[-a-z0-9]*[a-z0-9])?$")
DNS_SUBDOMAIN = re.compile(r"^[a-z0-9](?:[-a-z0-9.]*[a-z0-9])?$")
RESOURCE_TYPES = {
    "/api/network-attachment-definitions": (
        "network-attachment-definitions.k8s.cni.cncf.io", "NetworkAttachmentDefinition",
    ),
    "/api/connect-network-definitions": (
        "connectnetworkdefinitions.connect.eda.nokia.com", "ConnectNetworkDefinition",
    ),
    "/api/deployments": ("deployments.apps", "Deployment"),
}


def origin(value):
    parsed = urlsplit(value)
    if (
        parsed.scheme not in ("http", "https")
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path not in ("", "/")
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError("Origins must be an http(s) URL without a path, credentials, query, or fragment.")
    try:
        parsed.port
    except ValueError as exc:
        raise ValueError("Invalid origin port.") from exc
    return f"{parsed.scheme}://{parsed.netloc}"


def field(data, name, max_length):
    if not isinstance(data, dict):
        raise ValueError("The request must be a JSON object.")
    value = data.get(name)
    if not isinstance(value, str) or not value.strip() or len(value) > max_length:
        raise ValueError(f"{name} must be a non-empty string of at most {max_length} characters.")
    return value.strip()


def resource_namespace(data):
    namespace = field(data, "namespace", 63)
    if not DNS_LABEL.fullmatch(namespace):
        raise ValueError("namespace must be a lowercase Kubernetes DNS label.")
    return namespace


def resource_metadata(data):
    namespace = resource_namespace(data)
    name = field(data, "name", 253)
    if not DNS_SUBDOMAIN.fullmatch(name) or any(
        len(label) > 63 or not DNS_LABEL.fullmatch(label) for label in name.split(".")
    ):
        raise ValueError("name must be a lowercase Kubernetes DNS subdomain.")
    return {"name": name, "namespace": namespace}


def make_manifest(data):
    metadata = resource_metadata(data)
    name = metadata["name"]
    master = field(data, "master", 15)
    mode = field(data, "mode", 20)
    ip_range = field(data, "range", 64)
    gateway = field(data, "gateway", 45)
    if not re.fullmatch(r"[a-zA-Z0-9_.-]+", master) or master in (".", ".."):
        raise ValueError("master must be a valid network interface name.")
    if mode not in ("bridge", "private", "vepa", "passthru"):
        raise ValueError("mode must be bridge, private, vepa, or passthru.")
    try:
        network = ipaddress.ip_network(ip_range, strict=False)
        gateway_address = ipaddress.ip_address(gateway)
    except ValueError as exc:
        raise ValueError("range must be a CIDR and gateway must be an IP address.") from exc
    if "/" not in ip_range or gateway_address not in network:
        raise ValueError("gateway must belong to the CIDR range.")
    config = {
        "cniVersion": "0.3.1",
        "name": name,
        "type": "macvlan",
        "master": master,
        "mode": mode,
        "ipam": {"type": "whereabouts", "range": ip_range, "gateway": gateway},
    }
    return {
        "apiVersion": "k8s.cni.cncf.io/v1",
        "kind": "NetworkAttachmentDefinition",
        "metadata": metadata,
        "spec": {"config": json.dumps(config, separators=(",", ":"))},
    }


def make_connect_manifest(data):
    metadata = resource_metadata(data)
    subnets = data.get("subnets")
    if not isinstance(subnets, list) or not subnets:
        raise ValueError("At least one subnet is required.")
    validated_subnets = []
    for subnet in subnets:
        name = field(subnet, "name", 253)
        bridge = subnet.get("linkedBridgeDomain", "")
        if not isinstance(bridge, str) or len(bridge) > 253:
            raise ValueError("linkedBridgeDomain must be a string of at most 253 characters.")
        bridge = bridge.strip()
        references = subnet.get("networkAttachmentDefinitions")
        if not isinstance(references, list) or not references:
            raise ValueError("Each subnet requires at least one network attachment definition.")
        attachments = []
        for reference in references:
            if not isinstance(reference, str) or reference.count("/") != 1:
                raise ValueError("Network attachment references must use namespace/name.")
            namespace, ref_name = reference.split("/")
            ref = resource_metadata({"namespace": namespace, "name": ref_name})
            attachments.append({"name": f'{ref["namespace"]}/{ref["name"]}'})
        validated_subnet = {
            "name": name,
            "networkAttachmentDefinitions": attachments,
        }
        if bridge:
            validated_subnet["linkedBridgeDomain"] = bridge
        validated_subnets.append(validated_subnet)
    return {
        "apiVersion": "connect.eda.nokia.com/v1",
        "kind": "ConnectNetworkDefinition",
        "metadata": metadata,
        "spec": {"subnets": validated_subnets},
    }


def make_deployment_manifest(data):
    metadata = resource_metadata(data)
    name = metadata["name"]
    project = field(data, "project", 63)
    if not re.fullmatch(r"[a-zA-Z0-9](?:[-a-zA-Z0-9_.]*[a-zA-Z0-9])?", project):
        raise ValueError("project must be a valid Kubernetes label value.")
    replicas = data.get("replicas")
    if type(replicas) is not int or not 0 <= replicas <= 2147483647:
        raise ValueError("replicas must be an integer between 0 and 2147483647.")
    container_name = field(data, "containerName", 63)
    if not DNS_LABEL.fullmatch(container_name):
        raise ValueError("containerName must be a lowercase Kubernetes DNS label.")
    image = field(data, "image", 2048)
    policy = field(data, "imagePullPolicy", 20)
    if policy not in ("Always", "IfNotPresent", "Never"):
        raise ValueError("imagePullPolicy must be Always, IfNotPresent, or Never.")
    command = data.get("command")
    args = data.get("args")
    if (not isinstance(command, list) or not all(isinstance(item, str) for item in command)
            or (command and not command[0])):
        raise ValueError("command must be an array of strings with a non-empty first element.")
    if not isinstance(args, list) or not all(isinstance(item, str) for item in args):
        raise ValueError("args must be an array of strings.")
    port = data.get("containerPort")
    if port is not None and (type(port) is not int or not 1 <= port <= 65535):
        raise ValueError("containerPort must be an integer between 1 and 65535.")
    networks = data.get("networks")
    if not isinstance(networks, list):
        raise ValueError("networks must be an array of attachment names.")
    references = []
    for network in networks:
        if not isinstance(network, str) or network.count("/") > 1:
            raise ValueError("Network attachments must use name or namespace/name.")
        parts = network.split("/")
        reference = resource_metadata({
            "namespace": parts[0] if len(parts) == 2 else metadata["namespace"],
            "name": parts[-1],
        })
        references.append(f'{reference["namespace"]}/{reference["name"]}' if len(parts) == 2 else reference["name"])
    app_label = name if len(name) <= 63 else f"{name[:50]}-{hashlib.sha256(name.encode()).hexdigest()[:12]}"
    labels = {"project": project, "app": app_label}
    container = {"name": container_name, "image": image, "imagePullPolicy": policy}
    if command:
        container["command"] = command
    if args:
        container["args"] = args
    if port is not None:
        container["ports"] = [{"containerPort": port}]
    pod_metadata = {"labels": labels}
    if references:
        pod_metadata["annotations"] = {"k8s.v1.cni.cncf.io/networks": ", ".join(references)}
    metadata["labels"] = labels
    return {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": metadata,
        "spec": {
            "replicas": replicas,
            "selector": {"matchLabels": labels},
            "template": {"metadata": pod_metadata, "spec": {"containers": [container]}},
        },
    }


def make_handler(panel_origin, grafana_origin, openshift_server, username, password, ca_file, insecure_tls):
    expected_host = urlsplit(panel_origin).netloc
    traffic_manager = TrafficManager(os.environ.get(
        "PANEL_TRAFFIC_STATE_FILE",
        str(Path.home() / ".local" / "state" / "openshift-panel-client" / "traffic.sqlite3"),
    ))

    class Handler(BaseHTTPRequestHandler):
        def respond(self, status, content, content_type="application/json; charset=utf-8"):
            body = content if isinstance(content, bytes) else json.dumps(content).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            ancestors = "'self'" + (f" {grafana_origin}" if grafana_origin else "")
            self.send_header(
                "Content-Security-Policy",
                "default-src 'none'; script-src 'self'; style-src 'self'; "
                f"connect-src 'self'; base-uri 'none'; frame-ancestors {ancestors}",
            )
            self.end_headers()
            self.wfile.write(body)

        def valid_host(self):
            return self.headers.get("Host", "") == expected_host

        def do_GET(self):
            if not self.valid_host():
                self.respond(400, {"error": "Invalid Host header."})
                return
            parsed = urlsplit(self.path)
            if parsed.path in RESOURCE_TYPES:
                query = parse_qs(parsed.query, keep_blank_values=True)
                if set(query) != {"namespace"} or len(query["namespace"]) != 1:
                    self.respond(400, {"error": "Specify exactly one namespace."})
                    return
                try:
                    namespace = resource_namespace({"namespace": query["namespace"][0]})
                except ValueError as exc:
                    self.respond(400, {"error": str(exc)})
                    return
                self.manage_resource("list", parsed.path, {"namespace": namespace})
                return
            files = {
                "/": ("index.html", "text/html; charset=utf-8"),
                "/nad": ("nad.html", "text/html; charset=utf-8"),
                "/cnd": ("cnd.html", "text/html; charset=utf-8"),
                "/deploy": ("deploy.html", "text/html; charset=utf-8"),
                "/traffic": ("traffic.html", "text/html; charset=utf-8"),
                "/app.js": ("app.js", "text/javascript; charset=utf-8"),
                "/style.css": ("style.css", "text/css; charset=utf-8"),
            }
            if self.path not in files:
                self.respond(404, {"error": "Not found."})
                return
            filename, content_type = files[self.path]
            self.respond(200, (ROOT / filename).read_bytes(), content_type)

        def do_POST(self):
            if self.path == "/api/traffic":
                self.manage_traffic("start")
            else:
                self.manage_resource("create", self.path)

        def do_DELETE(self):
            if self.path == "/api/traffic":
                self.manage_traffic("stop")
            else:
                self.manage_resource("delete", self.path)

        def login(self, kubeconfig, env):
            command = [
                "oc", "login", openshift_server, "--username", username,
                "--kubeconfig", kubeconfig,
            ]
            if ca_file:
                command.extend(["--certificate-authority", ca_file])
            if insecure_tls:
                command.append("--insecure-skip-tls-verify=true")
            login = subprocess.run(
                command, input=password + "\n", capture_output=True,
                text=True, timeout=30, check=False, env=env,
            )
            if login.returncode:
                detail = (login.stderr or login.stdout).strip().replace(password, "[redacted]")[:4000]
                raise TrafficError(f"OpenShift login failed: {detail or 'authentication failed.'}")

        def manage_traffic(self, action):
            if not self.valid_host() or self.headers.get("Origin") != panel_origin:
                self.respond(403, {"error": "Invalid request origin."})
                return
            if self.headers.get_content_type() != "application/json":
                self.respond(415, {"error": "Content-Type must be application/json."})
                return
            try:
                length = int(self.headers.get("Content-Length", ""))
                if length <= 0 or length > MAX_BODY:
                    raise ValueError("Request body must be between 1 and 16384 bytes.")
                data = json.loads(self.rfile.read(length))
                resource = resource_metadata(data)
                if action == "start":
                    address, interval = validate_target(data)
            except (ValueError, UnicodeDecodeError) as exc:
                self.respond(400, {"error": str(exc)})
                return
            try:
                with tempfile.TemporaryDirectory(prefix="openshift-panel-") as directory:
                    kubeconfig = str(Path(directory) / "config")
                    env = os.environ.copy()
                    env.pop("OPENSHIFT_PASSWORD", None)
                    env.pop("KUBECONFIG", None)
                    self.login(kubeconfig, env)

                    def run(args):
                        return subprocess.run(
                            ["oc", "--kubeconfig", kubeconfig, *args], capture_output=True,
                            text=True, timeout=30, check=False, env=env,
                        )

                    args = (openshift_server, resource["namespace"], resource["name"])
                    if action == "start":
                        message = traffic_manager.start(*args, address, interval, run)
                    else:
                        message = traffic_manager.stop(*args, run)
                self.respond(200, {"message": message})
            except TrafficError as exc:
                self.respond(exc.status, {"error": str(exc)})
            except subprocess.TimeoutExpired:
                self.respond(504, {"error": "OpenShift request timed out; the job record was retained if present."})
            except FileNotFoundError:
                self.respond(500, {"error": "OpenShift CLI 'oc' was not found on the server."})
            except OSError as exc:
                self.respond(500, {"error": f"Traffic operation failed: {exc}"})
            except sqlite3.Error as exc:
                self.respond(500, {"error": f"Traffic state error: {exc}"})

        def manage_resource(self, action, resource_path, resource=None):
            if resource_path not in RESOURCE_TYPES:
                self.respond(404, {"error": "Not found."})
                return
            resource_type, resource_kind = RESOURCE_TYPES[resource_path]
            if action != "list":
                if not self.valid_host() or self.headers.get("Origin") != panel_origin:
                    self.respond(403, {"error": "Invalid request origin."})
                    return
                if self.headers.get_content_type() != "application/json":
                    self.respond(415, {"error": "Content-Type must be application/json."})
                    return
                try:
                    length = int(self.headers.get("Content-Length", ""))
                    if length <= 0 or length > MAX_BODY:
                        raise ValueError("Request body must be between 1 and 16384 bytes.")
                    data = json.loads(self.rfile.read(length))
                    if action == "create":
                        if resource_kind == "NetworkAttachmentDefinition":
                            resource = make_manifest(data)
                        elif resource_kind == "ConnectNetworkDefinition":
                            resource = make_connect_manifest(data)
                        else:
                            resource = make_deployment_manifest(data)
                    else:
                        resource = resource_metadata(data)
                except (ValueError, UnicodeDecodeError) as exc:
                    self.respond(400, {"error": str(exc)})
                    return
            try:
                with tempfile.TemporaryDirectory(prefix="openshift-panel-") as directory:
                    kubeconfig = str(Path(directory) / "config")
                    env = os.environ.copy()
                    env.pop("OPENSHIFT_PASSWORD", None)
                    env.pop("KUBECONFIG", None)
                    self.login(kubeconfig, env)
                    if action == "create":
                        command = ["oc", "create", "-f", "-", "--kubeconfig", kubeconfig]
                        command_input = json.dumps(resource)
                    elif action == "delete":
                        command = [
                            "oc", "delete", resource_type,
                            resource["name"], "--namespace", resource["namespace"],
                            "--kubeconfig", kubeconfig,
                        ]
                        command_input = None
                    else:
                        command = [
                            "oc", "get", resource_type,
                            "--namespace", resource["namespace"], "-o", "json", "--kubeconfig", kubeconfig,
                        ]
                        command_input = None
                    result = subprocess.run(
                        command, input=command_input, capture_output=True,
                        text=True, timeout=30, check=False, env=env,
                    )
            except TrafficError as exc:
                self.respond(exc.status, {"error": str(exc)})
                return
            except FileNotFoundError:
                self.respond(500, {"error": "OpenShift CLI 'oc' was not found on the server."})
                return
            except subprocess.TimeoutExpired:
                self.respond(504, {"error": "The OpenShift request timed out; check the cluster before retrying."})
                return
            except OSError as exc:
                self.respond(500, {"error": f"Could not run OpenShift CLI: {exc}"})
                return
            if result.returncode:
                self.respond(502, {"error": result.stderr.strip()[:4000] or f"OpenShift {action} failed."})
                return
            if action == "list":
                try:
                    response = json.loads(result.stdout)
                    if not isinstance(response, dict) or not isinstance(response.get("items"), list):
                        raise ValueError("Expected an items array.")
                    names = []
                    for item in response["items"]:
                        if not isinstance(item, dict):
                            raise ValueError("Invalid resource in list.")
                        metadata = resource_metadata(item.get("metadata"))
                        if metadata["namespace"] != resource["namespace"]:
                            raise ValueError("Resource namespace does not match the request.")
                        names.append(metadata["name"])
                except (ValueError, TypeError) as exc:
                    self.respond(502, {"error": f"Invalid OpenShift list response: {exc}"})
                    return
                self.respond(200, {"items": sorted(names)})
                return
            past_tense = "created" if action == "create" else "deleted"
            self.respond(
                201 if action == "create" else 200,
                {"message": result.stdout.strip() or f"{resource_kind} {past_tense}."},
            )

    return Handler


def main():
    username = os.environ.get("OPENSHIFT_USERNAME", "")
    password = os.environ.get("OPENSHIFT_PASSWORD", "")
    openshift_server = os.environ.get("OPENSHIFT_SERVER", "")
    ca_file = os.environ.get("OPENSHIFT_CA_FILE", "")
    insecure_tls_value = os.environ.get("OPENSHIFT_INSECURE_SKIP_TLS_VERIFY", "false").lower()
    if not username or not password or not openshift_server:
        raise SystemExit("Set OPENSHIFT_SERVER, OPENSHIFT_USERNAME, and OPENSHIFT_PASSWORD.")
    if ":" in username or any(char.isspace() for char in username + password):
        raise SystemExit("OpenShift username and password must not contain whitespace; username must not contain ':'.")
    if insecure_tls_value not in ("true", "false"):
        raise SystemExit("OPENSHIFT_INSECURE_SKIP_TLS_VERIFY must be true or false.")
    insecure_tls = insecure_tls_value == "true"
    if insecure_tls and ca_file:
        raise SystemExit("Unset OPENSHIFT_CA_FILE when OPENSHIFT_INSECURE_SKIP_TLS_VERIFY is true.")
    try:
        openshift_server = origin(openshift_server)
        if not openshift_server.startswith("https://"):
            raise ValueError("OPENSHIFT_SERVER must use HTTPS.")
        panel_origin = origin(os.environ.get("PANEL_ORIGIN", "http://127.0.0.1:8765"))
        grafana_origin = os.environ.get("GRAFANA_ORIGIN", "")
        grafana_origin = origin(grafana_origin) if grafana_origin else ""
        port = int(os.environ.get("PANEL_PORT", "8765"))
        server = ThreadingHTTPServer(
            (os.environ.get("PANEL_BIND", "127.0.0.1"), port),
            make_handler(panel_origin, grafana_origin, openshift_server, username, password, ca_file, insecure_tls),
        )
    except (ValueError, OSError) as exc:
        raise SystemExit(f"Cannot start panel: {exc}") from exc
    if insecure_tls:
        print("WARNING: OpenShift TLS certificate verification is disabled.", file=sys.stderr, flush=True)
    print(f"Panel listening on {server.server_address}; public origin: {panel_origin}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
