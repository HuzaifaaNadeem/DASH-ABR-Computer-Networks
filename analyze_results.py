#!/usr/bin/env python3
"""Analyze DASH ABR telemetry and produce QoE/benchmark summaries and plots.

Expected experiment matrix:
    3 ABR rules (throughput, bola, dynamic)
    x 3 profiles (A, B, C)
    x 5 runs per condition

Usage:
    python3 analyze_results.py --input logs --output analysis_output

Dependencies:
    pip install pandas numpy matplotlib

QoE model implemented from the project requirement:
    QoE = sum(q(R_t)) - lambda * sum(stall_seconds)
          - mu * sum(abs(q(R_{t+1}) - q(R_t)))

The proposal/formula does not define q(), lambda, or mu. Defaults are therefore explicit
and configurable: q(R)=ln(R/300 kbps), lambda=4.3, mu=1.0.
"""

from __future__ import annotations

import argparse
import math
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

STRATEGIES = ["throughput", "bola", "dynamic"]
PROFILES = ["A", "B", "C"]
BITRATE_LADDER_KBPS = np.array([300.0, 750.0, 1500.0, 2500.0, 4000.0])
NUMERIC_COLUMNS = [
    "client_monotonic_ms",
    "run_number",
    "playback_time_s",
    "buffer_level_s",
    "bitrate_kbps",
    "quality_index",
    "throughput_kbps",
    "stall_duration_s",
    "segment_index",
]


@dataclass(frozen=True)
class QoeConfig:
    lambda_stall: float
    mu_switch: float
    min_bitrate_kbps: float = 300.0

    def quality(self, bitrate_kbps: float) -> float:
        if not np.isfinite(bitrate_kbps) or bitrate_kbps <= 0:
            return 0.0
        return math.log(max(bitrate_kbps, 1.0) / self.min_bitrate_kbps)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Analyze DASH ABR telemetry CSV logs")
    parser.add_argument("--input", default="logs", help="Telemetry CSV file or directory (default: logs)")
    parser.add_argument("--output", default="analysis_output", help="Output directory")
    parser.add_argument("--lambda-stall", type=float, default=4.3, help="QoE stall penalty lambda")
    parser.add_argument("--mu-switch", type=float, default=1.0, help="QoE quality-switch penalty mu")
    parser.add_argument("--segment-duration", type=float, default=2.0, help="Fallback segment duration in seconds")
    parser.add_argument("--packet-metrics", help="CSV of measured TCP payload utilization")
    return parser.parse_args()


def discover_csvs(path: Path) -> list[Path]:
    if path.is_file():
        return [path]
    if not path.exists():
        raise FileNotFoundError(f"Input path does not exist: {path}")
    return sorted(p for p in path.rglob("*.csv") if p.is_file())


def load_telemetry(input_path: Path) -> tuple[pd.DataFrame, pd.DataFrame]:
    telemetry_frames: list[pd.DataFrame] = []
    network_frames: list[pd.DataFrame] = []

    for csv_path in discover_csvs(input_path):
        try:
            frame = pd.read_csv(csv_path)
        except Exception as exc:
            print(f"Warning: skipping unreadable CSV {csv_path}: {exc}", file=sys.stderr)
            continue

        if {"run_id", "event_type", "abr_strategy", "profile"}.issubset(frame.columns):
            frame["source_file"] = str(csv_path)
            telemetry_frames.append(frame)
        elif {"run_id", "profile", "capacity_kbps", "epoch_s"}.issubset(frame.columns):
            frame["source_file"] = str(csv_path)
            network_frames.append(frame)

    if not telemetry_frames:
        raise ValueError("No telemetry CSV containing run_id/event_type/abr_strategy/profile was found.")

    telemetry = pd.concat(telemetry_frames, ignore_index=True)
    network = pd.concat(network_frames, ignore_index=True) if network_frames else pd.DataFrame()

    for col in NUMERIC_COLUMNS:
        if col in telemetry.columns:
            telemetry[col] = pd.to_numeric(telemetry[col], errors="coerce")

    telemetry["server_received_utc"] = pd.to_datetime(
        telemetry.get("server_received_utc"), errors="coerce", utc=True
    )
    telemetry["client_timestamp_utc"] = pd.to_datetime(
        telemetry.get("client_timestamp_utc"), errors="coerce", utc=True
    )

    if not network.empty:
        network["epoch_s"] = pd.to_numeric(network["epoch_s"], errors="coerce")
        network["capacity_kbps"] = pd.to_numeric(network["capacity_kbps"], errors="coerce")
        network["timestamp_utc"] = pd.to_datetime(network.get("timestamp_utc"), errors="coerce", utc=True)

    return telemetry, network


