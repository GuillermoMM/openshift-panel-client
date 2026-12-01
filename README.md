# OpenShift panel for Grafana

Manage OpenShift networking and workloads from a Grafana dashboard:

## Demo

![OpenShift panel demo](./openshift-gift.gif)

| Page | Actions | URL through Grafana |
| --- | --- | --- |
| Network attachments | Create, refresh, delete macvlan NADs | `/openshift-panel/nad` |
| Connect networks | Create, refresh, delete CNDs | `/openshift-panel/cnd` |
| Deployments | Create, refresh, delete Deployments | `/openshift-panel/deploy` |
| Traffic | Start and stop pod ping traffic | `/openshift-panel/traffic` |

**Already installed?** Open the [OpenShift Network Panel dashboard](http://100.110.2.16:3000/d/openshift-network-panel/openshift-network-panel)
and sign in. To add another Grafana panel, go straight to
[step 5](#5-add-the-iframe-to-a-grafana-dashboard).

## How it works

```text
Browser → Grafana nginx proxy → OpenShift panel → OpenShift API
          /openshift-panel/     port 8765
          checks Grafana login
```

The browser uses Grafana's address, not `127.0.0.1:8765`. Both the page and its
API requests go through the same proxy, so Flask-CORS is not needed.

The instructions below use the existing lab:

| Setting | Value |
| --- | --- |
| Kubernetes context | `kind-eda-demo` |
| Namespace | `eda-telemetry` |
| Helm release | `panel` |
| Panel Service | `panel-openshift-panel:8765` |
| Grafana Deployment and Service | `grafana` |
| Grafana address | `http://100.110.2.16:3000` |
| OpenShift API | `https://api.oc.dc-fabric-lab:6443` |
| OpenShift API IP | `100.96.40.10` |
| Installed panel image | `openshift-panel-client:1.0.1` |

**Security:** the app has no separate login. The OpenShift proxy route requires
a Grafana login, but **any signed-in Grafana user**, including a Viewer, can
operate it with the shared OpenShift identity. Restrict Grafana accounts and
direct access to the panel Service. Use HTTPS and a least-privilege OpenShift
account outside the trusted lab.

## 1. Prepare the deployment

You need Docker, Helm, kubectl, access to the kind cluster, and OpenShift
credentials. The OpenShift cluster must have the NAD and CND CRDs installed.
The configured identity needs permission to manage NADs, CNDs, and Deployments;
traffic also needs access to Deployments, ReplicaSets, pods, and `pods/exec`.

Run commands in Bash from the project directory:

```sh
cd /root/projects/openshift-panel-client
kubectl --context kind-eda-demo get nodes
kubectl --context kind-eda-demo create namespace eda-telemetry \
  --dry-run=client -o yaml | kubectl --context kind-eda-demo apply -f -
```

All Kubernetes commands below target **kind**, not the OpenShift cluster.

## 2. Build and load the image

On the host running kind:

```sh
docker build -t openshift-panel-client:1.0.1 .
kind load docker-image openshift-panel-client:1.0.1 --name eda-demo
```

Use a **new image tag** for later code changes and update the Helm command in
step 3. Reusing a cached tag can leave the old code running.

### Alternative: the remote lab host has Docker but no kind command

From the project directory, after verifying the SSH host key:

```sh
tar -cf - Dockerfile server.py traffic.py app.js style.css \
  index.html nad.html cnd.html deploy.html traffic.html |
  ssh root@100.110.2.16 docker build -t openshift-panel-client:1.0.1 -
ssh root@100.110.2.16 \
  'bash -o pipefail -c "docker save openshift-panel-client:1.0.1 | docker exec -i eda-demo-control-plane ctr -n k8s.io images import -"'
```

This imports the image into the lab's single kind node. For a multi-node
cluster, load it on every eligible node, or use a reachable image registry.

## 3. Configure credentials and install with Helm

### Create the credentials Secret

For a new installation, run this once. It prompts for the password without
putting it in command arguments or Helm history. Change the username if needed.
If the Secret already exists, reuse it rather than recreating it.

```sh
(
  set -e
  umask 077
  secret_dir=$(mktemp -d)
  trap 'rm -f "$secret_dir/username" "$secret_dir/password"; rmdir "$secret_dir"' EXIT
  printf '%s' 'kubeadmin' > "$secret_dir/username"
  read -rs -p "OpenShift password: " password; echo
  printf '%s' "$password" > "$secret_dir/password"
  unset password
  kubectl --context kind-eda-demo -n eda-telemetry \
    create secret generic openshift-panel-credentials \
    --from-file=username="$secret_dir/username" \
    --from-file=password="$secret_dir/password"
)
```

Do not store passwords in Git, dashboard HTML, Helm values, or `--set` options.
Protect Kubernetes Secrets with RBAC and encryption at rest. Rotate credentials
previously shared in chat.

### Choose OpenShift certificate verification

**Recommended:** obtain the cluster CA from a trusted administrator and create
a Secret containing it:

```sh
kubectl --context kind-eda-demo -n eda-telemetry \
  create secret generic openshift-panel-ca \
  --from-file=ca.crt=/path/to/verified-cluster-ca.pem
```

Then install the panel:

```sh
helm upgrade --install panel ./helm/openshift-panel \
  --kube-context kind-eda-demo --namespace eda-telemetry \
  --set image.tag=1.0.1 \
  --set openshift.existingSecret=openshift-panel-credentials \
  --set openshift.caSecret=openshift-panel-ca \
  --set openshift.insecureSkipTLSVerify=false \
  --set 'hostAliases[0].ip=100.96.40.10' \
  --set 'hostAliases[0].hostnames[0]=api.oc.dc-fabric-lab' \
  --set-string panel.origin=http://100.110.2.16:3000 \
  --set-string panel.grafanaOrigin=http://100.110.2.16:3000 \
  --wait --timeout 120s
```

The current lab has OpenShift TLS verification **disabled**. To reproduce that
lab-only setting, replace `--set openshift.caSecret=openshift-panel-ca` with
`--set-string openshift.caSecret=` and change
`--set openshift.insecureSkipTLSVerify=false` to
`--set openshift.insecureSkipTLSVerify=true`. Do not combine a CA with TLS bypass.
Bypass permits impersonation of the API server and theft of the credentials.

If the OpenShift certificate is already trusted by the container's system trust
store, leave `openshift.caSecret` empty and verification enabled.

`panel.origin` must match Grafana's **browser-facing scheme, host, and port**,
without a path. Change both origin values if Grafana's address changes.
The hostname mapping lets the pod find the private API; omit it if DNS already
resolves correctly. For another cluster, also set `openshift.server`.

When updating an existing release, first inspect
`helm --kube-context kind-eda-demo -n eda-telemetry get values panel`
and preserve any additional overrides you still need.

## 4. Configure Grafana's proxy and HTML support

This step assumes Grafana is already installed in the lab. The shared manifests
in [the OpenStack project](../openstack-panel-client/deploy/grafana/) preserve
both panels. They:

- Add an nginx sidecar listening on port `3001`.
- Route `/openshift-panel/` to the panel and check Grafana's `/api/user`.
- Keep `/openstackclient/` and its existing API routes.
- Set `GF_PANELS_DISABLE_SANITIZE_HTML=true` so Text panels can render iframes.
- Set anonymous Grafana users to Viewer, not Admin.
- Point the Grafana Service at nginx port `3001`, which forwards other requests
  to Grafana on port `3000`.

From the OpenShift project directory, apply the lab configuration:

```sh
kubectl --context kind-eda-demo apply \
  -f ../openstack-panel-client/deploy/grafana/proxy-configmap.yaml
kubectl --context kind-eda-demo -n eda-telemetry \
  patch deployment grafana --type=strategic \
  --patch-file ../openstack-panel-client/deploy/grafana/deployment-patch.yaml
kubectl --context kind-eda-demo -n eda-telemetry \
  rollout restart deployment/grafana
kubectl --context kind-eda-demo -n eda-telemetry \
  rollout status deployment/grafana
kubectl --context kind-eda-demo -n eda-telemetry \
  patch service grafana --type=strategic \
  --patch-file ../openstack-panel-client/deploy/grafana/service-patch.yaml
```

The restart also reloads nginx after ConfigMap-only changes. For another
installation, adapt resource names and merge the routes from
[openshift-panel.locations.conf](grafana/openshift-panel.locations.conf) into
its existing nginx `server` block; do not overwrite unrelated routes.

**Important:** HTML sanitization is disabled globally, so only trusted users
should be allowed to edit dashboards. These patches are outside the owning
`telemetry-stack` Helm release and may need reapplying after its upgrades.
They do not change the existing OpenStack routes' access controls.

## 5. Add the iframe to a Grafana dashboard

1. Open `http://100.110.2.16:3000` and **sign in** with dashboard-edit permission.
2. Open a dashboard and select **Edit → Add visualization** (or **Add panel**,
   depending on the Grafana version).
3. Choose the **Text** visualization and set its **Mode** to **HTML**.
4. Paste the OpenShift iframe below into the content field.
5. Apply the panel changes, resize the panel to fit, and **Save dashboard**.

### OpenShift panel: paste this

```html
<p>Sign in to Grafana to use these controls. Any signed-in Grafana user can operate the panel with its shared OpenShift identity.</p><iframe title="OpenShift network panel" src="/openshift-panel/nad" style="width:100%;height:800px;border:0"></iframe>
```

Use `/openshift-panel/` for the landing page, or change the final path to
`cnd`, `deploy`, or `traffic` to open another page. The example opens the NAD
page; resize the Grafana panel to accommodate the 800-pixel iframe.

The relative `src` keeps requests on Grafana's origin. Do not use
`http://127.0.0.1:8765` here: in an iframe that address points to the viewer's
computer, not the Kubernetes Service. No Grafana credentials belong in the HTML.

### Alternative: import the supplied OpenShift dashboard

From the project directory, replace the username below. curl prompts for the
Grafana password:

```sh
curl --fail-with-body --user YOUR_GRAFANA_USERNAME \
  -H 'Content-Type: application/json' \
  --data-binary @grafana/dashboard.json \
  http://100.110.2.16:3000/api/dashboards/db
```

[dashboard.json](grafana/dashboard.json) is a dashboard **API wrapper**, not
a raw UI import file; extract its `dashboard` object for a UI import. It uses
`overwrite=false` to protect an existing dashboard. If already installed, edit
the existing dashboard instead.

## 6. Check that it works

```sh
kubectl --context kind-eda-demo -n eda-telemetry \
  get deployments grafana panel-openshift-panel
kubectl --context kind-eda-demo -n eda-telemetry \
  get pvc panel-openshift-panel-state
curl -s -o /dev/null -w '%{http_code}\n' \
  http://100.110.2.16:3000/openshift-panel/traffic
```

Expect ready Deployments, a Bound PVC, and **401** from curl without a Grafana
session. Then sign in through the browser, open the dashboard, and use
**Refresh** in a known OpenShift namespace. A ready pod alone does not verify
OpenShift credentials or connectivity.

| Problem | Check |
| --- | --- |
| Blank panel or iframe shown as text | Text visualization is in HTML mode; Grafana has `GF_PANELS_DISABLE_SANITIZE_HTML=true` and was restarted. |
| 401 from the OpenShift panel | Sign in to Grafana on the same origin. Anonymous access is intentionally rejected. |
| 404 or 502 | Confirm nginx routes, Grafana Service target port `3001`, and the panel Service/endpoints. |
| Origin rejected or browser blocks embedding | Match `panel.origin` and `panel.grafanaOrigin` to the browser address. Do not embed HTTP content in HTTPS Grafana. |
| OpenShift login or refresh fails | Check credentials, namespace permissions, API reachability, DNS/host alias, and trusted CA. |
| Integration disappears after a Grafana Helm upgrade | Reapply step 4, or incorporate the settings into the owning chart. |

Useful logs:

```sh
kubectl --context kind-eda-demo -n eda-telemetry \
  logs deployment/grafana -c openstackclient-proxy --tail=100
kubectl --context kind-eda-demo -n eda-telemetry \
  logs deployment/panel-openshift-panel --tail=100
```

## Using the pages

- **NAD:** select a namespace, create a macvlan attachment using Whereabouts,
  or refresh and delete an existing attachment. Create and management namespace
  fields are independent; deletion requires confirmation.
- **CND:** add subnets with optional bridge domains and NAD references, one
  `namespace/name` per line. Suggestions come from the selected namespace;
  cross-namespace references can be entered manually. The form does not cover
  every CND field, such as routers or IP addresses.
- **Deployments:** create a Deployment with one container, replicas, image,
  project label, optional port, and optional network attachments. NADs are
  discovered automatically in its namespace. Enter command and arguments as
  JSON arrays; `[]` uses image defaults. Attachments accept `name` or
  `namespace/name`, separated by commas or newlines. Changing namespaces
  reloads suggestions without clearing entered references. Check existing
  workload selectors for overlap; deleting a Deployment can terminate its pods.
- **Traffic:** refresh Deployments, select one, enter a destination IP and ping
  interval in seconds, then select **Start** or **Stop**. Only use authorized
  targets; `0.001` seconds can generate substantial traffic.

### Traffic requirements and persistence

Traffic runs in **one running container in one pod per Deployment**, not every
replica. The container needs `sh`, `ping`, `sleep`, `cat`, `tr`, `grep`, `rm`,
`rmdir`, `/proc`, writable `/tmp`, and permission to send ICMP at the chosen
interval. Short intervals may be rejected by the container's ping permissions.

One job per Deployment is allowed. Output is not shown and jobs are not
monitored after startup; excessive error output can end a job. Jobs do not move
to replacement pods. Stop checks the original pod/container; if the Deployment
is missing from the list, use the optional name field to stop its recorded job.
Even an exited job needs Stop to clear its record. If Start or Stop fails or
times out, retry Stop; if verification fails, inspect the original pod manually.

The Helm chart uses one replica, Recreate rollouts, and a retained 1 GiB
ReadWriteOnce PVC named `panel-openshift-panel-state`. **Keep and protect it**:
losing job records loses the panel's ability to stop those processes.
After uninstall/reinstall, reuse it with
`--set persistence.existingClaim=panel-openshift-panel-state`.

## Optional: run without Kubernetes

Install Python 3 and the `oc` CLI, then run in Bash:

```sh
export OPENSHIFT_SERVER="https://api.oc.dc-fabric-lab:6443"
export OPENSHIFT_USERNAME="kubeadmin"
read -rs -p "OpenShift password: " OPENSHIFT_PASSWORD; echo
export OPENSHIFT_PASSWORD
export OPENSHIFT_CA_FILE="/path/to/verified-cluster-ca.pem"
python3 server.py
```

Open `http://127.0.0.1:8765/`. Omit `OPENSHIFT_CA_FILE` if system trust already
verifies the API. Only for an explicitly accepted lab risk, unset it and set
`OPENSHIFT_INSECURE_SKIP_TLS_VERIFY=true` instead.

The default listener is `127.0.0.1:8765`; `PANEL_BIND` and `PANEL_PORT` override
it. Do not expose it directly: anyone reaching the backend, including other
local users, can use its shared OpenShift identity. For a proxy, preserve the
public Host header, set `PANEL_ORIGIN` to the public origin, and set
`GRAFANA_ORIGIN` if Grafana is on a different origin. Protect every page and API
request with authentication and appropriate authorization.

`oc login` uses a private temporary kubeconfig rather than modifying the
existing one. Its password input must not contain whitespace. Credentials are
never sent to the browser.

Local traffic records default to
`~/.local/state/openshift-panel-client/traffic.sqlite3`; override with
`PANEL_TRAFFIC_STATE_FILE`. Keep the database and its adjacent lock file private
and persistent, and use the same path for instances targeting the same cluster.

## More detail and tests

See the [configuration guide PDF](OpenShift-Panel-Configuration-Guide.pdf) for
the detailed configuration reasoning and lab background.

Application tests:

```sh
python3 -m unittest -v
```
