#!/usr/bin/env python3

"""
Plots the summary box plots of an orchestration experimental campaign.

For each scenario the run is selected from ./results/<scenario>/ by its position [-e],
counting from 1 in chronological order (the latest one if the scenario has fewer runs), and its analysis/events.csv is read. Only the critical
Knative services whose criticality level falls in [1, 10] are considered.

For each iteration and service the following intervals are computed from the events timestamps:
  scale_up -> pod_created             - control plane contribution
  pod_created -> container_started    - kubelet contribution
  scale_up -> container_started       - full creation

Output files in ./results/analysis-plots/<index>, where <index> is the run position [-e]:
  comparison.pdf          - vanilla-vanilla, patch-vanilla, patch-patch-bands-fifo
  ablation.pdf            - vanilla-vanilla, patch-vanilla, patch-patch-bands-fifo, patch-patch-fifo, patch-patch-bands
  stress-comparison.pdf   - stress counterpart of comparison.pdf
  stress-ablation.pdf     - stress counterpart of ablation.pdf
  comparison.csv          - box plot statistics of comparison.pdf, one row per scenario and interval (ms)
  stress-comparison.csv   - box plot statistics of stress-comparison.pdf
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
from matplotlib import cbook


# --------------------------------------------------------------------------
# Configuration
# --------------------------------------------------------------------------


# File names and paths
RESULTS_BASE_DIR = Path("./results")
ANALYSIS_DIR = "analysis"
OUTPUT_BASE_DIR = RESULTS_BASE_DIR / "analysis-plots"
COMPARISON_FILE = "comparison.pdf"
ABLATION_FILE = "ablation.pdf"
STRESS_COMPARISON_FILE = "stress-comparison.pdf"
STRESS_ABLATION_FILE = "stress-ablation.pdf"
VANILLA_VANILLA_DIR = "vanilla-vanilla"
PATCH_VANILLA_DIR = "patch-vanilla"
PATCH_PATCH_FIFO_DIR = "patch-patch-fifo"
PATCH_PATCH_BANDS_DIR = "patch-patch-bands"
PATCH_PATCH_STEALING_DIR = "patch-patch-stealing"
PATCH_PATCH_BANDS_FIFO_DIR = "patch-patch-bands-fifo"
# PATCH_PATCH_ALL_DIR = "patch-patch-all"
VANILLA_VANILLA_STRESS_DIR = "vanilla-vanilla-stress"
PATCH_VANILLA_STRESS_DIR = "patch-vanilla-stress"
PATCH_PATCH_FIFO_STRESS_DIR = "patch-patch-fifo-stress"
PATCH_PATCH_BANDS_STRESS_DIR = "patch-patch-bands-stress"
PATCH_PATCH_STEALING_STRESS_DIR = "patch-patch-stealing-stress"
PATCH_PATCH_BANDS_FIFO_STRESS_DIR = "patch-patch-bands-fifo-stress"
# PATCH_PATCH_ALL_STRESS_DIR = "patch-patch-all-stress"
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
LEGEND = ["Control Plane Contribution", "Kubelet Contribution", "Container Full Creation"]
X_COMPARISON_ADDITIONAL_LABELS = ["Vanilla K8s", "Preempt-FaaS + Vanilla Kubelet", "Preempt-FaaS + Buzzlet"]
X_ABLATION_ADDITIONAL_LABELS = ["Vanilla K8s", "Preempt-FaaS + Vanilla Kubelet", "Preempt-FaaS + Buzzlet", "Preempt-FaaS + Buzzlet (FIFO-only)", "Preempt-FaaS + Buzzlet (Bands-only)"]

# Plots: output file, scenarios and their labels
PLOTS = [
    (COMPARISON_FILE,
     [VANILLA_VANILLA_DIR, PATCH_VANILLA_DIR, PATCH_PATCH_BANDS_FIFO_DIR],
     X_COMPARISON_ADDITIONAL_LABELS),
    (ABLATION_FILE,
     [VANILLA_VANILLA_DIR, PATCH_VANILLA_DIR, PATCH_PATCH_BANDS_FIFO_DIR, PATCH_PATCH_FIFO_DIR, PATCH_PATCH_BANDS_DIR],
     X_ABLATION_ADDITIONAL_LABELS),
    (STRESS_COMPARISON_FILE,
     [VANILLA_VANILLA_STRESS_DIR, PATCH_VANILLA_STRESS_DIR, PATCH_PATCH_BANDS_FIFO_STRESS_DIR],
     X_COMPARISON_ADDITIONAL_LABELS),
    (STRESS_ABLATION_FILE,
     [VANILLA_VANILLA_STRESS_DIR, PATCH_VANILLA_STRESS_DIR, PATCH_PATCH_BANDS_FIFO_STRESS_DIR, PATCH_PATCH_FIFO_STRESS_DIR, PATCH_PATCH_BANDS_STRESS_DIR],
     X_ABLATION_ADDITIONAL_LABELS),
]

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

# Box plot statistics file, values in ms
STATS_HEADER = ["scenario", "run", "label", "interval", "count", "median_ms", "q1_ms", "q3_ms", "iqr_ms",
                "whisker_low_ms", "whisker_high_ms", "outliers", "mean_ms", "min_ms", "max_ms"]

# --------------------------------------------------------------------------
# Utility Functions
# --------------------------------------------------------------------------


def parse_args():
    """
    Retrieves the input arguments of the script
    """
    parser = argparse.ArgumentParser(description="Plots the results of an orchestration experimental campaign.")
    parser.add_argument("-e", dest="run", type=int, required=True, help="experiment dir number of each experiment type, from 1 in chronological order")
    return parser.parse_args()


def get_run_dir(scenario, number):
    """
    Run directory at the given position (from 1, chronological order) of a scenario,
    the latest one if the scenario has fewer runs, None if it has no runs
    """
    scenario_dir = RESULTS_BASE_DIR / scenario
    if not scenario_dir.is_dir():
        return None
    runs = sorted(d for d in scenario_dir.iterdir() if d.is_dir())
    if not runs or number < 1:
        return None
    if number > len(runs):
        return runs[-1]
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
    Returns one list of values per interval, in the INTERVAL_NAMES order.
    """
    events = {}
    with open(events_path, newline="") as f:
        for row in csv.DictReader(f):
            if not is_critical_service(row["service"]):
                continue
            key = (row["iteration"], row["service"])
            events.setdefault(key, {})[row["event"]] = int(row["timestamp_ns"])

    intervals = [[] for _ in INTERVAL_NAMES]
    for key, timestamps in events.items():
        for k, (start, end) in enumerate(INTERVAL_EVENTS):
            if start not in timestamps or end not in timestamps:
                raise SystemExit(f"Error: missing event {start} or {end} for {key} in {events_path}")
            intervals[k].append((timestamps[end] - timestamps[start]) / 1e9)
    return intervals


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


