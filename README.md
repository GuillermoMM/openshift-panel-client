# OpenShift network attachment panel

A single server provides separate resource pages:

- `http://127.0.0.1:8765/nad` — NetworkAttachmentDefinitions
- `http://127.0.0.1:8765/cnd` — ConnectNetworkDefinitions
- `http://127.0.0.1:8765/deploy` — Deployments
- `http://127.0.0.1:8765/traffic` — pod ping traffic

The root URL provides links to all four pages. The pages share the same server
and OpenShift credentials; the paths are not separate security boundaries.

A standalone page for embedding in Grafana. It creates a macvlan
NetworkAttachmentDefinition using Whereabouts and lists and deletes existing
NetworkAttachmentDefinitions in a chosen namespace. The create and management
sections use independent namespace fields, both defaulting to `default`.
In the management section, enter a namespace, select **Refresh**, select an
attachment, and select **Delete selected**. Deletion requires confirmation and
the list is refreshed afterward.

The ConnectNetworkDefinition section has separate create, refresh, and delete
controls. To create one, enter its namespace and name, then add one or more
subnets with a name and an optional linked bridge domain. For each subnet, enter one or
more NetworkAttachmentDefinition references, one `namespace/name` per line.
The form automatically discovers attachments in the ConnectNetworkDefinition
namespace. Select a suggestion to add it to a subnet, or type references
manually, including references in other namespaces. Changing the namespace
reloads suggestions without changing existing text; use **Refresh attachment
suggestions** to reload after cluster changes. Discovery requires list
permission for NetworkAttachmentDefinitions in that namespace.
The form covers these fields from the example; it does not configure other
ConnectNetworkDefinition fields such as routers or IP addresses. Refresh and
delete use an independent namespace field, and deletion requires confirmation.

The top-right Deployment controls provide a create form and a namespace-scoped
refresh/delete list. The form supports one container, replica count, project
label, image, pull policy, optional port, optional network attachments, and
command and arguments as JSON arrays (use `[]` for the image defaults).
Attachments can be `name` or `namespace/name`, separated by commas or newlines.
Opening the create form automatically discovers attachments in the Deployment
namespace. Select a suggestion to add it, or enter attachments manually,
including those in other namespaces. Changing the namespace reloads the
suggestions without changing existing text. Use **Refresh attachment
suggestions** to reload after cluster changes; discovery requires permission
to list NetworkAttachmentDefinitions in that namespace.
The Deployment and pod labels include both `project` and a deployment-specific
`app` label, which are also used as the pod selector. Existing workloads with
broader selectors can still overlap; check their selectors before creating.
Delete requires confirmation and can terminate the Deployment's pods.

The traffic page discovers Deployments in the selected namespace. Select one,
enter a destination IP address and an interval in seconds, then start or stop
traffic. Only one running container in one pod owned by the Deployment is
selected; only one panel job per Deployment is allowed. The job does not move
to replacement pods, and ping output is not displayed. Normal ping output is
discarded and the error log is size-limited; excessive error output can end the
job. The panel does not monitor a job after startup. If a Deployment is no
longer listed, enter its name in the optional stop field. Stop uses the original
pod and container, not a newly selected pod, and never deliberately signals
unrelated processes. A job that has already exited still needs to be stopped
to clear its record.

The target container needs `sh`, `ping`, `sleep`, `cat`, `tr`, `grep`, `rm`, `rmdir` and
`/proc`, plus a writable `/tmp`. It must have permission to send ICMP at the
requested interval. Ping may reject short intervals or lack network privileges;
startup errors are reported. The default 0.001-second interval can generate
substantial traffic: use it only against an authorized target and monitor load.
The cluster identity needs permission to get Deployments and pods, list
ReplicaSets and pods, and create `pods/exec` in the namespace.

