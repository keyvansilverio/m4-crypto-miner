# Apple Silicon M4 RandomX Tuning Notes

## CPU & Cache Topology (Base M4, 10-Core)

| Cluster | Cores | Shared L2 Cache | RandomX Fit (2 MB/thread) |
| :--- | :--- | :--- | :--- |
| Performance (P-cores) | 4 | 16 MB | Fits 4 threads cleanly (8 MB used, 8 MB headroom) |
| Efficiency (E-cores) | 6 | 4 MB | Max 2 threads before severe L2 cache thrashing |
| Total Unified RAM | — | 16 GB | Shared across CPU, GPU, and macOS |

## RandomX Memory Requirements

- **Dataset (fast mode):** `2080 MB`
- **Scratchpad / Cache:** `256 MB` (+ per-thread scratchpad `2 MB` each)
- **Total footprint:** `~2.35–2.5 GB` free memory required, which fits comfortably
  in 16 GB unified memory as long as heavy GPU/Docker workloads are not competing.

## Why 4 Threads Is the Sweet Spot

1. **Zero E-core thrashing:** Exceeding 4 threads spills RandomX workers onto
   the E-core cluster (4 MB L2 total for 6 cores), raising power draw faster
   than hashrate and degrading `H/s/W`.
2. **Expected M4 baseline (RandomX `rx/0`):**
   - Single P-core: `~400–440 H/s`
   - 4 P-cores: `~1,700–1,800 H/s` per cluster scaling up to `~4,000–4,400 H/s`
     depending on `xmrig` v6.27+ ARM64 JIT prefetch optimizations and thermal
     state, at `~25–30 W` package power (`~140–160 H/s/W`).
3. **macOS platform constraints:**
   - Hardened Runtime restricts executable/writable JIT memory (`MAP_JIT` /
     `pthread_jit_write_protect_np`), making macOS slightly slower per clock
     than bare-metal Linux.
   - macOS does not expose Linux-style `1GB HugePages` or strict user-space
     `sched_setaffinity` pinning to P-cores; keeping `threads: 4` relies on
     Grand Central Dispatch / Mach QoS to favor P-cores.
4. **Shared SoC thermal budget:**
   - Mac Mini M4 shares one cooling assembly across CPU and GPU. Running a
     Metal GPU miner simultaneously with RandomX CPU mining causes rapid
     thermal throttling and hurts total `H/s/W`.
