#!/usr/bin/env python3

"""
Plots the introduction figures: the critical KSVCs creation times with the Vanilla K8s
control plane and with Preempt-FaaS, both on top of the Vanilla Kubelet.

For each scenario the run is selected from ./results/<scenario>/ by its position [-e],
counting from 1 in chronological order, and its analysis/events.csv is read. Only the critical
Knative services whose criticality level falls in [1, 10] are considered.

For each iteration and service the following intervals are computed from the events timestamps:
  scale_up -> pod_created             - control plane contribution
  pod_created -> container_started    - kubelet contribution
  scale_up -> container_started       - full creation

Output files in ./results/analysis-plots/<index>, where <index> is the run position [-e]:
  intro.pdf           - box plots of the three intervals, vanilla-vanilla and patch-vanilla
  intro-timeline.pdf  - per service timeline from the scale-up, one panel per scenario, with the
                        control plane and kubelet contributions of the first iteration only
The plots are skipped if any of the scenarios has no run at the requested position.
"""


import argparse
import csv
import re
import textwrap
from pathlib import Path
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import Patch
from matplotlib.ticker import FuncFormatter, MaxNLocator


# --------------------------------------------------------------------------
# Configuration
# --------------------------------------------------------------------------


# File names and paths
RESULTS_BASE_DIR = Path("./results")
ANALYSIS_DIR = "analysis"
OUTPUT_BASE_DIR = RESULTS_BASE_DIR / "analysis-plots"
INTRO_FILE = "intro.pdf"
TIMELINE_FILE = "intro-timeline.pdf"
VANILLA_VANILLA_DIR = "vanilla-vanilla"
PATCH_VANILLA_DIR = "patch-vanilla"
EVENTS_FILE = "events.csv"

# Services metadata: <base>-<level>-<num>
SERVICE_NAME = re.compile(r'^.+-(\d+)-(\d+)$')

# Critical services levels range (high band)
CRITICAL_LEVEL_FROM = 1
CRITICAL_LEVEL_TO = 10

# Intervals and boxplot configuration
INTERVAL_NAMES = ["scale_up_to_pod_created_ms", "pod_created_to_container_started_ms", "scale_up_to_container_started_ms"]
INTERVAL_EVENTS = [("scale_up", "pod_created"), ("pod_created", "container_started"), ("scale_up", "container_started")]
Y_LABEL = "Time (s)"
LEGEND = ["Control Plane\nContribution", "Kubelet\nContribution", "Container\nFull Creation"]
X_INTRO_LABELS = ["Vanilla K8s", "Preempt-FaaS + Vanilla Kubelet"]
SCENARIOS = [VANILLA_VANILLA_DIR, PATCH_VANILLA_DIR]

# Timeline configuration: control plane and kubelet contributions of a single iteration
TIMELINE_ITERATION = 1
TIMELINE_INTERVALS = [0, 1]
TIMELINE_X_LABEL = "Time since scale-up (s)"
TIMELINE_Y_LABEL = "Service"
TIMELINE_LEGEND = ["Control Plane\nContribution", "Kubelet\nContribution"]
TIMELINE_BAR_HEIGHT = 0.6
TIMELINE_END_MARKER_SIZE = 9
TIMELINE_TICK_FONT_SIZE = 8
TIMELINE_TITLE_FONT_SIZE = 10

# Style
BOX_COLORS = ["#8DB6D9", "#F2B880", "#9FD39A"]
BOX_HATCHES = ["///", "...", "\\\\\\"]
BOX_WIDTH = 0.18
BOX_OFFSETS = [-0.25, 0.0, 0.25]
BOX_EDGE_WIDTH = 0.7
MEDIAN_WIDTH = 2.0
GRID_COLOR = "gray"
GRID_ALPHA = 0.35
GRID_WIDTH = 0.6
LABEL_WRAP = 22
FIG_HEIGHT = 4.5
FIG_WIDTH_PER_SCENARIO = 1.9
FIG_WIDTH_EXTRA = 1.2


# --------------------------------------------------------------------------
# Utility Functions
# --------------------------------------------------------------------------


def parse_args():
    """
    Retrieves the input arguments of the script
    """
    parser = argparse.ArgumentParser(description="Plots the introduction figures of an orchestration experimental campaign.")
    parser.add_argument("-e", dest="run", type=int, required=True, help="experiment dir number of each experiment type, from 1 in chronological order")
    return parser.parse_args()