# --------------------------------------------------------------------------
# Statistics Writing Function
# --------------------------------------------------------------------------


def write_stats(path, scenarios, runs, labels, data):
    """
    Write the statistics drawn in the box plot, one row per scenario and interval.
    Quartiles and whiskers follow the matplotlib box plot definition (whiskers at 1.5 IQR).
    """
    with open(path, "w", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(STATS_HEADER)
        for scenario, run, label, intervals in zip(scenarios, runs, labels, data):
            for name, values in zip(INTERVAL_NAMES, intervals):
                stats = cbook.boxplot_stats(values)[0]
                writer.writerow([
                    scenario,
                    run,
                    label,
                    name,
                    len(values),
                    round(stats["med"] * 1000, 3),
                    round(stats["q1"] * 1000, 3),
                    round(stats["q3"] * 1000, 3),
                    round(stats["iqr"] * 1000, 3),
                    round(stats["whislo"] * 1000, 3),
                    round(stats["whishi"] * 1000, 3),
                    len(stats["fliers"]),
                    round(stats["mean"] * 1000, 3),
                    round(min(values) * 1000, 3),
                    round(max(values) * 1000, 3),
                ])


# --------------------------------------------------------------------------
# Main Function
# --------------------------------------------------------------------------


def main():
    args = parse_args()
    
    plt.rcParams["pdf.fonttype"] = 42
    plt.rcParams["hatch.linewidth"] = 0.5
    output_dir = OUTPUT_BASE_DIR / str(args.run)
    output_dir.mkdir(parents=True, exist_ok=True)

    for file_name, scenarios, labels in PLOTS:
        data = []
        runs = []
        missing = []
        for scenario in scenarios:
            run_dir = get_run_dir(scenario, args.run)
            if run_dir is None:
                missing.append(scenario)
                continue
            events_path = run_dir / ANALYSIS_DIR / EVENTS_FILE
            if not events_path.is_file():
                missing.append(scenario)
                continue
            print(f"  {scenario}: {run_dir.name}")
            runs.append(run_dir.name)
            data.append(load_intervals(events_path))

        if missing:
            print(f"Skipping {file_name}: no run with {EVENTS_FILE} for {', '.join(missing)}")
            print("")
            continue

        path = output_dir / file_name
        write_plot(path, data, labels)
        print(f"Plot written to {path}")
        print("")
        
        stats_path = output_dir / f"{Path(file_name).stem}.csv"
        write_stats(stats_path, scenarios, runs, labels, data)
        print(f"Statistics written to {stats_path}")
        print("")


# --------------------------------------------------------------------------
# Entry Point
# --------------------------------------------------------------------------


if __name__ == "__main__":
    main()