Job records are stored on the server in
`~/.local/state/openshift-panel-client/traffic.sqlite3` (override with
`PANEL_TRAFFIC_STATE_FILE`). Keep this file and its adjacent lock file private
and persistent across server restarts, and use the same path for all panel
instances targeting the same cluster. Deleting the state file loses the
ability to stop recorded processes through the panel. Pod/container replacement
ends the old job; Stop clears its record after checking the original identity.
If a start or stop fails or times out, the result may be uncertain and its record
is retained. Retry Stop; if verification fails, inspect the original pod manually.

## Run locally

Requirements: Python 3, the `oc` CLI, and OpenShift credentials permitted to
create, list, and delete `network-attachment-definitions`,
`connectnetworkdefinitions`, and `deployments` in the selected namespaces. The corresponding
OpenShift CRDs must be installed. Set the credentials and API URL in the server
environment. Use a least-privilege account rather than cluster-admin where
possible:

```sh
export OPENSHIFT_SERVER="https://api.oc.dc-fabric-lab:6443"
export OPENSHIFT_USERNAME="kubeadmin"
read -rs -p "OpenShift password: " OPENSHIFT_PASSWORD; echo
export OPENSHIFT_PASSWORD
# If the cluster uses a private CA:
export OPENSHIFT_CA_FILE="/path/to/cluster-ca.pem"
python3 server.py
```

Replace the URL and CA path if your cluster uses different values; omit
`OPENSHIFT_CA_FILE` when the system trust store already trusts the cluster.
The API host must resolve on the server and its certificate must match the URL.

### OpenShift TLS verification

To skip certificate verification instead, unset the CA file and explicitly opt in:

```sh
unset OPENSHIFT_CA_FILE
export OPENSHIFT_INSECURE_SKIP_TLS_VERIFY=true
```

Set this before starting the server. HTTPS remains encrypted, but the server's
identity is not verified: an attacker could intercept the connection and steal
the OpenShift password or token. Use a verified CA instead whenever possible.
The option defaults to `false` and cannot be combined with `OPENSHIFT_CA_FILE`.
To re-enable verification, unset the option or set it to `false` and configure
a trusted CA if needed. Restart the server after changing these settings.

`oc login` reads the password from standard input (it must not contain
whitespace), and uses a temporary, private kubeconfig per request. The
existing kubeconfig is not modified. Credentials are never sent to the browser.
Rotate the cluster administrator password shared in chat.

Open `http://127.0.0.1:8765`. **The page does not authenticate its visitors.**
Anyone who can reach it can generate network traffic and list, create, or delete resources, including
Deployments that run arbitrary container images, with the configured OpenShift
identity. This includes other local users. Only run it where access is restricted.

## Grafana integration

Serve the panel behind a TLS-enabled reverse proxy that authenticates and
authorizes every request, including the API. Keep the backend bound to
loopback and restrict local access to the host. Grafana embedding alone does
not protect the panel. The backend uses one shared OpenShift identity and does
not provide per-user OpenShift authorization or auditing. Configure the proxy
to preserve the public `Host` header. Set:

```sh
export PANEL_ORIGIN="https://panel.example.com"
export GRAFANA_ORIGIN="https://grafana.example.com"
python3 server.py
```

Use the relevant resource page URL in an iframe-capable Grafana panel. `GRAFANA_ORIGIN` allows
that exact origin to frame the page; omit it to allow only same-origin framing.
Do not embed an HTTP panel in HTTPS Grafana (browsers block mixed content).
Grafana and proxy policies must also permit embedding the panel. This is a
standalone page, not a packaged Grafana plugin.

The backend listens on `127.0.0.1:8765` by default. `PANEL_BIND` and
`PANEL_PORT` change the listener; `PANEL_ORIGIN` must match the browser-facing
scheme, host, and port, with no path. Do not expose the backend directly on a
public interface. If the panel is served below a URL path rather than at an
origin root, configure the proxy to serve it at the root of a dedicated origin.

## Tests

```sh
python3 -m unittest -v
```
