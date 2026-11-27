"""Manage individually identifiable ping processes in Deployment pods."""

import fcntl
import ipaddress
import json
import os
import re
import secrets
import sqlite3
import subprocess
from contextlib import contextmanager
from decimal import Decimal
from pathlib import Path


START_SCRIPT = r"""
token=$1; address=$2; interval=$3
dir=/tmp/openshift-panel-traffic-$token
umask 077
mkdir "$dir" || exit 1
sh -c '
token=$0; address=$1; interval=$2; dir=$3
echo $$ > "$dir/pid"
child=
trap '"'"'if [ -n "$child" ]; then kill "$child" 2>/dev/null; wait "$child" 2>/dev/null; fi; echo stopped > "$dir/stopped"; exit 0'"'"' TERM INT
(ulimit -f 8 || exit 1; exec ping -n -i "$interval" "$address") >/dev/null 2>"$dir/log" &
child=$!
echo "$child" > "$dir/child"
wait "$child"
code=$?
echo "$code" > "$dir/exit"
exit "$code"
' "$token" "$address" "$interval" "$dir" </dev/null >"$dir/log" 2>&1 &
sleep 1
if [ -f "$dir/exit" ]; then
  cat "$dir/log" >&2
  echo "ping exited immediately" >&2
  exit 1
fi
if [ ! -s "$dir/pid" ] || [ ! -s "$dir/child" ] || ! kill -0 "$(cat "$dir/pid")" 2>/dev/null; then
  echo "Could not confirm ping started" >&2
  exit 1
fi
echo started
"""

STOP_SCRIPT = r"""
token=$1
dir=/tmp/openshift-panel-traffic-$token
if [ ! -d "$dir" ] || [ ! -s "$dir/pid" ]; then
  echo "Cannot verify the original process; inspect the pod manually." >&2
  exit 1
fi
pid=$(cat "$dir/pid")
case "$pid" in *[!0-9]*|'') echo "Invalid process record" >&2; exit 1;; esac
if [ ! -f "$dir/stopped" ] && [ ! -f "$dir/exit" ] && kill -0 "$pid" 2>/dev/null; then
  if [ ! -r "/proc/$pid/cmdline" ] || ! tr '\000' '\n' < "/proc/$pid/cmdline" | grep -Fx "$token" >/dev/null; then
    echo "Process identity cannot be verified; no signal sent." >&2
    exit 1
  fi
  kill -TERM "$pid" || exit 1
  count=0
  while [ ! -f "$dir/stopped" ] && [ ! -f "$dir/exit" ] && [ "$count" -lt 5 ]; do
    sleep 1
    count=$((count + 1))
  done
fi
if [ ! -f "$dir/stopped" ] && [ ! -f "$dir/exit" ]; then
  echo "Cannot confirm ping stopped; inspect the pod manually." >&2
  exit 1
fi
if ! rm -f "$dir/pid" "$dir/child" "$dir/stopped" "$dir/exit" "$dir/log" || ! rmdir "$dir"; then
  echo "stopped; warning: could not remove the traffic files in $dir"
  exit 0
fi
echo stopped
"""


class TrafficError(Exception):
    def __init__(self, message, status=502):
        super().__init__(message)
        self.status = status


def validate_target(data):
    address = data.get("address")
    interval = data.get("interval")
    if not isinstance(address, str) or len(address) > 64:
        raise ValueError("address must be an IP address.")
    try:
        ipaddress.ip_address(address)
    except ValueError as exc:
        raise ValueError("address must be an IP address.") from exc
    if not isinstance(interval, str) or not re.fullmatch(r"[0-9]{1,10}(?:\.[0-9]{1,10})?", interval):
        raise ValueError("interval must be a positive number of seconds.")
    if Decimal(interval) <= 0:
        raise ValueError("interval must be a positive number of seconds.")
    return address, interval


def controller_uid(item, kind):
    refs = item.get("metadata", {}).get("ownerReferences", [])
    for ref in refs:
        if ref.get("kind") == kind and ref.get("controller") is True:
            return ref.get("uid")
    return None


def select_pod(deployment, replicasets, pods):
    uid = deployment.get("metadata", {}).get("uid")
    if not uid:
        raise TrafficError("Deployment response does not contain a UID.")
    rs_uids = {
        item.get("metadata", {}).get("uid")
        for item in replicasets
        if controller_uid(item, "Deployment") == uid and item.get("metadata", {}).get("uid")
    }
    candidates = []
    for pod in pods:
        meta = pod.get("metadata", {})
        if (controller_uid(pod, "ReplicaSet") not in rs_uids
                or meta.get("deletionTimestamp") or pod.get("status", {}).get("phase") != "Running"):
            continue
        for container in pod.get("status", {}).get("containerStatuses", []):
            if container.get("state", {}).get("running") is not None and container.get("containerID"):
                if meta.get("name") and meta.get("uid") and container.get("name"):
                    candidates.append((meta["name"], meta["uid"], container["name"], container["containerID"]))
                break
    if not candidates:
        raise TrafficError("No running pod and container owned by this Deployment were found.", 409)
    return sorted(candidates)[0]


