# Results and practical recommendations

## What the experiments support

The Issue #10 factorial matrix completed 60 valid loopback runs (five per
scenario/profile). The optimizer selected the lowest observed median P99 for
each profile, but none of the 95% bootstrap intervals for candidate-minus-
baseline P99 lay fully below zero:

| Profile | Lowest observed candidate | Baseline median P99, ms | Candidate median P99, ms | Δ P99, ms (95% bootstrap interval) |
|---|---|---:|---:|---:|
| `moderate` | `xdp-only` | 722.943 | 574.463 | -148.480 ([-634.880, 351.232]) |
| `near_saturation` | `io_uring-only` | 644.607 | 3.735 | -640.872 ([-905.064, 563.712]) |
| `peak_with_noise` | `joint` | 389.375 | 2.395 | -386.980 ([-1417.892, 875.214]) |

The independent Issue #11 holdout used ten baseline and ten candidate runs for
each profile. It also failed to confirm a reduction: all three 95% intervals
included zero. In the 8000 RPS + 5 Mbit/s noise profile, the joint candidate's
median was lower (`3.131 ms` vs `348.718 ms`), but its interval was
`[-1099.048, 7.460] ms`; that point estimate is not evidence of a stable
improvement. See the [Issue #10 report](./issue-10-experiment-results.md) and
[Issue #11 holdout report](./issue-11-holdout-validation.md) for the full data
and constraints.

The later one-replicate veth smoke established the packet path, not a latency
effect. At 2500 RPS with 5 Mbit/s UDP noise, baseline P99 was `3.98 ms` and
native-XDP P99 was `4.11 ms`; the runs had fewer than 100,000 histogram
observations and are excluded from statistical comparisons. XDP dropped all
23,438 noise packets seen as UDP `NoPorts` in the matching baseline, with zero
UDP `NoPorts` in the XDP run. Details are in the
[variability investigation](./issue-11-variability-investigation.md).

An eight-run veth factorial screening series completed with two replicates per
scenario, all meeting the observation, throughput, and intentional-drop checks.
The optimizer's lowest observed median was `xdp-only`: `2.638 ms` vs `6.511 ms`
for baseline, a difference of `-3.873 ms`. Its 95% bootstrap interval was
`[-7.840, 0.094] ms`, so it included zero. A separate, preselected 20-run veth
holdout then compared ten baseline and ten `xdp-only` replicates at 2500 RPS
with 5 Mbit/s UDP noise:

| Candidate | Baseline P99 median (IQR), ms | Candidate P99 median (IQR), ms | Δ P99, ms (95% bootstrap interval) |
|---|---:|---:|---:|
| `xdp-only` | 2.307 (0.337) | 2.409 (2.621) | +0.102 ([-0.247, 3.298]) |

All holdout runs passed the validity checks and had at least 124,565 histogram
observations. Each XDP run dropped exactly 31,250 noise packets with zero XDP
aborts; each corresponding baseline run recorded 31,250 additional UDP
`NoPorts`. This confirms that native XDP filtered the intended traffic, but the
95% interval includes zero and the P99 point estimate is slightly worse with
XDP. The screening improvement did not reproduce, so no latency benefit or
optimizer recommendation is supported for this profile. See the [Issue #11
holdout report](./issue-11-holdout-validation.md) and [variability
investigation](./issue-11-variability-investigation.md).

## Recommendations

1. Do not select `io_uring` or XDP settings from the lowest observed median
   alone. The optimizer correctly returns no confirmed recommendation for the
   loopback factorials and either holdout series.
2. Keep the unmodified configuration as the comparison baseline. Treat the
   tested `io_uring` bundle and XDP modes as candidates, not general-purpose
   defaults, until an independent interval supports an improvement under the
   target CPU and throughput constraints.
3. Evaluate XDP only with an explicitly defined packet path and traffic to
   filter. Loopback `XDP_PASS` did not test a meaningful filtering benefit.
   The veth scenario confirms real `XDP_DROP`, but the independent holdout found
   no P99 improvement at the tested load.
4. Do not add more `io_uring_params.flags` to the current experiment matrix
   until the network path and tail-latency variability are stable. Kernel
   capability fields such as `features` are observations, not setup flags.
5. Scope any future recommendation to the measured kernel, interface, load,
   response size, CPU budget, and WSL2/host configuration. These results do not
   establish behavior on other machines or production network interfaces.

## Reproducing the analysis

Run all cells in [`analysis/latency_analysis.ipynb`](../analysis/latency_analysis.ipynb).
It reads successful runs through their manifests, calculates nearest-rank
P95/P99/P99.9 per run, summarizes independent runs with median and IQR, and
exports vector figures to `results/figures/`:

- `issue-12-quantiles-by-scenario.pdf`
- `issue-12-p99-vs-cpu.pdf`
- `issue-12-holdout-p99-delta.pdf`

The analysis treats a run as the independent unit. The input CSVs expand the
wrk2 percentile histogram and use bucket upper bounds; they are not timestamped
per-request traces. Issue #10 and the original Issue #11 holdout use WSL2
loopback; the additional Issue #11 holdout uses an isolated veth pair with
native XDP and real UDP noise. The notebook keeps the older
`latency_lab bench` TCP RTT plots as a separate closed-loop analysis.

Raw experiment artifacts remain in the ignored `results/` directory and are not
committed. For reproducibility, retain each run's CSV, metadata, raw wrk2 output,
and series manifest together.
