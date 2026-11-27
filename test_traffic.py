import http.client
import json
import os
import secrets
import subprocess
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

import server
import traffic


def completed(stdout="", stderr="", code=0):
    return subprocess.CompletedProcess([], code, stdout, stderr)


DEPLOYMENT = {"metadata": {"uid": "deployment-uid"}}
REPLICASETS = {"items": [
    {"metadata": {"uid": "rs-uid", "ownerReferences": [
        {"kind": "Deployment", "uid": "deployment-uid", "controller": True},
    ]}},
]}
POD = {
    "metadata": {"name": "pod-a", "uid": "pod-uid", "ownerReferences": [
        {"kind": "ReplicaSet", "uid": "rs-uid", "controller": True},
    ]},
    "status": {"phase": "Running", "containerStatuses": [
        {"name": "app", "containerID": "cri://container-uid", "state": {"running": {}}},
    ]},
}


class FakeCluster:
    def __init__(self):
        self.calls = []
        self.pod = POD
        self.exec_result = completed("ok")

    def run(self, args):
        self.calls.append(args)
        if args[:2] == ["get", "deployments.apps"]:
            return completed(json.dumps(DEPLOYMENT))
        if args[:2] == ["get", "replicasets.apps"]:
            return completed(json.dumps(REPLICASETS))
        if args[:2] == ["get", "pods"]:
            return completed(json.dumps({"items": [self.pod]}))
        if args[:2] == ["get", "pod"]:
            return completed(json.dumps(self.pod) if self.pod else "")
        if args[0] == "exec":
            return self.exec_result
        raise AssertionError(args)


class TrafficTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "state.sqlite"
        self.manager = traffic.TrafficManager(self.path)
        self.cluster = FakeCluster()
        self.key = ("https://cluster", "default", "example")

    def start(self):
        return self.manager.start(*self.key, "192.0.2.1", "0.001", self.cluster.run)

    def test_selects_only_owned_running_pod_and_validates_target(self):
        unrelated = json.loads(json.dumps(POD))
        unrelated["metadata"]["ownerReferences"][0]["uid"] = "other"
        self.assertEqual(traffic.select_pod(DEPLOYMENT, REPLICASETS["items"], [unrelated, POD])[0], "pod-a")
        with self.assertRaises(traffic.TrafficError):
            traffic.select_pod(DEPLOYMENT, REPLICASETS["items"], [unrelated])
        self.assertEqual(traffic.validate_target({"address": "::1", "interval": "0.001"}), ("::1", "0.001"))
        for data in [
            {"address": "example.com", "interval": "0.001"},
            {"address": "192.0.2.1", "interval": "0"},
            {"address": "192.0.2.1", "interval": "nan"},
            {"address": "192.0.2.1", "interval": "1; touch /tmp/x"},
        ]:
            with self.subTest(data=data), self.assertRaises(ValueError):
                traffic.validate_target(data)

    def test_restart_duplicate_and_exact_stop(self):
        self.assertIn("pod-a", self.start())
        with self.assertRaisesRegex(traffic.TrafficError, "already recorded"):
            self.start()
        manager = traffic.TrafficManager(self.path)
        self.assertIn("stopped", manager.stop(*self.key, self.cluster.run))
        execs = [call for call in self.cluster.calls if call[0] == "exec"]
        self.assertEqual(execs[0][3:6], ["pod-a", "-c", "app"])
        self.assertEqual(execs[1][3:6], ["pod-a", "-c", "app"])
        self.assertEqual(execs[0][-3], execs[1][-1])
        self.start()

    def test_replaced_pod_and_failed_start_record(self):
        self.cluster.exec_result = completed(stderr="ping: permission denied", code=1)
        with self.assertRaisesRegex(traffic.TrafficError, "permission denied"):
            self.start()
        with self.assertRaisesRegex(traffic.TrafficError, "already recorded"):
            self.start()
        self.cluster.pod = None
        self.assertIn("no longer exists", self.manager.stop(*self.key, self.cluster.run))
        self.cluster.pod = POD
        self.cluster.exec_result = completed("ok")
        self.start()
        replacement = json.loads(json.dumps(POD))
        replacement["metadata"]["uid"] = "new-uid"
        self.cluster.pod = replacement
        calls = len(self.cluster.calls)
        self.assertIn("replaced", self.manager.stop(*self.key, self.cluster.run))
        self.assertEqual(len(self.cluster.calls), calls + 1)

    def test_simultaneous_starts_are_serialized(self):
        entered = threading.Event()
        release = threading.Event()
        results = []

        def delayed(args):
            if args[0] == "exec":
                entered.set()
                self.assertTrue(release.wait(5))
            return self.cluster.run(args)

        def start():
            try:
                results.append(self.manager.start(*self.key, "192.0.2.1", "1", delayed))
            except traffic.TrafficError as exc:
                results.append(str(exc))

        first = threading.Thread(target=start)
        second = threading.Thread(target=start)
        first.start()
        self.assertTrue(entered.wait(5))
        second.start()
        release.set()
        first.join(5)
        second.join(5)
        self.assertFalse(first.is_alive() or second.is_alive())
        self.assertEqual(len(results), 2)
        self.assertEqual(sum("already recorded" in item for item in results), 1)
        self.assertEqual(sum(call[0] == "exec" for call in self.cluster.calls), 1)

    def test_shell_start_and_stop_with_fake_ping(self):
        fake_ping = Path(self.directory.name) / "ping"
        fake_ping.write_text("#!/bin/sh\nexec sleep 300\n")
        fake_ping.chmod(0o700)
        env = {**os.environ, "PATH": self.directory.name + os.pathsep + os.environ["PATH"]}
        token = secrets.token_hex(16)
        directory = Path("/tmp") / f"openshift-panel-traffic-{token}"
        try:
            started = subprocess.run(
                ["sh", "-c", traffic.START_SCRIPT, "panel", token, "192.0.2.1", "0.001"],
                capture_output=True, text=True, timeout=8, env=env,
            )
            self.assertEqual(started.returncode, 0, started.stderr)
            stopped = subprocess.run(
                ["sh", "-c", traffic.STOP_SCRIPT, "panel", token],
                capture_output=True, text=True, timeout=8, env=env,
            )
            self.assertEqual(stopped.returncode, 0, stopped.stderr)
            self.assertFalse(directory.exists())
        finally:
            if directory.exists():
                subprocess.run(["sh", "-c", traffic.STOP_SCRIPT, "panel", token], timeout=8, env=env)

    def test_shell_refuses_unrelated_process(self):
        token = secrets.token_hex(16)
        directory = Path("/tmp") / f"openshift-panel-traffic-{token}"
        directory.mkdir(mode=0o700)
        try:
            (directory / "pid").write_text(str(os.getpid()))
            result = subprocess.run(
                ["sh", "-c", traffic.STOP_SCRIPT, "panel", token],
                capture_output=True, text=True, timeout=8,
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("identity cannot be verified", result.stderr)
        finally:
            (directory / "pid").unlink()
            directory.rmdir()

    def test_shell_reports_ping_failure_and_allows_cleanup(self):
        fake_ping = Path(self.directory.name) / "ping"
        fake_ping.write_text("#!/bin/sh\necho 'permission denied' >&2\nexit 1\n")
        fake_ping.chmod(0o700)
        env = {**os.environ, "PATH": self.directory.name + os.pathsep + os.environ["PATH"]}
        token = secrets.token_hex(16)
        directory = Path("/tmp") / f"openshift-panel-traffic-{token}"
        try:
            result = subprocess.run(
                ["sh", "-c", traffic.START_SCRIPT, "panel", token, "192.0.2.1", "0.001"],
                capture_output=True, text=True, timeout=8, env=env,
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("permission denied", result.stderr)
            result = subprocess.run(
                ["sh", "-c", traffic.STOP_SCRIPT, "panel", token],
                capture_output=True, text=True, timeout=8, env=env,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertFalse(directory.exists())
        finally:
            if directory.exists():
                subprocess.run(["sh", "-c", traffic.STOP_SCRIPT, "panel", token], timeout=8, env=env)

    def test_http_validation_and_page(self):
        with patch.dict(os.environ, {"PANEL_TRAFFIC_STATE_FILE": str(self.path)}):
            handler = server.make_handler(
                "http://panel.test", "", "https://cluster", "user", "password", "", False,
            )
        http_server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        thread = threading.Thread(target=http_server.serve_forever, daemon=True)
        thread.start()
        try:
            connection = http.client.HTTPConnection(*http_server.server_address, timeout=5)
            connection.request("GET", "/traffic", headers={"Host": "panel.test"})
            response = connection.getresponse()
            self.assertEqual(response.status, 200)
            self.assertIn(b'id="traffic-form"', response.read())
            connection.request("POST", "/api/traffic", json.dumps({
                "namespace": "default", "name": "example", "address": "bad", "interval": "1",
            }), headers={"Host": "panel.test", "Origin": "http://panel.test", "Content-Type": "application/json"})
            response = connection.getresponse()
            self.assertEqual(response.status, 400)
            response.read()
            payload = {"namespace": "default", "name": "example", "address": "192.0.2.1", "interval": "0.001"}

            def run_oc(command, **kwargs):
                if command[1] == "login":
                    return completed("logged in")
                return self.cluster.run(command[3:])

            with patch("server.subprocess.run", side_effect=run_oc):
                headers = {"Host": "panel.test", "Origin": "http://panel.test", "Content-Type": "application/json"}
                connection.request("POST", "/api/traffic", json.dumps(payload), headers=headers)
                response = connection.getresponse()
                self.assertEqual(response.status, 200)
                self.assertIn("started", json.loads(response.read())["message"])
                connection.request("DELETE", "/api/traffic", json.dumps(payload), headers=headers)
                response = connection.getresponse()
                self.assertEqual(response.status, 200)
                self.assertIn("stopped", json.loads(response.read())["message"])
                connection.request("POST", "/api/traffic", json.dumps(payload), headers={**headers, "Origin": "http://evil.test"})
                response = connection.getresponse()
                self.assertEqual(response.status, 403)
                response.read()
            connection.close()
        finally:
            http_server.shutdown()
            http_server.server_close()
            thread.join()


if __name__ == "__main__":
    unittest.main()
