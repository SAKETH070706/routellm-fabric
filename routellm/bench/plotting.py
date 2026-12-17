"""PNG figure generator for Pareto tau sweep and S1-S8 system comparison."""

from __future__ import annotations

import importlib
import importlib.util
import struct
import zlib
from pathlib import Path

from routellm.bench.stats import FullBenchmarkReport


def _write_minimal_png(
    output_path: Path,
    width: int,
    height: int,
    pixels_rgb: bytearray,
) -> Path:
    """Encode an RGB bytearray into a valid PNG image using only stdlib zlib."""
    raw_rows = bytearray()
    stride = width * 3
    for y in range(height):
        raw_rows.append(0)  # Filter type 0 (None)
        start = y * stride
        raw_rows.extend(pixels_rgb[start : start + stride])

    def _chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack("!I", len(data)) + tag + data + struct.pack("!I", crc)

    ihdr = struct.pack("!IIBBBBB", width, height, 8, 2, 0, 0, 0)
    compressed = zlib.compress(bytes(raw_rows), level=6)
    png_bytes = (
        b"\x89PNG\r\n\x1a\n"
        + _chunk(b"IHDR", ihdr)
        + _chunk(b"IDAT", compressed)
        + _chunk(b"IEND", b"")
    )
    output_path.write_bytes(png_bytes)
    return output_path


def _draw_dot(
    buf: bytearray,
    width: int,
    height: int,
    cx: int,
    cy: int,
    radius: int,
    color: tuple[int, int, int],
) -> None:
    for dy in range(-radius, radius + 1):
        for dx in range(-radius, radius + 1):
            if dx * dx + dy * dy <= radius * radius:
                px = cx + dx
                py = cy + dy
                if 0 <= px < width and 0 <= py < height:
                    idx = (py * width + px) * 3
                    buf[idx : idx + 3] = bytes(color)


def _draw_line(
    buf: bytearray,
    width: int,
    height: int,
    x0: int,
    y0: int,
    x1: int,
    y1: int,
    color: tuple[int, int, int],
) -> None:
    steps = max(abs(x1 - x0), abs(y1 - y0), 1)
    for step in range(steps + 1):
        px = round(x0 + (x1 - x0) * step / steps)
        py = round(y0 + (y1 - y0) * step / steps)
        if 0 <= px < width and 0 <= py < height:
            idx = (py * width + px) * 3
            buf[idx : idx + 3] = bytes(color)


def _render_pareto_fallback(report: FullBenchmarkReport, path: Path) -> Path:
    width, height = 640, 400
    buf = bytearray([255, 255, 255] * (width * height))
    margin = 48
    _draw_line(
        buf, width, height, margin, height - margin, width - margin, height - margin, (60, 60, 60)
    )
    _draw_line(buf, width, height, margin, margin, margin, height - margin, (60, 60, 60))

    costs = [s.total_cost_usd for s in report.systems] + [
        p.total_cost_usd for p in report.tau_sweep
    ]
    max_cost = max(costs) if costs and max(costs) > 0 else 1.0

    def _to_xy(cost: float, quality: float) -> tuple[int, int]:
        x = margin + int((cost / max_cost) * (width - 2 * margin))
        y = (height - margin) - int(max(0.0, min(1.0, quality)) * (height - 2 * margin))
        return x, y

    sweep_pts = [_to_xy(p.total_cost_usd, p.pass_rate) for p in report.tau_sweep]
    for idx in range(len(sweep_pts) - 1):
        _draw_line(buf, width, height, *sweep_pts[idx], *sweep_pts[idx + 1], (37, 99, 235))
    for px, py in sweep_pts:
        _draw_dot(buf, width, height, px, py, 4, (37, 99, 235))

    for sys_summary in report.systems:
        sx, sy = _to_xy(sys_summary.total_cost_usd, sys_summary.pass_rate)
        color = (16, 185, 129) if sys_summary.is_pareto_optimal else (220, 38, 38)
        _draw_dot(buf, width, height, sx, sy, 5, color)

    return _write_minimal_png(path, width, height, buf)


