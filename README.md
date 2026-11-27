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
public interface. A proxy may alternatively serve the panel below a path by
stripping that prefix before forwarding requests; retain the public `Host`
header and set `PANEL_ORIGIN` to the browser-facing origin.

### Grafana proxy integration

The lab dashboard is [OpenShift Network Panel](http://100.110.2.16:3000/d/openshift-network-panel/openshift-network-panel).
Sign in to Grafana, then use the navigation within the embedded panel.

The `grafana/openshift-panel.locations.conf` file contains location blocks for
the existing Grafana nginx proxy. They route `/openshift-panel/` to the panel
and check Grafana's `/api/user` for every page, asset and API request. This
requires an actual Grafana login; anonymous Grafana users are rejected. Any
logged-in Grafana user can operate the panel with its shared OpenShift identity,
regardless of their Grafana role. Restrict Grafana accounts accordingly, and
use an authenticated HTTPS reverse proxy: HTTP exposes session cookies and
operations to network observers. Internal access to the panel Service must
also be restricted independently; it does not authenticate callers.

These location blocks must be installed inside the existing proxy's `server`
block without replacing its other routes, and nginx must be reloaded. Set
`panel.origin` to the browser-facing Grafana origin. A Grafana text panel in
HTML mode can then use `/openshift-panel/traffic` as its iframe URL. Grafana
must permit that HTML; disabling its HTML sanitization affects all dashboard
editors and is safe only when they are trusted.

The shared OpenStack proxy manifest includes these routes, so reapplying that
integration preserves both panels. Its Grafana deployment patch also keeps
anonymous users at Viewer; a `telemetry-stack` Helm upgrade can revert that
patch and must be followed by reapplying it. The panel and Grafana use the same
browser origin, so cross-origin CORS headers or Flask are not required.

### Current kind lab configuration

The verified lab deployment uses context `kind-eda-demo`, namespace
`eda-telemetry`, Helm release `panel`, and image
`openshift-panel-client:1.0.1`. Its `panel.origin` and `panel.grafanaOrigin`
are both `http://100.110.2.16:3000`, and the pod maps
`api.oc.dc-fabric-lab` to `100.96.40.10`. OpenShift TLS verification is
currently **disabled**; Grafana is also accessed over HTTP. Both choices carry
the risks described above and should be replaced with authenticated HTTPS and
a verified OpenShift CA.

The panel Service is ClusterIP; the browser reaches it through Grafana's
`/openshift-panel/` proxy. Signed-in Grafana users can use the configured
OpenShift identity, while anonymous requests to that path are denied. Grafana's
anonymous role is currently Viewer, and its global HTML sanitization is
disabled. The shared OpenStack proxy ConfigMap and Grafana deployment patch
are in `../openstack-panel-client/deploy/grafana/`; changes to that separate
Helm-managed Grafana deployment can be reverted by a `telemetry-stack` upgrade.

The chart defaults shown below are not the current lab overrides. In
particular, a bare port-forward to `127.0.0.1:8765` will not match the deployed
`panel.origin` and will be rejected. Use the Grafana URL for this release, or
deliberately update `panel.origin` before using a different browser origin.

## Container and Helm on kind

The `Dockerfile` packages the app with Python and the OpenShift CLI. Build the
image and load it into the kind cluster on the host running that cluster:

```sh
docker build -t openshift-panel-client:1.0.0 .
kind load docker-image openshift-panel-client:1.0.0 --name eda-demo
```

For the remote kind host at `100.110.2.16`, which has Docker but no `kind`
command, stream the build context through a trusted SSH connection and import
the image into the node's containerd. For example, from the project directory
(after independently verifying the SSH host key):

```sh
tar -cf - Dockerfile server.py traffic.py app.js style.css \
  index.html nad.html cnd.html deploy.html traffic.html |
  ssh root@100.110.2.16 docker build -t openshift-panel-client:1.0.0 -
ssh root@100.110.2.16 \
  'bash -o pipefail -c "docker save openshift-panel-client:1.0.0 | docker exec -i eda-demo-control-plane ctr -n k8s.io images import -"'
```

Ensure the host and node names match your cluster, and load the image on every
node that may run the pod. Use a new image tag when updating an existing
deployment so that `IfNotPresent` does not use a cached old image. For a registry instead, set
`image.repository`, `image.tag`, and `image.pullPolicy` to a reachable image.

Create a Kubernetes Secret **in the kind cluster**, not in OpenShift, with
keys `username` and `password`. For example, the following prompts for the
password, avoids putting it in the command line, and removes its temporary
files. Use an account with the OpenShift permissions described above:

```sh
umask 077
secret_dir=$(mktemp -d)
trap 'rm -f "$secret_dir/username" "$secret_dir/password"; rmdir "$secret_dir"' EXIT
printf '%s' 'kubeadmin' > "$secret_dir/username"
read -rs -p "OpenShift password: " password; echo
printf '%s' "$password" > "$secret_dir/password"
unset password
kubectl --context kind-eda-demo -n eda-telemetry create secret generic openshift-panel-credentials \
  --from-file=username="$secret_dir/username" --from-file=password="$secret_dir/password"
rm -f "$secret_dir/username" "$secret_dir/password"
rmdir "$secret_dir"
trap - EXIT
```

Kubernetes Secrets need appropriate cluster RBAC and encryption at rest; they
are not automatically encrypted merely because they are base64 encoded. The
chart references an existing Secret; passwords must not be put in Helm values
or passed via `--set`, which would store them in Helm release history.

Install the chart, setting `openshift.server` to the actual API URL if it
differs:

```sh
helm upgrade --install panel ./helm/openshift-panel \
  --kube-context kind-eda-demo --namespace eda-telemetry --create-namespace \
  --set openshift.existingSecret=openshift-panel-credentials
kubectl --context kind-eda-demo -n eda-telemetry rollout status deployment/panel-openshift-panel
```

The pod must resolve and reach the OpenShift API. If the cluster's DNS cannot
resolve the hostname, pass a verified address using Helm values, for example
`--set 'hostAliases[0].ip=100.96.40.10' --set 'hostAliases[0].hostnames[0]=api.oc.dc-fabric-lab'`.
TLS verification is on by default. For a private CA, create a Kubernetes Secret
with a `ca.crt` key and set `openshift.caSecret` to its name. Alternatively,
only when explicitly accepting the risk described above, set
`openshift.insecureSkipTLSVerify=true`; do not set a CA at the same time.

To access the default origin locally:

```sh
kubectl --context kind-eda-demo -n eda-telemetry port-forward service/panel-openshift-panel 8765:8765
```

Then open `http://127.0.0.1:8765/`. If that local port is in use, choose a
different local port and update `panel.origin` to match it. For Grafana, set
`panel.origin` to the actual browser-facing origin, `panel.grafanaOrigin` to
Grafana's origin, and use an authenticated TLS reverse proxy. The Service is
ClusterIP only, **but the app has no authentication**: other workloads or
cluster users with network access can use its OpenShift identity. Restrict
cluster and proxy access accordingly; a ClusterIP is not an authorization
boundary.

The chart uses one replica and a persistent volume claim for traffic job
records; it deliberately uses a Recreate rollout to avoid running two pods
against separate local state. Helm retains the generated PVC on uninstall so
that running jobs can still be stopped after reinstalling. To reuse it, set
`persistence.existingClaim=panel-openshift-panel-state`; back up and protect
the claim. The readiness check only confirms that the panel is listening, not
that OpenShift login or connectivity works.

## Tests

```sh
python3 -m unittest -v
```