class TrafficManager:
    def __init__(self, state_path):
        self.path = Path(state_path)

    @contextmanager
    def state(self):
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd = os.open(str(self.path) + ".lock", os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            state_fd = os.open(self.path, os.O_CREAT | os.O_RDWR, 0o600)
            os.close(state_fd)
            db = sqlite3.connect(self.path)
            try:
                db.execute(
                    "CREATE TABLE IF NOT EXISTS jobs (cluster TEXT, namespace TEXT, deployment TEXT, "
                    "pod TEXT, pod_uid TEXT, container TEXT, container_id TEXT, token TEXT, "
                    "PRIMARY KEY (cluster, namespace, deployment))"
                )
                db.commit()
                yield db
            finally:
                db.close()
        finally:
            os.close(fd)

    @staticmethod
    def get_json(run, args):
        result = run(args)
        if result.returncode:
            raise TrafficError(result.stderr.strip()[:4000] or "OpenShift request failed.")
        try:
            data = json.loads(result.stdout)
            if not isinstance(data, dict):
                raise ValueError("Expected an object.")
            return data
        except ValueError as exc:
            raise TrafficError(f"Invalid OpenShift response: {exc}") from exc

    def start(self, cluster, namespace, name, address, interval, run):
        with self.state() as db:
            key = (cluster, namespace, name)
            if db.execute("SELECT 1 FROM jobs WHERE cluster=? AND namespace=? AND deployment=?", key).fetchone():
                raise TrafficError("A traffic job is already recorded for this Deployment. Stop it before starting another.", 409)
            deployment = self.get_json(run, ["get", "deployments.apps", name, "-n", namespace, "-o", "json"])
            rs = self.get_json(run, ["get", "replicasets.apps", "-n", namespace, "-o", "json"])
            pods = self.get_json(run, ["get", "pods", "-n", namespace, "-o", "json"])
            if not isinstance(rs.get("items"), list) or not isinstance(pods.get("items"), list):
                raise TrafficError("Invalid OpenShift response: expected an items array.")
            pod, pod_uid, container, container_id = select_pod(deployment, rs["items"], pods["items"])
            token = secrets.token_hex(16)
            db.execute("INSERT INTO jobs VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                       (*key, pod, pod_uid, container, container_id, token))
            db.commit()
            try:
                result = run(["exec", "-n", namespace, pod, "-c", container, "--",
                              "sh", "-c", START_SCRIPT, "panel", token, address, interval])
            except (subprocess.TimeoutExpired, OSError) as exc:
                raise TrafficError(f"Start outcome is uncertain: {exc}. Use Stop or inspect the pod.", 502) from exc
            if result.returncode:
                raise TrafficError(
                    f"Could not confirm traffic started: {result.stderr.strip()[:3500] or 'exec failed'}. "
                    "A job record was retained; use Stop or inspect the pod."
                )
            return f"Traffic started from pod {pod}, container {container}, to {address} every {interval} seconds."

    def stop(self, cluster, namespace, name, run):
        with self.state() as db:
            key = (cluster, namespace, name)
            row = db.execute(
                "SELECT pod, pod_uid, container, container_id, token FROM jobs "
                "WHERE cluster=? AND namespace=? AND deployment=?", key,
            ).fetchone()
            if not row:
                raise TrafficError("No traffic job is recorded for this Deployment.", 404)
            pod, pod_uid, container, container_id, token = row
            result = run(["get", "pod", pod, "-n", namespace, "--ignore-not-found", "-o", "json"])
            if result.returncode:
                raise TrafficError(result.stderr.strip()[:4000] or "Could not inspect the original pod.")
            if not result.stdout.strip():
                message = f"The original pod {pod} no longer exists; its traffic has stopped."
            else:
                try:
                    current = json.loads(result.stdout)
                    if not isinstance(current, dict) or not current.get("metadata", {}).get("uid"):
                        raise ValueError("Missing pod UID.")
                except ValueError as exc:
                    raise TrafficError(f"Invalid OpenShift pod response: {exc}") from exc
                if current["metadata"]["uid"] != pod_uid:
                    message = f"The original pod {pod} was replaced; its traffic has stopped."
                else:
                    statuses = current.get("status", {}).get("containerStatuses", [])
                    status = next((item for item in statuses if item.get("name") == container), None)
                    if not status or not status.get("containerID"):
                        raise TrafficError("Cannot verify the original container; the traffic job was retained.")
                    if status["containerID"] != container_id:
                        message = f"The original container in pod {pod} was replaced; its traffic has stopped."
                    else:
                        result = run(["exec", "-n", namespace, pod, "-c", container, "--",
                                      "sh", "-c", STOP_SCRIPT, "panel", token])
                        if result.returncode:
                            raise TrafficError(result.stderr.strip()[:4000] or "Could not confirm traffic stopped.")
                        message = f"Traffic stopped in pod {pod}, container {container}."
                        if result.stdout.strip() != "stopped":
                            message += f" {result.stdout.strip()[:1000]}"
            db.execute("DELETE FROM jobs WHERE cluster=? AND namespace=? AND deployment=?", key)
            db.commit()
            return message