def get_run_dir(scenario, number):
    """
    Run directory at the given position (from 1, chronological order) of a scenario, None if missing
    """
    scenario_dir = RESULTS_BASE_DIR / scenario
    if not scenario_dir.is_dir():
        return None
    runs = sorted(d for d in scenario_dir.iterdir() if d.is_dir())
    if number < 1 or number > len(runs):
        return None
    return runs[number - 1]


def is_critical_service(service):
    """
    Check if a service criticality level falls in the critical range
    """
    m = SERVICE_NAME.match(service)
    if not m:
        return False
    level = int(m.group(1))
    if level < CRITICAL_LEVEL_FROM or level > CRITICAL_LEVEL_TO:
        return False
    return True


def load_intervals(events_path):
    """
    Compute the three intervals in seconds for each iteration and critical service of an events.csv file.
    Returns one list of values per interval, in the INTERVAL_NAMES order, and a dict
    criticality level -> one value per interval for the timeline iteration only.
    """
    events = {}
    with open(events_path, newline="") as f:
        for row in csv.DictReader(f):
            if not is_critical_service(row["service"]):
                continue
            key = (row["iteration"], row["service"])
            events.setdefault(key, {})[row["event"]] = int(row["timestamp_ns"])

    intervals = [[] for _ in INTERVAL_NAMES]
    levels = {}
    for key, timestamps in events.items():
        values = []
        for start, end in INTERVAL_EVENTS:
            if start not in timestamps or end not in timestamps:
                raise SystemExit(f"Error: missing event {start} or {end} for {key} in {events_path}")
            values.append((timestamps[end] - timestamps[start]) / 1e9)
        for k, value in enumerate(values):
            intervals[k].append(value)

        if int(key[0]) != TIMELINE_ITERATION:
            continue
        level = int(SERVICE_NAME.match(key[1]).group(1))
        if level in levels:
            raise SystemExit(f"Error: more than one service with level {level} in iteration {TIMELINE_ITERATION} of {events_path}")
        levels[level] = values

    if not levels:
        raise SystemExit(f"Error: no services found in iteration {TIMELINE_ITERATION} of {events_path}")
    return intervals, levels


def format_seconds(value, _):
    """
    Y axis tick label: 0 without decimals, tenths otherwise
    """
    if value == 0:
        return "0"
    return f"{value:.1f}"


# --------------------------------------------------------------------------
# Plot Drawing Function
# --------------------------------------------------------------------------


def write_plot(path, data, labels):
    """
    Write a box plot with one group of three boxes (one per interval) for each scenario
    """
    n = len(data)
    fig, ax = plt.subplots(figsize=(FIG_WIDTH_PER_SCENARIO * n + FIG_WIDTH_EXTRA, FIG_HEIGHT), layout="constrained")

    for k in range(len(INTERVAL_NAMES)):
        positions = [i + 1 + BOX_OFFSETS[k] for i in range(n)]
        values = [scenario[k] for scenario in data]
        ax.boxplot(
            values,
            positions=positions,
            widths=BOX_WIDTH,
            patch_artist=True,
            boxprops={"facecolor": BOX_COLORS[k], "edgecolor": "black", "linewidth": BOX_EDGE_WIDTH, "hatch": BOX_HATCHES[k]},
            medianprops={"color": "black", "linewidth": MEDIAN_WIDTH},
            whiskerprops={"color": "black", "linewidth": BOX_EDGE_WIDTH},
            capprops={"color": "black", "linewidth": BOX_EDGE_WIDTH},
            flierprops={"marker": "o", "markersize": 2.5, "markerfacecolor": "none", "markeredgecolor": "black", "markeredgewidth": 0.5},
        )

    # Scenarios on the x axis, separated by thin vertical lines
    ax.set_xticks(range(1, n + 1), [textwrap.fill(label, LABEL_WRAP) for label in labels])
    ax.tick_params(axis="x", length=0)
    ax.set_xlim(0.5, n + 0.5)
    for i in range(1, n):
        ax.axvline(i + 0.5, color=GRID_COLOR, alpha=GRID_ALPHA, linewidth=GRID_WIDTH, linestyle="-")

    # Linear y axis in seconds, dashed line at each labelled tick
    ax.set_ylabel(Y_LABEL)
    ax.set_ylim(bottom=0)
    ax.yaxis.set_major_locator(MaxNLocator(nbins="auto", steps=[1, 2, 5, 10]))
    ax.yaxis.set_major_formatter(FuncFormatter(format_seconds))
    ax.yaxis.grid(True, color=GRID_COLOR, alpha=GRID_ALPHA, linewidth=GRID_WIDTH, linestyle="--")
    ax.set_axisbelow(True)

    # Legend below the scenario labels
    handles = []
    for k in range(len(INTERVAL_NAMES)):
        handles.append(Patch(facecolor=BOX_COLORS[k], edgecolor="black", linewidth=BOX_EDGE_WIDTH, hatch=BOX_HATCHES[k]))
    fig.legend(handles, LEGEND, loc="outside lower center", ncol=len(LEGEND), frameon=False)

    fig.savefig(path)
    plt.close(fig)