def _render_bars_fallback(report: FullBenchmarkReport, path: Path) -> Path:
    width, height = 640, 400
    buf = bytearray([255, 255, 255] * (width * height))
    margin = 48
    _draw_line(
        buf, width, height, margin, height - margin, width - margin, height - margin, (60, 60, 60)
    )
    _draw_line(buf, width, height, margin, margin, margin, height - margin, (60, 60, 60))

    n = max(1, len(report.systems))
    slot_w = (width - 2 * margin) // n
    bar_w = max(10, slot_w - 14)
    for idx, sys_summary in enumerate(report.systems):
        x0 = margin + idx * slot_w + 7
        bar_h = int(max(0.0, min(1.0, sys_summary.pass_rate)) * (height - 2 * margin))
        y0 = (height - margin) - bar_h
        color = (16, 185, 129) if sys_summary.system_id == "S8" else (59, 130, 246)
        for py in range(y0, height - margin):
            for px in range(x0, min(width - margin, x0 + bar_w)):
                pos = (py * width + px) * 3
                buf[pos : pos + 3] = bytes(color)

    return _write_minimal_png(path, width, height, buf)


def generate_benchmark_figures(
    report: FullBenchmarkReport,
    output_dir: Path,
) -> list[Path]:
    """Generate Pareto tau-sweep and S1-S8 comparison PNG charts into output_dir."""
    output_dir.mkdir(parents=True, exist_ok=True)
    pareto_path = output_dir / "pareto_tau_sweep.png"
    bars_path = output_dir / "systems_comparison.png"

    if importlib.util.find_spec("matplotlib") is None:
        return [
            _render_pareto_fallback(report, pareto_path),
            _render_bars_fallback(report, bars_path),
        ]

    mpl = importlib.import_module("matplotlib")
    mpl.use("Agg")
    plt = importlib.import_module("matplotlib.pyplot")

    # Figure 1: Pareto curve across tau (0.50-0.95) with S1-S8 plotted.
    fig1, ax1 = plt.subplots(figsize=(8.5, 5.2), dpi=150)
    if report.tau_sweep:
        sweep_costs = [p.total_cost_usd for p in report.tau_sweep]
        sweep_qual = [p.pass_rate * 100.0 for p in report.tau_sweep]
        ax1.plot(
            sweep_costs,
            sweep_qual,
            "-o",
            color="#2563eb",
            linewidth=2.0,
            label="S8 tau sweep (0.50-0.95)",
        )
        for pt in report.tau_sweep:
            ax1.annotate(
                f"tau={pt.tau:.2f}",
                (pt.total_cost_usd, pt.pass_rate * 100.0),
                textcoords="offset points",
                xytext=(4, 5),
                fontsize=7,
            )

    for sys_summary in report.systems:
        marker = "*" if sys_summary.system_id in {"S6", "S7", "S8"} else "s"
        size = 130 if sys_summary.system_id == "S8" else 70
        color = "#059669" if sys_summary.is_pareto_optimal else "#dc2626"
        ax1.scatter(
            [sys_summary.total_cost_usd],
            [sys_summary.pass_rate * 100.0],
            marker=marker,
            s=size,
            color=color,
            zorder=5,
        )
        ax1.annotate(
            sys_summary.system_id,
            (sys_summary.total_cost_usd, sys_summary.pass_rate * 100.0),
            textcoords="offset points",
            xytext=(5, -8),
            fontsize=8,
            fontweight="bold",
        )

    ax1.set_title(f"RouteLLM Pareto Cost vs Quality ({report.dataset_size} items)")
    ax1.set_xlabel("Total Cost (USD)")
    ax1.set_ylabel("Pass Rate (%)")
    ax1.grid(True, linestyle="--", alpha=0.4)
    ax1.legend(loc="lower right")
    fig1.tight_layout()
    fig1.savefig(pareto_path)
    plt.close(fig1)

    # Figure 2: S1-S8 pass rates with 95% bootstrap CI error bars.
    fig2, ax2 = plt.subplots(figsize=(9.5, 5.2), dpi=150)
    labels = [s.system_id for s in report.systems]
    means = [s.pass_rate * 100.0 for s in report.systems]
    err_low = [max(0.0, (s.pass_rate - s.pass_rate_ci.lower) * 100.0) for s in report.systems]
    err_high = [max(0.0, (s.pass_rate_ci.upper - s.pass_rate) * 100.0) for s in report.systems]
    colors = [
        "#059669" if s.system_id == "S8" else ("#6b7280" if s.system_id == "S3" else "#3b82f6")
        for s in report.systems
    ]
    ax2.bar(labels, means, yerr=[err_low, err_high], capsize=4, color=colors, alpha=0.9)
    ax2.set_ylim(0, 108)
    ax2.set_title("8-System Pass Rate with 95% Bootstrap CIs (1,000 resamples)")
    ax2.set_ylabel("Pass Rate (%)")
    ax2.grid(True, axis="y", linestyle="--", alpha=0.4)
    fig2.tight_layout()
    fig2.savefig(bars_path)
    plt.close(fig2)

    return [pareto_path, bars_path]
