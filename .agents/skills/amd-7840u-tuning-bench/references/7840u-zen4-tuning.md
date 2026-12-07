# AMD Ryzen 7 7840U (Zen 4) & Radeon 780M (gfx1103) Tuning Reference

## 1. L3 Cache & RandomX Thread Scaling

RandomX allocates a **2 MB scratchpad per thread** inside CPU L3 cache alongside a
shared ~2.08 GB dataset in LPDDR5X-7500 RAM (~2.35 GB total memory footprint).

| Thread Count | Physical Cores / SMT | L3 Cache Demand | Cache Fit on 16 MB L3 | Expected Behavior (25–30 W STAPM) |
| :--- | :--- | :--- | :--- | :--- |
| **8 threads** | 8 cores, 1 thread/core | `8 x 2 MB = 16 MB` | **Exact 1:1 fit** | Peak `H/s/W`, lowest heat, zero SMT L3 eviction |
| **12 threads** | 8 cores + 4 SMT | `12 x 2 MB = 24 MB` | **1.5x oversubscribed** | Slight raw H/s bump at 30 W, lower `H/s/W`, higher `Tctl` |
| **16 threads** | 8 cores + 8 SMT | `16 x 2 MB = 32 MB` | **2.0x oversubscribed** | L3 thrashing, stalled execution units, poor `H/s/W` |

**Default recommendation:** Start at **8 threads** (`cpu` affinity pinned across all 8
physical cores) and compare against `12` threads only if sustained `Tctl/Tdie <= 82 °C`.

## 2. RyzenAdj Commands (Phoenix APU, mW & °C)

Run elevated as Administrator; settings do not persist across sleep or reboot.

```powershell
# Inspect current SMU power & thermal limits
ryzenadj.exe --info

# 25W Quiet / Cool Profile (ideal for 24/7 or warm ambient)
ryzenadj.exe --stapm-limit=25000 --fast-limit=30000 --slow-limit=25000 --tctl-temp=88

# 28W Balanced Profile (recommended 24/7 AC default)
ryzenadj.exe --stapm-limit=28000 --fast-limit=35000 --slow-limit=28000 --tctl-temp=88

# 30W Max Sustained AC Profile (monitor Tctl/Tdie <= 88 C)
ryzenadj.exe --stapm-limit=30000 --fast-limit=38000 --slow-limit=30000 --tctl-temp=88
```

If chassis skin throttling still clamps clocks under sustained load, inspect
`--apu-skin-temp` via `ryzenadj.exe --info` before adjusting.

## 3. LibreHardwareMonitor WMI Queries (`root\LibreHardwareMonitor`)

Prerequisite: LibreHardwareMonitor running as Administrator with **Options -> Enable WMI**.

### PowerShell Inspection
```powershell
Get-CimInstance -Namespace "root\LibreHardwareMonitor" -ClassName "Sensor" |
  Where-Object { $_.SensorType -in @("Temperature", "Power") } |
  Select-Object Name, SensorType, Value, Identifier
```

### WQL Queries (Watchdog / Telemetry Poller)
```sql
-- CPU Tctl/Tdie temperature (C)
SELECT Name, Value FROM Sensor
WHERE SensorType = 'Temperature' AND (Name LIKE '%Tctl%' OR Name LIKE '%CPU Package%')

-- APU / CPU Package Power (W)
SELECT Name, Value FROM Sensor
WHERE SensorType = 'Power' AND (Name LIKE '%Package%' OR Name LIKE '%APU%')

-- Radeon 780M iGPU Core Temperature (C)
SELECT Name, Value FROM Sensor
WHERE SensorType = 'Temperature' AND Name LIKE '%GPU%'
```

## 4. Shared TDP Budget: `cpu` vs `dual` vs `alternating`

On the AOKZOE A1 Pro, the Zen 4 CPU and Radeon 780M (`gfx1103`, 12 CUs) share the
same **25–30 W STAPM power budget**, LPDDR5X-7500 memory controller, and single fan.

| Mode | Workload | Power Split (28 W STAPM) | Thermal Risk | Best Use Case |
| :--- | :--- | :--- | :--- | :--- |
| **`cpu`** | XMRig `rx/0` (8T) only | ~24–28 W CPU | Low–Medium (`~73–81 °C`) | Best long-term `H/s/W` and stability |
| **`dual`** | XMRig (8T) + OpenCL iGPU | ~15 W CPU + ~13 W iGPU | High (`>= 86–91 °C`) | Only if iGPU algo yield beats RandomX slowdown |
| **`alternating`** | Time-sliced CPU <-> iGPU | 28 W dedicated per slot | Low–Medium (`~75–82 °C`) | Captures profitable GPU spikes without dual contention |

### Thermal Hysteresis Guardrails
- **Step-down (`> 88.0 °C`):** Drop TDP (`30W -> 28W -> 25W`) or pause iGPU worker.
- **Restore (`< 75.0 °C`):** Re-enable target profile only after sustained cooling below `75 °C`.
- **Emergency Pause (`>= 93.0 °C` or on battery):** Pause XMRig via local HTTP `/json_rpc`
  and stop OpenCL worker immediately.

## 5. Radeon 780M (`gfx1103`) OpenCL Miner Flags

- **SRBMiner-MULTI (Autolykos2 / KawPow / KarlsenHash):**
  ```cmd
  SRBMiner-MULTI.exe --disable-cpu --algorithm autolykos2 --pool stratum+ssl://autolykos.unmineable.com:443 --wallet COIN:ADDRESS.aokzoe_a1_pro#REF_CODE
  ```
- **lolMiner (Autolykos2 / KarlsenHash):**
  ```cmd
  lolMiner.exe --algo AUTOLYKOS2 --pool autolykos.unmineable.com:443 --tls on --user COIN:ADDRESS.aokzoe_a1_pro#REF_CODE
  ```