def write_timeline(path, levels_data, labels):
    """
    Write one timeline panel per scenario: one row per criticality level (1 at the bottom), starting from the scale-up,
    with the control plane contribution followed by the kubelet contribution of the timeline iteration
    """
    # Same size as the box plot figure, so that both scale equally when placed side by side
    n = len(levels_data)
    fig, axes = plt.subplots(n, 1, figsize=(FIG_WIDTH_PER_SCENARIO * n + FIG_WIDTH_EXTRA, FIG_HEIGHT), sharex=True, layout="constrained", squeeze=False)

    for ax, levels, label in zip(axes[:, 0], levels_data, labels):
        sorted_levels = sorted(levels)
        for y, level in enumerate(sorted_levels):
            left = 0
            for k in TIMELINE_INTERVALS:
                width = levels[level][k]
                ax.barh(y, width, left=left, height=TIMELINE_BAR_HEIGHT, color=BOX_COLORS[k], hatch=BOX_HATCHES[k],
                        edgecolor="black", linewidth=BOX_EDGE_WIDTH)
                left += width
            ax.plot(left, y, marker="|", color="black", markersize=TIMELINE_END_MARKER_SIZE)
        ax.set_yticks(range(len(sorted_levels)), [str(level) for level in sorted_levels], fontsize=TIMELINE_TICK_FONT_SIZE)
        ax.set_title(label, fontsize=TIMELINE_TITLE_FONT_SIZE, loc="left")
        ax.axvline(0, color="black", linewidth=BOX_EDGE_WIDTH)
        ax.xaxis.grid(True, color=GRID_COLOR, alpha=GRID_ALPHA, linewidth=GRID_WIDTH, linestyle="--")
        ax.set_axisbelow(True)

    axes[-1, 0].set_xlabel(TIMELINE_X_LABEL)
    axes[-1, 0].set_xlim(left=0)
    fig.supylabel(TIMELINE_Y_LABEL, fontsize=plt.rcParams["axes.labelsize"])

    # Legend below the time axis
    handles = []
    for k in TIMELINE_INTERVALS:
        handles.append(Patch(facecolor=BOX_COLORS[k], edgecolor="black", linewidth=BOX_EDGE_WIDTH, hatch=BOX_HATCHES[k]))
    fig.legend(handles, TIMELINE_LEGEND, loc="outside lower center", ncol=len(TIMELINE_LEGEND), frameon=False)

    fig.savefig(path)
    plt.close(fig)


# --------------------------------------------------------------------------
# Main Function
# --------------------------------------------------------------------------


def main():
    args = parse_args()

    plt.rcParams["pdf.fonttype"] = 42
    plt.rcParams["hatch.linewidth"] = 0.5
    output_dir = OUTPUT_BASE_DIR / str(args.run)
    output_dir.mkdir(parents=True, exist_ok=True)

    data = []
    levels_data = []
    missing = []
    for scenario in SCENARIOS:
        run_dir = get_run_dir(scenario, args.run)
        if run_dir is None:
            missing.append(scenario)
            continue
        events_path = run_dir / ANALYSIS_DIR / EVENTS_FILE
        if not events_path.is_file():
            missing.append(scenario)
            continue
        print(f"  {scenario}: {run_dir.name}")
        intervals, levels = load_intervals(events_path)
        data.append(intervals)
        levels_data.append(levels)

    if missing:
        print(f"Skipping the plots: no run {args.run} with {EVENTS_FILE} for {', '.join(missing)}")
        return

    path = output_dir / INTRO_FILE
    write_plot(path, data, X_INTRO_LABELS)
    print(f"Plot written to {path}")

    path = output_dir / TIMELINE_FILE
    write_timeline(path, levels_data, X_INTRO_LABELS)
    print(f"Plot written to {path}")


# --------------------------------------------------------------------------
# Entry Point
# --------------------------------------------------------------------------


if __name__ == "__main__":
    main()