def first_valid(series: pd.Series) -> float | None:
    clean = series.dropna()
    if clean.empty:
        return None
    return float(clean.iloc[0])


def elapsed_seconds(run_df: pd.DataFrame) -> pd.Series:
    mono = pd.to_numeric(run_df.get("client_monotonic_ms"), errors="coerce")
    if mono.notna().any():
        base = mono.dropna().min()
        return (mono - base) / 1000.0

    ts = run_df.get("client_timestamp_utc")
    if ts is not None and ts.notna().any():
        base = ts.dropna().min()
        return (ts - base).dt.total_seconds()

    return pd.Series(np.arange(len(run_df), dtype=float), index=run_df.index)


def profile_capacity_kbps(profile: str, elapsed_s: float) -> float:
    t = max(0.0, float(elapsed_s))
    if profile == "A":
        return 5000.0
    if profile == "B":
        if t < 30.0:
            return 10000.0
        if t < 60.0:
            return 1000.0
        return 6000.0
    if profile == "C":
        return 800.0 if int(t // 10.0) % 2 == 0 else 4000.0
    return np.nan


def measured_capacity_series(run_df: pd.DataFrame, network_df: pd.DataFrame) -> pd.Series | None:
    if network_df.empty:
        return None

    run_id = str(run_df["run_id"].iloc[0])
    transitions = network_df[network_df["run_id"].astype(str) == run_id].copy()
    transitions = transitions.dropna(subset=["epoch_s", "capacity_kbps"]).sort_values("epoch_s")
    if transitions.empty:
        return None

    client_ts = run_df["client_timestamp_utc"]
    if client_ts.isna().all():
        return None

    event_epoch = client_ts.apply(lambda x: x.timestamp() if pd.notna(x) else np.nan).to_numpy(dtype=float)
    transition_epoch = transitions["epoch_s"].to_numpy(dtype=float)
    transition_rate = transitions["capacity_kbps"].to_numpy(dtype=float)

    result = np.full(len(run_df), np.nan, dtype=float)
    for i, epoch in enumerate(event_epoch):
        if not np.isfinite(epoch):
            continue
        pos = np.searchsorted(transition_epoch, epoch, side="right") - 1
        if pos >= 0:
            result[i] = transition_rate[pos]
    return pd.Series(result, index=run_df.index)


def time_weighted_mean(times: np.ndarray, values: np.ndarray) -> float:
    mask = np.isfinite(times) & np.isfinite(values)
    times = times[mask]
    values = values[mask]
    if len(values) == 0:
        return np.nan
    if len(values) == 1:
        return float(values[0])

    order = np.argsort(times)
    times = times[order]
    values = values[order]
    dt = np.diff(times, append=times[-1])
    if not np.any(dt > 0):
        return float(values[-1])
    return float(np.average(values, weights=dt))


def bitrate_samples(run_df: pd.DataFrame) -> pd.DataFrame:
    preferred = run_df[run_df["event_type"].isin(["sample", "buffer_level_updated", "quality_change_rendered", "playback_first_frame", "playback_ended"])].copy()
    preferred = preferred.dropna(subset=["bitrate_kbps"])
    if preferred.empty:
        preferred = run_df.dropna(subset=["bitrate_kbps"]).copy()
    return preferred


def count_quality_switches(run_df: pd.DataFrame) -> int:
    q = run_df[run_df["event_type"] == "quality_change_rendered"].copy()
    if q.empty:
        q = bitrate_samples(run_df)

    q = q.sort_values("client_monotonic_ms", na_position="last")
    keys = []
    for _, row in q.iterrows():
        if pd.notna(row.get("representation_id")) and str(row.get("representation_id")) != "":
            key = f"id:{row.get('representation_id')}"
        elif pd.notna(row.get("quality_index")):
            key = f"q:{int(row['quality_index'])}"
        elif pd.notna(row.get("bitrate_kbps")):
            key = f"b:{int(round(row['bitrate_kbps']))}"
        else:
            continue
        if not keys or keys[-1] != key:
            keys.append(key)
    return max(0, len(keys) - 1)


def segment_bitrates(run_df: pd.DataFrame, segment_duration: float) -> np.ndarray:
    # Rendered representation at media time measures the viewer's quality.
    samples = bitrate_samples(run_df).dropna(subset=["playback_time_s", "bitrate_kbps"]).copy()
    if samples.empty:
        return np.array([], dtype=float)
    end = run_df['playback_time_s'].max()
    samples = samples[samples['playback_time_s'] < end].copy()
    samples["segment_bucket"] = np.floor(samples["playback_time_s"] / segment_duration).astype(int)
    return samples.groupby("segment_bucket")["bitrate_kbps"].median().to_numpy(dtype=float)


def compute_qoe(bitrates: np.ndarray, total_stall_s: float, cfg: QoeConfig) -> float:
    if len(bitrates) == 0:
        return np.nan
    qualities = np.array([cfg.quality(float(b)) for b in bitrates], dtype=float)
    quality_reward = float(np.sum(qualities))
    switch_penalty = float(np.sum(np.abs(np.diff(qualities)))) if len(qualities) > 1 else 0.0
    return quality_reward - cfg.lambda_stall * total_stall_s - cfg.mu_switch * switch_penalty


def startup_delay(run_df: pd.DataFrame) -> float:
    start = run_df[run_df["event_type"] == "experiment_start"]
    first_frame = run_df[run_df["event_type"] == "playback_first_frame"]
    if start.empty or first_frame.empty:
        return np.nan

    start_mono = first_valid(start["client_monotonic_ms"])
    play_mono = first_valid(first_frame["client_monotonic_ms"])
    if start_mono is not None and play_mono is not None:
        return max(0.0, (play_mono - start_mono) / 1000.0)

    start_ts = start["client_timestamp_utc"].dropna()
    play_ts = first_frame["client_timestamp_utc"].dropna()
    if not start_ts.empty and not play_ts.empty:
        return max(0.0, (play_ts.iloc[0] - start_ts.iloc[0]).total_seconds())
    return np.nan


def stall_metrics(run_df: pd.DataFrame) -> tuple[int, float]:
    first_frame = run_df[run_df["event_type"] == "playback_first_frame"]
    threshold = -np.inf
    if not first_frame.empty and first_frame["client_monotonic_ms"].notna().any():
        threshold = float(first_frame["client_monotonic_ms"].dropna().iloc[0])

    empties = run_df[
        (run_df["event_type"] == "buffer_empty") &
        (run_df["client_monotonic_ms"].fillna(np.inf) >= threshold)
    ]
    count = int(len(empties))

    # Prefer explicit stall_end rows, which avoid double-counting BUFFER_LOADED plus PLAYING.
    durations = run_df.loc[run_df["event_type"] == "stall_end", "stall_duration_s"].dropna()
    if durations.empty:
        durations = run_df.loc[run_df["event_type"] == "buffer_loaded", "stall_duration_s"].dropna()
    return int((durations > 0).sum()), float(durations.clip(lower=0).sum())


def run_metrics(run_df: pd.DataFrame, network_df: pd.DataFrame, cfg: QoeConfig, segment_duration: float) -> dict[str, float | str | int]:
    run_df = run_df.copy().sort_values(["client_monotonic_ms", "server_received_utc"], na_position="last")
    run_df["elapsed_s"] = elapsed_seconds(run_df)

    run_id = str(run_df["run_id"].iloc[0])
    strategy = str(run_df["abr_strategy"].iloc[0])
    profile = str(run_df["profile"].iloc[0])
    run_number_series = pd.to_numeric(run_df["run_number"], errors="coerce").dropna()
    run_number = int(run_number_series.iloc[0]) if not run_number_series.empty else -1

    startup = startup_delay(run_df)
    rebuffer_count, total_stall_s = stall_metrics(run_df)
    playback_duration_s = float(run_df["playback_time_s"].max()) if run_df["playback_time_s"].notna().any() else np.nan
    denom = playback_duration_s + total_stall_s if np.isfinite(playback_duration_s) else np.nan
    rebuffer_ratio_pct = (100.0 * total_stall_s / denom) if np.isfinite(denom) and denom > 0 else np.nan

    samples = bitrate_samples(run_df).copy()
    sample_times = samples["elapsed_s"].to_numpy(dtype=float)
    sample_bitrates = samples["bitrate_kbps"].to_numpy(dtype=float)
    avg_bitrate = time_weighted_mean(samples['playback_time_s'].to_numpy(dtype=float), sample_bitrates)
    switches = count_quality_switches(run_df)

    measured_capacity = measured_capacity_series(samples, network_df)
    if measured_capacity is not None and measured_capacity.notna().any():
        capacities = measured_capacity.to_numpy(dtype=float)
    else:
        capacities = np.array([profile_capacity_kbps(profile, t) for t in sample_times], dtype=float)

    valid = np.isfinite(sample_times) & np.isfinite(sample_bitrates) & np.isfinite(capacities) & (capacities > 0)
    if np.any(valid):
        utilization_values = 100.0 * sample_bitrates[valid] / capacities[valid]
        bandwidth_utilization_pct = time_weighted_mean(sample_times[valid], utilization_values)
    else:
        bandwidth_utilization_pct = np.nan

    bitrates_by_segment = segment_bitrates(run_df, segment_duration)
    qoe = compute_qoe(bitrates_by_segment, total_stall_s, cfg)

    avg_throughput = time_weighted_mean(
        samples["elapsed_s"].to_numpy(dtype=float),
        samples["throughput_kbps"].to_numpy(dtype=float),
    ) if "throughput_kbps" in samples.columns else np.nan

    protocol_values = [p for p in run_df.get("http_protocol", pd.Series(dtype=str)).dropna().astype(str).unique() if p]

    return {
        "run_id": run_id,
        "abr_strategy": strategy,
        "profile": profile,
        "run_number": run_number,
        "startup_delay_s": startup,
        "rebuffer_count": rebuffer_count,
        "total_rebuffer_s": total_stall_s,
        "rebuffer_ratio_pct": rebuffer_ratio_pct,
        "average_bitrate_kbps": avg_bitrate,
        "quality_switches": switches,
        "average_throughput_kbps": avg_throughput,
        "bandwidth_utilization_pct": bandwidth_utilization_pct,
        "qoe_score": qoe,
        "playback_duration_s": playback_duration_s,
        "segments_observed": int(len(bitrates_by_segment)),
        "http_protocols": ";".join(protocol_values),
    }


def aggregate_metrics(run_metrics_df: pd.DataFrame) -> pd.DataFrame:
    metric_columns = [
        "startup_delay_s",
        "rebuffer_count",
        "total_rebuffer_s",
        "rebuffer_ratio_pct",
        "average_bitrate_kbps",
        "quality_switches",
        "average_throughput_kbps",
        "bandwidth_utilization_pct",
        "qoe_score",
    ]
    grouped = run_metrics_df.groupby(["profile", "abr_strategy"], dropna=False)[metric_columns]
    mean = grouped.mean().add_suffix("_mean")
    std = grouped.std(ddof=1).add_suffix("_std")
    count = grouped.size().rename("runs")
    return pd.concat([count, mean, std], axis=1).reset_index()


def validate_matrix(run_metrics_df: pd.DataFrame) -> list[str]:
    warnings: list[str] = []
    for profile in PROFILES:
        for strategy in STRATEGIES:
            subset = run_metrics_df[
                (run_metrics_df["profile"] == profile) &
                (run_metrics_df["abr_strategy"] == strategy)
            ]
            runs = sorted(set(int(x) for x in subset["run_number"] if int(x) > 0))
            expected = [1, 2, 3, 4, 5]
            if runs != expected:
                warnings.append(f"{profile}/{strategy}: expected runs {expected}, found {runs}")
    return warnings


def prepare_plot_samples(telemetry: pd.DataFrame, profile: str, value_column: str, bin_seconds: float = 1.0) -> pd.DataFrame:
    rows = []
    for run_id, run_df in telemetry[telemetry["profile"] == profile].groupby("run_id"):
        strategy = str(run_df["abr_strategy"].iloc[0])
        run_df = run_df.copy()
        run_df["elapsed_s"] = elapsed_seconds(run_df)
        sample = run_df[run_df["event_type"].isin(["sample", "buffer_level_updated"])].copy()
        sample = sample.dropna(subset=["elapsed_s", value_column])
        if sample.empty:
            continue
        sample["time_bin"] = (np.floor(sample["elapsed_s"] / bin_seconds) * bin_seconds).astype(float)
        reduced = sample.groupby("time_bin")[value_column].median().reset_index()
        reduced["abr_strategy"] = strategy
        reduced["run_id"] = run_id
        rows.append(reduced)
    return pd.concat(rows, ignore_index=True) if rows else pd.DataFrame()


def plot_quality_degradation(telemetry: pd.DataFrame, output_dir: Path) -> None:
    for profile in PROFILES:
        data = prepare_plot_samples(telemetry, profile, "bitrate_kbps")
        if data.empty:
            continue
        fig, ax = plt.subplots(figsize=(10, 5.5))
        for strategy in STRATEGIES:
            s = data[data["abr_strategy"] == strategy]
            if s.empty:
                continue
            curve = s.groupby("time_bin")["bitrate_kbps"].median()
            ax.plot(curve.index, curve.values, linewidth=2, label=strategy)
        max_t = float(data["time_bin"].max())
        x = np.arange(0.0, max_t + 1.0, 1.0)
        y = np.array([profile_capacity_kbps(profile, t) for t in x])
        ax.step(x, y, where="post", linestyle="--", linewidth=1.5, label="link capacity")
        ax.set_title(f"Quality adaptation - Profile {profile}")
        ax.set_xlabel("Elapsed experiment time (s)")
        ax.set_ylabel("Video bitrate (kbps)")
        ax.grid(alpha=0.25)
        ax.legend()
        fig.tight_layout()
        fig.savefig(output_dir / f"quality_degradation_{profile}.png", dpi=300)
        plt.close(fig)


def plot_buffer_stability(telemetry: pd.DataFrame, output_dir: Path) -> None:
    for profile in PROFILES:
        data = prepare_plot_samples(telemetry, profile, "buffer_level_s")
        if data.empty:
            continue
        fig, ax = plt.subplots(figsize=(10, 5.5))
        for strategy in STRATEGIES:
            s = data[data["abr_strategy"] == strategy]
            if s.empty:
                continue
            curve = s.groupby("time_bin")["buffer_level_s"].median()
            ax.plot(curve.index, curve.values, linewidth=2, label=strategy)
        ax.set_title(f"Buffer stability - Profile {profile}")
        ax.set_xlabel("Elapsed experiment time (s)")
        ax.set_ylabel("Buffer level (s)")
        ax.grid(alpha=0.25)
        ax.legend()
        fig.tight_layout()
        fig.savefig(output_dir / f"buffer_stability_{profile}.png", dpi=300)
        plt.close(fig)


def plot_metric_bars(run_metrics_df: pd.DataFrame, output_dir: Path, metric: str, title: str, ylabel: str, filename: str) -> None:
    means = run_metrics_df.groupby(["profile", "abr_strategy"])[metric].mean().unstack()
    stds = run_metrics_df.groupby(["profile", "abr_strategy"])[metric].std(ddof=1).unstack()
    means = means.reindex(index=PROFILES, columns=STRATEGIES)
    stds = stds.reindex(index=PROFILES, columns=STRATEGIES).fillna(0.0)

    fig, ax = plt.subplots(figsize=(9.5, 5.5))
    x = np.arange(len(PROFILES), dtype=float)
    width = 0.24
    for idx, strategy in enumerate(STRATEGIES):
        offset = (idx - 1) * width
        ax.bar(
            x + offset,
            means[strategy].to_numpy(dtype=float),
            width,
            yerr=stds[strategy].to_numpy(dtype=float),
            capsize=4,
            label=strategy,
        )
    ax.set_xticks(x, [f"Profile {p}" for p in PROFILES])
    ax.set_title(title)
    ax.set_ylabel(ylabel)
    ax.grid(axis="y", alpha=0.25)
    ax.legend()
    fig.tight_layout()
    fig.savefig(output_dir / filename, dpi=300)
    plt.close(fig)


def main() -> int:
    args = parse_args()
    input_path = Path(args.input).expanduser().resolve()
    output_dir = Path(args.output).expanduser().resolve()
    output_dir.mkdir(parents=True, exist_ok=True)

    telemetry, network = load_telemetry(input_path)
    telemetry = telemetry[telemetry["abr_strategy"].isin(STRATEGIES) & telemetry["profile"].isin(PROFILES)].copy()
    if telemetry.empty:
        raise ValueError("Telemetry contains no rows for the expected ABR strategies/profiles.")

    qoe_cfg = QoeConfig(lambda_stall=args.lambda_stall, mu_switch=args.mu_switch)
    rows = [
        run_metrics(group.copy(), network, qoe_cfg, args.segment_duration)
        for _, group in telemetry.groupby("run_id", sort=True)
    ]
    runs = pd.DataFrame(rows).sort_values(["profile", "abr_strategy", "run_number"])
    runs = runs.rename(columns={'bandwidth_utilization_pct': 'selected_bitrate_capacity_ratio_pct'})
    if args.packet_metrics:
        packets = pd.read_csv(args.packet_metrics)
        runs = runs.merge(packets, on='run_id', how='left', validate='one_to_one')
    else:
        runs['bandwidth_utilization_pct'] = np.nan
    aggregate = aggregate_metrics(runs)

    runs.to_csv(output_dir / "run_metrics.csv", index=False)
    aggregate.to_csv(output_dir / "aggregate_metrics.csv", index=False)

    warnings = validate_matrix(runs)
    with (output_dir / "analysis_notes.txt").open("w", encoding="utf-8") as handle:
        handle.write("DASH ABR analysis\n")
        handle.write(f"QoE q(R): ln(R/{qoe_cfg.min_bitrate_kbps:g} kbps)\n")
        handle.write(f"QoE lambda (stall): {qoe_cfg.lambda_stall}\n")
        handle.write(f"QoE mu (switch): {qoe_cfg.mu_switch}\n")
        handle.write("Rebuffer ratio: stall_time / (media_playback_time + stall_time) * 100\n")
        handle.write("Bandwidth utilization: captured server TCP payload bits / integrated configured capacity; excludes flagged retransmissions.\n")
        handle.write("Selected bitrate/capacity ratio is retained separately and may exceed 100% during buffer drain.\n")
        handle.write("When network_profile.csv exists, logged tc transition times are used; otherwise profile schedules are inferred from run start.\n")
        if warnings:
            handle.write("\nExperiment-matrix warnings:\n")
            for warning in warnings:
                handle.write(f"- {warning}\n")
        else:
            handle.write("\nExperiment matrix complete: 5 runs for each profile/ABR condition.\n")

    plot_quality_degradation(telemetry, output_dir)
    plot_buffer_stability(telemetry, output_dir)
    plot_metric_bars(
        runs, output_dir, "average_bitrate_kbps",
        "Average selected video bitrate", "Average bitrate (kbps)", "bitrate_comparison.png"
    )
    plot_metric_bars(
        runs, output_dir, "qoe_score",
        "QoE score comparison", "QoE score", "qoe_comparison.png"
    )
    plot_metric_bars(
        runs, output_dir, "rebuffer_ratio_pct",
        "Rebuffer ratio comparison", "Rebuffer ratio (%)", "rebuffer_ratio_comparison.png"
    )
    plot_metric_bars(
        runs, output_dir, "bandwidth_utilization_pct",
        "Bandwidth utilization comparison", "Bandwidth utilization (%)", "bandwidth_utilization.png"
    )

    print(f"Analyzed {len(runs)} run(s).")
    print(f"Run metrics:       {output_dir / 'run_metrics.csv'}")
    print(f"Aggregate metrics: {output_dir / 'aggregate_metrics.csv'}")
    print(f"Plots/notes:       {output_dir}")
    if warnings:
        print("Experiment matrix is incomplete:")
        for warning in warnings:
            print(f"  - {warning}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
