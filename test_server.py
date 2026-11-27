import http.client
import json
import os
import subprocess
import threading
import unittest
from http.server import ThreadingHTTPServer
from unittest.mock import patch
from urllib.parse import urljoin

import server


EXAMPLE = {
    "namespace": "default",
    "name": "fab1-nad1-macvlan",
    "master": "ens1f0np0.11",
    "mode": "private",
    "range": "40.1.1.1/24",
    "gateway": "40.1.1.254",
}

CND_EXAMPLE = {
    "namespace": "default",
    "name": "cnd1",
    "subnets": [{
        "name": "subnet1-macvlan",
        "linkedBridgeDomain": "bd1-oc",
        "networkAttachmentDefinitions": ["default/fab1-nad1-macvlan", "default/fab1-nad2-macvlan"],
    }],
}
CND_URL = "/api/connect-network-definitions"

DEPLOYMENT_EXAMPLE = {
    "namespace": "default", "name": "tenant1-macvlan", "project": "eda", "replicas": 2,
    "containerName": "centos1", "image": "centos/tools", "imagePullPolicy": "IfNotPresent",
    "command": ["/bin/bash"], "args": ["-c", "sleep infinity"], "containerPort": 8080,
    "networks": ["fab1-nad1-macvlan", "other/fab1-nad2-macvlan"],
}
DEPLOYMENT_URL = "/api/deployments"


class PanelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(
            ("127.0.0.1", 0),
            server.make_handler(
                "http://panel.test", "https://grafana.test",
                "https://api.example.test:6443", "test-user", "test-password", "/test/ca.pem", False,
            ),
        )
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join()

    def request(self, method, path, data=None, headers=None):
        connection = http.client.HTTPConnection(*self.server.server_address, timeout=5)
        request_headers = {"Host": "panel.test"}
        request_headers.update(headers or {})
        body = json.dumps(data) if data is not None else None
        connection.request(method, path, body=body, headers=request_headers)
        response = connection.getresponse()
        result = response.status, dict(response.getheaders()), response.read()
        connection.close()
        return result

    def post(self, data=EXAMPLE, **headers):
        return self.request(
            "POST",
            "/api/network-attachment-definitions",
            data,
            {"Origin": "http://panel.test", "Content-Type": "application/json", **headers},
        )

    def delete(self, data, **headers):
        return self.request(
            "DELETE",
            "/api/network-attachment-definitions",
            data,
            {"Origin": "http://panel.test", "Content-Type": "application/json", **headers},
        )

    def test_create_sends_expected_manifest_to_oc(self):
        login = subprocess.CompletedProcess([], 0, "Login successful\n", "")
        created = subprocess.CompletedProcess([], 0, "networkattachmentdefinition created\n", "")
        with patch.dict(os.environ, {"OPENSHIFT_PASSWORD": "test-password", "KUBECONFIG": "/existing"}):
            with patch("server.subprocess.run", side_effect=[login, created]) as run:
                status, _, body = self.post()
        self.assertEqual(status, 201)
        self.assertIn("created", json.loads(body)["message"])
        login_args = run.call_args_list[0]
        create_args = run.call_args_list[1]
        self.assertEqual(login_args.args[0][:5], [
            "oc", "login", "https://api.example.test:6443", "--username", "test-user",
        ])
        self.assertEqual(login_args.args[0][-2:], ["--certificate-authority", "/test/ca.pem"])
        self.assertNotIn("--insecure-skip-tls-verify=true", login_args.args[0])
        self.assertEqual(login_args.kwargs["input"], "test-password\n")
        self.assertNotIn("test-password", login_args.args[0])
        self.assertNotIn("OPENSHIFT_PASSWORD", login_args.kwargs["env"])
        self.assertNotIn("KUBECONFIG", login_args.kwargs["env"])
        kubeconfig = login_args.args[0][6]
        self.assertEqual(create_args.args[0], ["oc", "create", "-f", "-", "--kubeconfig", kubeconfig])
        self.assertFalse(os.path.exists(os.path.dirname(kubeconfig)))
        manifest = json.loads(run.call_args.kwargs["input"])
        self.assertEqual(manifest["apiVersion"], "k8s.cni.cncf.io/v1")
        self.assertEqual(manifest["metadata"], {"name": EXAMPLE["name"], "namespace": "default"})
        self.assertEqual(json.loads(manifest["spec"]["config"]), {
            "cniVersion": "0.3.1", "name": EXAMPLE["name"], "type": "macvlan",
            "master": EXAMPLE["master"], "mode": "private",
            "ipam": {"type": "whereabouts", "range": EXAMPLE["range"], "gateway": EXAMPLE["gateway"]},
        })

    def test_rejects_bad_origin_and_input_without_running_oc(self):
        with patch("server.subprocess.run") as run:
            self.assertEqual(self.post(Origin="https://evil.test")[0], 403)
            self.assertEqual(self.post({**EXAMPLE, "namespace": "bad namespace"})[0], 400)
            self.assertEqual(self.post({**EXAMPLE, "gateway": "192.168.1.1"})[0], 400)
            self.assertEqual(self.post({**EXAMPLE, "mode": "invalid"})[0], 400)
            run.assert_not_called()

    def test_delete_uses_only_validated_name_and_namespace(self):
        login = subprocess.CompletedProcess([], 0, "Login successful", "")
        deleted = subprocess.CompletedProcess([], 0, "networkattachmentdefinition deleted", "")
        with patch("server.subprocess.run", side_effect=[login, deleted]) as run:
            status, _, body = self.delete({"name": "fab1-nad1-macvlan", "namespace": "default"})
        self.assertEqual(status, 200)
        self.assertIn("deleted", json.loads(body)["message"])
        login_command = run.call_args_list[0].args[0]
        delete_command = run.call_args_list[1].args[0]
        self.assertEqual(delete_command, [
            "oc", "delete", "network-attachment-definitions.k8s.cni.cncf.io",
            "fab1-nad1-macvlan", "--namespace", "default", "--kubeconfig", login_command[6],
        ])
        self.assertIsNone(run.call_args_list[1].kwargs["input"])

    def test_list_returns_names_from_requested_namespace(self):
        login = subprocess.CompletedProcess([], 0, "Login successful", "")
        listed = subprocess.CompletedProcess([], 0, json.dumps({
            "items": [
                {"metadata": {"name": "zeta", "namespace": "fabric"}},
                {"metadata": {"name": "alpha", "namespace": "fabric"}},
            ],
        }), "")
        with patch("server.subprocess.run", side_effect=[login, listed]) as run:
            status, _, body = self.request("GET", "/api/network-attachment-definitions?namespace=fabric")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body), {"items": ["alpha", "zeta"]})
        login_command = run.call_args_list[0].args[0]
        self.assertEqual(run.call_args_list[1].args[0], [
            "oc", "get", "network-attachment-definitions.k8s.cni.cncf.io",
            "--namespace", "fabric", "-o", "json", "--kubeconfig", login_command[6],
        ])

    def test_list_empty_invalid_and_forbidden(self):
        with patch("server.subprocess.run") as run:
            for query in ("", "?namespace=", "?namespace=-bad", "?namespace=a&namespace=b"):
                self.assertEqual(self.request("GET", "/api/network-attachment-definitions" + query)[0], 400)
            run.assert_not_called()
        login = subprocess.CompletedProcess([], 0, "Login successful", "")
        with patch("server.subprocess.run", side_effect=[login, subprocess.CompletedProcess([], 0, '{"items":[]}', "")]):
            status, _, body = self.request("GET", "/api/network-attachment-definitions?namespace=default")
            self.assertEqual(status, 200)
            self.assertEqual(json.loads(body), {"items": []})
        with patch("server.subprocess.run", side_effect=[login, subprocess.CompletedProcess([], 1, "", "forbidden")]):
            status, _, body = self.request("GET", "/api/network-attachment-definitions?namespace=default")
            self.assertEqual(status, 502)
            self.assertEqual(json.loads(body)["error"], "forbidden")
        for output in ('{}', '{"items":[{"metadata":{"name":"bad","namespace":"other"}}]}', 'invalid'):
            with patch("server.subprocess.run", side_effect=[login, subprocess.CompletedProcess([], 0, output, "")]):
                status, _, body = self.request("GET", "/api/network-attachment-definitions?namespace=default")
                self.assertEqual(status, 502)
                self.assertIn("Invalid OpenShift list response", json.loads(body)["error"])

    def test_create_connect_definition_with_multiple_subnets_and_references(self):
        data = {
            **CND_EXAMPLE,
            "subnets": CND_EXAMPLE["subnets"] + [{
                "name": "subnet2", "linkedBridgeDomain": "bd2",
                "networkAttachmentDefinitions": ["other/nad3"],
            }],
        }
        login = subprocess.CompletedProcess([], 0, "logged in", "")
        created = subprocess.CompletedProcess([], 0, "", "")
        with patch("server.subprocess.run", side_effect=[login, created]) as run:
            status, _, body = self.request(
                "POST", CND_URL, data, {"Origin": "http://panel.test", "Content-Type": "application/json"},
            )
        self.assertEqual(status, 201)
        self.assertEqual(json.loads(body)["message"], "ConnectNetworkDefinition created.")
        manifest = json.loads(run.call_args_list[1].kwargs["input"])
        self.assertEqual(manifest, {
            "apiVersion": "connect.eda.nokia.com/v1",
            "kind": "ConnectNetworkDefinition",
            "metadata": {"name": "cnd1", "namespace": "default"},
            "spec": {"subnets": [
                {"name": "subnet1-macvlan", "linkedBridgeDomain": "bd1-oc", "networkAttachmentDefinitions": [
                    {"name": "default/fab1-nad1-macvlan"}, {"name": "default/fab1-nad2-macvlan"},
                ]},
                {"name": "subnet2", "linkedBridgeDomain": "bd2", "networkAttachmentDefinitions": [
                    {"name": "other/nad3"},
                ]},
            ]},
        })

    def test_connect_definition_rejects_bad_subnets_and_references(self):
        subnet = CND_EXAMPLE["subnets"][0]
        invalid_subnets = [
            [], [None], [{**subnet, "name": ""}], [{**subnet, "linkedBridgeDomain": 42}],
            [{**subnet, "linkedBridgeDomain": "x" * 254}],
            [{**subnet, "networkAttachmentDefinitions": []}],
            [{**subnet, "networkAttachmentDefinitions": ["no-namespace"]}],
            [{**subnet, "networkAttachmentDefinitions": ["default/-bad"]}],
        ]
        with patch("server.subprocess.run") as run:
            for subnets in invalid_subnets:
                status, _, _ = self.request(
                    "POST", CND_URL, {**CND_EXAMPLE, "subnets": subnets},
                    {"Origin": "http://panel.test", "Content-Type": "application/json"},
                )
                self.assertEqual(status, 400)
            self.assertEqual(self.request(
                "POST", CND_URL, CND_EXAMPLE, {"Origin": "https://evil.test", "Content-Type": "application/json"},
            )[0], 403)
            run.assert_not_called()

    def test_create_connect_definition_without_linked_bridge_domain(self):
        subnet = CND_EXAMPLE["subnets"][0]
        for value in ("", "  ", None):
            optional_subnet = {**subnet}
            if value is None:
                del optional_subnet["linkedBridgeDomain"]
            else:
                optional_subnet["linkedBridgeDomain"] = value
            login = subprocess.CompletedProcess([], 0, "logged in", "")
            created = subprocess.CompletedProcess([], 0, "created", "")
            with patch("server.subprocess.run", side_effect=[login, created]) as run:
                status, _, _ = self.request(
                    "POST", CND_URL, {**CND_EXAMPLE, "subnets": [optional_subnet]},
                    {"Origin": "http://panel.test", "Content-Type": "application/json"},
                )
            self.assertEqual(status, 201)
            manifest = json.loads(run.call_args_list[1].kwargs["input"])
            self.assertNotIn("linkedBridgeDomain", manifest["spec"]["subnets"][0])

    def test_list_and_delete_connect_definition_use_correct_resource(self):
        login = subprocess.CompletedProcess([], 0, "logged in", "")
        listed = subprocess.CompletedProcess([], 0, '{"items":[{"metadata":{"namespace":"fabric","name":"cnd1"}}]}', "")
        with patch("server.subprocess.run", side_effect=[login, listed]) as run:
            status, _, body = self.request("GET", CND_URL + "?namespace=fabric")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body), {"items": ["cnd1"]})
        command = run.call_args_list[1].args[0]
        self.assertEqual(command[:6], [
            "oc", "get", "connectnetworkdefinitions.connect.eda.nokia.com", "--namespace", "fabric", "-o",
        ])
        deleted = subprocess.CompletedProcess([], 0, "", "")
        with patch("server.subprocess.run", side_effect=[login, deleted]) as run:
            status, _, body = self.request(
                "DELETE", CND_URL, {"namespace": "fabric", "name": "cnd1"},
                {"Origin": "http://panel.test", "Content-Type": "application/json"},
            )
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["message"], "ConnectNetworkDefinition deleted.")
        self.assertEqual(run.call_args_list[1].args[0][:6], [
            "oc", "delete", "connectnetworkdefinitions.connect.eda.nokia.com", "cnd1", "--namespace", "fabric",
        ])

    def test_create_deployment_uses_unique_selector_and_expected_pod(self):
        login = subprocess.CompletedProcess([], 0, "logged in", "")
        created = subprocess.CompletedProcess([], 0, "", "")
        with patch("server.subprocess.run", side_effect=[login, created]) as run:
            status, _, body = self.request(
                "POST", DEPLOYMENT_URL, DEPLOYMENT_EXAMPLE,
                {"Origin": "http://panel.test", "Content-Type": "application/json"},
            )
        self.assertEqual(status, 201)
        self.assertEqual(json.loads(body)["message"], "Deployment created.")
        manifest = json.loads(run.call_args_list[1].kwargs["input"])
        labels = {"project": "eda", "app": "tenant1-macvlan"}
        self.assertEqual(manifest, {
            "apiVersion": "apps/v1", "kind": "Deployment",
            "metadata": {"name": "tenant1-macvlan", "namespace": "default", "labels": labels},
            "spec": {
                "replicas": 2, "selector": {"matchLabels": labels},
                "template": {
                    "metadata": {"labels": labels, "annotations": {
                        "k8s.v1.cni.cncf.io/networks": "fab1-nad1-macvlan, other/fab1-nad2-macvlan",
                    }},
                    "spec": {"containers": [{
                        "name": "centos1", "image": "centos/tools", "imagePullPolicy": "IfNotPresent",
                        "command": ["/bin/bash"], "args": ["-c", "sleep infinity"],
                        "ports": [{"containerPort": 8080}],
                    }]},
                },
            },
        })
        other = server.make_deployment_manifest({**DEPLOYMENT_EXAMPLE, "name": "tenant2"})
        self.assertNotEqual(other["spec"]["selector"], manifest["spec"]["selector"])

    def test_deployment_optional_fields_and_long_name(self):
        data = {
            **DEPLOYMENT_EXAMPLE, "name": "a" * 63 + "." + "b" * 63,
            "networks": [], "command": [], "args": [], "containerPort": None, "replicas": 0,
        }
        manifest = server.make_deployment_manifest(data)
        pod = manifest["spec"]["template"]
        self.assertNotIn("annotations", pod["metadata"])
        for key in ("command", "args", "ports"):
            self.assertNotIn(key, pod["spec"]["containers"][0])
        self.assertLessEqual(len(manifest["spec"]["selector"]["matchLabels"]["app"]), 63)
        self.assertEqual(manifest["spec"]["replicas"], 0)

    def test_deployment_rejects_invalid_fields_and_origin(self):
        bad_values = [
            {"replicas": -1}, {"replicas": True}, {"replicas": 1.5},
            {"project": "invalid value"}, {"containerName": "bad/name"},
            {"imagePullPolicy": "invalid"}, {"command": [3]}, {"args": "invalid"},
            {"containerPort": 0}, {"containerPort": 65536}, {"networks": ["-bad"]},
        ]
        with patch("server.subprocess.run") as run:
            for value in bad_values:
                status, _, _ = self.request(
                    "POST", DEPLOYMENT_URL, {**DEPLOYMENT_EXAMPLE, **value},
                    {"Origin": "http://panel.test", "Content-Type": "application/json"},
                )
                self.assertEqual(status, 400, value)
            self.assertEqual(self.request(
                "POST", DEPLOYMENT_URL, DEPLOYMENT_EXAMPLE,
                {"Origin": "https://evil.test", "Content-Type": "application/json"},
            )[0], 403)
            run.assert_not_called()

    def test_list_and_delete_deployments_use_namespace(self):
        login = subprocess.CompletedProcess([], 0, "logged in", "")
        listed = subprocess.CompletedProcess([], 0, '{"items":[{"metadata":{"namespace":"fabric","name":"tenant1"}}]}', "")
        with patch("server.subprocess.run", side_effect=[login, listed]) as run:
            status, _, body = self.request("GET", DEPLOYMENT_URL + "?namespace=fabric")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body), {"items": ["tenant1"]})
        self.assertEqual(run.call_args_list[1].args[0][:5], ["oc", "get", "deployments.apps", "--namespace", "fabric"])
        deleted = subprocess.CompletedProcess([], 0, "", "")
        with patch("server.subprocess.run", side_effect=[login, deleted]) as run:
            status, _, body = self.request(
                "DELETE", DEPLOYMENT_URL, {"namespace": "fabric", "name": "tenant1"},
                {"Origin": "http://panel.test", "Content-Type": "application/json"},
            )
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["message"], "Deployment deleted.")
        self.assertEqual(run.call_args_list[1].args[0][:6], [
            "oc", "delete", "deployments.apps", "tenant1", "--namespace", "fabric",
        ])

    def test_delete_rejects_invalid_input_and_reports_failures(self):
        with patch("server.subprocess.run") as run:
            self.assertEqual(self.delete({"name": "-bad", "namespace": "default"})[0], 400)
            self.assertEqual(self.delete({"name": "valid", "namespace": "bad namespace"})[0], 400)
            self.assertEqual(self.delete({"name": "valid"})[0], 400)
            self.assertEqual(self.delete({"name": "valid", "namespace": "default"}, Origin="https://evil.test")[0], 403)
            run.assert_not_called()
        login = subprocess.CompletedProcess([], 0, "Login successful", "")
        not_found = subprocess.CompletedProcess([], 1, "", 'Error from server (NotFound): not found')
        with patch("server.subprocess.run", side_effect=[login, not_found]):
            status, _, body = self.delete({"name": "missing", "namespace": "default"})
        self.assertEqual(status, 502)
        self.assertIn("not found", json.loads(body)["error"])

    def test_surfaces_oc_failure_and_timeout(self):
        login = subprocess.CompletedProcess([], 0, "Login successful", "")
        with patch("server.subprocess.run", side_effect=[login, subprocess.CompletedProcess([], 1, "", "forbidden")]):
            status, _, body = self.post()
            self.assertEqual(status, 502)
            self.assertEqual(json.loads(body)["error"], "forbidden")
        with patch("server.subprocess.run", return_value=subprocess.CompletedProcess([], 1, "", "bad test-password")) as run:
            status, _, body = self.post()
            self.assertEqual(status, 502)
            self.assertEqual(json.loads(body)["error"], "OpenShift login failed: bad [redacted]")
            self.assertEqual(run.call_count, 1)
        with patch("server.subprocess.run", side_effect=subprocess.TimeoutExpired("oc", 30)):
            status, _, body = self.post()
            self.assertEqual(status, 504)
            self.assertIn("check the cluster", json.loads(body)["error"])

    def test_page_allows_configured_grafana_origin_and_rejects_wrong_host(self):
        status, headers, body = self.request("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn(b'href="nad"', body)
        self.assertIn("frame-ancestors 'self' https://grafana.test", headers["Content-Security-Policy"])
        self.assertEqual(self.request("GET", "/", headers={"Host": "evil.test"})[0], 400)

    def test_resource_pages_have_only_their_own_controls(self):
        controls = {
            "/nad": (b'id="nad-form"', b'id="cnd-form"', b'id="deployment-form"'),
            "/cnd": (b'id="cnd-form"', b'id="nad-form"', b'id="deployment-form"'),
            "/deploy": (b'id="deployment-form"', b'id="nad-form"', b'id="cnd-form"'),
        }
        for path, (present, *absent) in controls.items():
            status, headers, body = self.request("GET", path)
            self.assertEqual(status, 200, path)
            self.assertTrue(headers["Content-Type"].startswith("text/html"))
            self.assertIn(present, body)
            for other in absent:
                self.assertNotIn(other, body)
            self.assertIn(b'src="app.js"', body)
        self.assertEqual(self.request("GET", "/unknown")[0], 404)

    def test_links_work_at_root_and_under_proxy_prefix(self):
        for path in ("/", "/nad", "/cnd", "/deploy", "/traffic"):
            status, _, body = self.request("GET", path)
            self.assertEqual(status, 200)
            self.assertIn(b'href="style.css"', body)
            for name in ("nad", "cnd", "deploy", "traffic"):
                self.assertIn(f'href="{name}"'.encode(), body)
                self.assertEqual(urljoin(f"http://panel.test/openshift-panel{path}", name),
                                 f"http://panel.test/openshift-panel/{name}")
            self.assertEqual(urljoin(f"http://panel.test/openshift-panel{path}", "api/traffic"),
                             "http://panel.test/openshift-panel/api/traffic")


class InsecureTLSTests(unittest.TestCase):
    def test_insecure_login_uses_flag_and_shared_kubeconfig(self):
        handler = server.make_handler(
            "http://panel.test", "", "https://api.example.test:6443",
            "test-user", "test-password", "", True,
        )
        http_server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        thread = threading.Thread(target=http_server.serve_forever, daemon=True)
        thread.start()
        try:
            login = subprocess.CompletedProcess([], 0, "logged in", "")
            created = subprocess.CompletedProcess([], 0, "created", "")
            with patch("server.subprocess.run", side_effect=[login, created]) as run:
                conn = http.client.HTTPConnection(*http_server.server_address, timeout=5)
                conn.request(
                    "POST", "/api/network-attachment-definitions", body=json.dumps(EXAMPLE),
                    headers={"Host": "panel.test", "Origin": "http://panel.test", "Content-Type": "application/json"},
                )
                response = conn.getresponse()
                self.assertEqual(response.status, 201)
                response.read()
                conn.close()
            login_command = run.call_args_list[0].args[0]
            create_command = run.call_args_list[1].args[0]
            self.assertIn("--insecure-skip-tls-verify=true", login_command)
            self.assertNotIn("--certificate-authority", login_command)
            self.assertEqual(login_command[6], create_command[-1])
        finally:
            http_server.shutdown()
            http_server.server_close()
            thread.join()

    def test_rejects_invalid_and_conflicting_tls_settings(self):
        base_env = {
            "OPENSHIFT_SERVER": "https://api.example.test:6443",
            "OPENSHIFT_USERNAME": "test-user", "OPENSHIFT_PASSWORD": "test-password",
        }
        with patch.dict(os.environ, {**base_env, "OPENSHIFT_INSECURE_SKIP_TLS_VERIFY": "yes"}, clear=True):
            with self.assertRaisesRegex(SystemExit, "must be true or false"):
                server.main()
        with patch.dict(os.environ, {
            **base_env, "OPENSHIFT_INSECURE_SKIP_TLS_VERIFY": "true", "OPENSHIFT_CA_FILE": "/test/ca.pem",
        }, clear=True):
            with self.assertRaisesRegex(SystemExit, "Unset OPENSHIFT_CA_FILE"):
                server.main()


if __name__ == "__main__":
    unittest.main()
