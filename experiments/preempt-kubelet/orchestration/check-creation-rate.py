#!/usr/bin/env python3

"""
Quick check of the pod creation rate of an orchestration experiment run, from its audit logs.

For each iteration and pod of the experiment (critical KSVCs and interfering resources):
  scale_up      - creation of the scale target (Deployment or RTResource): by the Knative controller
                  for the KSVCs, by kubectl for the interfering resources
  pod_created   - pod creation by the Kube-Manager Controller (ReplicaSet) or Preempt-FaaS

Printed per iteration and over the whole run:
  mean scale_up -> pod_created of the KSVCs, of the interfering resources and of all the pods
  pod creation window (first -> last pod_created) and pod creation rate (pods / window)

The run is searched in ./results/<run> and ./results/<test-case>/<run>.
"""


import argparse
import json
import statistics
from pathlib import Path


# --------------------------------------------------------------------------
# Configuration
# --------------------------------------------------------------------------


RESULTS_BASE_DIR = Path("./results")
CONFIG_FILE = "config.json"
ITERATION_PREFIX = "iteration-"
LOKI_LOGS_FILE = "loki-logs.json"

KNATIVE_CONTROLLER_USER = "system:serviceaccount:knative-serving:controller"
POD_CREATOR_USERS = ["system:serviceaccount:kube-system:replicaset-controller", "system:serviceaccount:realtime:preempt-k8s"]
SCALE_TARGET_RESOURCES = ["deployments", "rtresources"]

KSVC_PREFIX = "knservice-"
INTERFERING_PREFIX = "interfering-"


# --------------------------------------------------------------------------
# Utility Functions
# --------------------------------------------------------------------------


def parse_args():
    """
    Retrieves the input arguments of the script
    """
    parser = argparse.ArgumentParser(description="Quick check of the pod creation rate of an experiment run.")
    parser.add_argument("-e", dest="run", required=True, help="name of the run results directory")
    return parser.parse_args()


def find_run_dir(run):
    """
    Run directory in ./results/<run> or ./results/<test-case>/<run>, None if not found
    """
    if (RESULTS_BASE_DIR / run).is_dir():
        return RESULTS_BASE_DIR / run
    matches = [d for d in RESULTS_BASE_DIR.glob(f"*/{run}") if d.is_dir()]
    if len(matches) != 1:
        return None
    return matches[0]


def scale_target_of_pod(log):
    """
    Name of the scale target (Deployment or RTResource) that owns the pod of a creation event
    """
    labels = log.get("requestObject", {}).get("metadata", {}).get("labels", {})

    # RTResource pods carry the RTResource name
    if "rtresource_name" in labels:
        return labels["rtresource_name"]

    # Deployment pods: owner ReplicaSet name is <deployment>-<pod-template-hash>
    owners = log.get("requestObject", {}).get("metadata", {}).get("ownerReferences", [])
    template_hash = labels.get("pod-template-hash")
    if not owners or template_hash is None:
        return None
    replicaset = owners[0].get("name", "")
    suffix = f"-{template_hash}"
    if not replicaset.endswith(suffix):
        return None
    return replicaset[:-len(suffix)]


def load_iteration(file_path, namespace):
    """
    scale_up and pod_created timestamps (ns) of each scale target of an iteration
    """
    with open(file_path) as f:
        audit_data = json.load(f)

    targets = {}
    for entry in audit_data:
        log = entry.get("log", {})
        t = int(entry.get("timestamp", "0"))
        object_ref = log.get("objectRef", {})
        if log.get("verb") != "create":
            continue
        if object_ref.get("namespace") != namespace:
            continue
        if log.get("responseStatus", {}).get("code") != 201:
            continue

        # Scale target creation: Knative controller (KSVCs) or kubectl (interfering resources)
        if object_ref.get("resource") in SCALE_TARGET_RESOURCES:
            name = object_ref.get("name", "")
            user = log.get("user", {}).get("username", "")
            if name.startswith(KSVC_PREFIX) and user != KNATIVE_CONTROLLER_USER:
                continue
            if not name.startswith(KSVC_PREFIX) and not name.startswith(INTERFERING_PREFIX):
                continue
            targets.setdefault(name, {}).setdefault("scale_up", t)
            continue

        # Pod creation by the Kube-Manager Controller or Preempt-FaaS
        if object_ref.get("resource") == "pods" and object_ref.get("subresource") is None:
            if log.get("user", {}).get("username") not in POD_CREATOR_USERS:
                continue
            name = scale_target_of_pod(log)
            if name is None:
                continue
            targets.setdefault(name, {}).setdefault("pod_created", t)

    return targets


def mean_s(values):
    """
    Mean in seconds of a list of nanosecond values, '-' if empty
    """
    if not values:
        return "-"
    return f"{statistics.mean(values) / 1e9:.3f} s"


# --------------------------------------------------------------------------
# Main Function
# --------------------------------------------------------------------------


def main():
    args = parse_args()

    run_dir = find_run_dir(args.run)
    if run_dir is None:
        raise SystemExit(f"Error: run '{args.run}' not found (or found more than once) in {RESULTS_BASE_DIR}")
    with open(run_dir / CONFIG_FILE) as f:
        config = json.load(f)
    namespace = config["namespace"]
    expected = config["numberOfServices"] + config["numberOfInterferingResources"]

    iteration_dirs = sorted(run_dir.glob(f"{ITERATION_PREFIX}*"),
                            key=lambda d: int(d.name.removeprefix(ITERATION_PREFIX)))

    print(f"Run {run_dir} ({config['testType']}, {config['kubeletType']} kubelet)")
    print("")
    print(f"{'iter':>4} {'pods':>5} {'KSVC':>10} {'interfering':>12} {'all':>10} {'window':>10} {'rate':>12}")

    all_ksvc = []
    all_interfering = []
    rates = []
    for iteration_dir in iteration_dirs:
        iteration = int(iteration_dir.name.removeprefix(ITERATION_PREFIX))
        targets = load_iteration(iteration_dir / LOKI_LOGS_FILE, namespace)

        ksvc = []
        interfering = []
        created = []
        for name, events in targets.items():
            if "scale_up" not in events or "pod_created" not in events:
                continue
            interval = events["pod_created"] - events["scale_up"]
            created.append(events["pod_created"])
            if name.startswith(KSVC_PREFIX):
                ksvc.append(interval)
            else:
                interfering.append(interval)

        if len(created) != expected:
            print(f"{iteration:>4} WARNING: {len(created)} complete pods, expected {expected}")

        window = (max(created) - min(created)) / 1e9 if len(created) > 1 else 0
        rate = len(created) / window if window > 0 else 0
        rates.append(rate)
        all_ksvc += ksvc
        all_interfering += interfering

        print(f"{iteration:>4} {len(created):>5} {mean_s(ksvc):>10} {mean_s(interfering):>12} "
              f"{mean_s(ksvc + interfering):>10} {window:>8.3f} s {rate:>7.1f} pod/s")

    print("")
    print(f"Mean scale_up -> pod_created over the run: KSVC {mean_s(all_ksvc)}, "
          f"interfering {mean_s(all_interfering)}, all {mean_s(all_ksvc + all_interfering)}")
    print(f"Mean pod creation rate over the iterations: {statistics.mean(rates):.1f} pod/s")


# --------------------------------------------------------------------------
# Entry Point
# --------------------------------------------------------------------------


if __name__ == "__main__":
    main()
