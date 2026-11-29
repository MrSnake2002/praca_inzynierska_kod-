#!/usr/bin/env python3
# test T4: python3 tools/zasoby.py --czas 600 --okres 5 --plik t4_normalna.csv
# własne grupy: --grupa nazwa=regex
import argparse
import csv
import os
import re
import time

DEFAULT_GROUPS = {
    "iot-edge@file": r"iot_edge\.run file",
    "iot-edge@gpio": r"iot_edge\.run gpio",
    "iot-edge@serial": r"iot_edge\.run serial",
    "iot-edge@mqtt": r"iot_edge\.run mqtt",
    "iot-edge@command": r"iot_edge\.run command",
    "symulator": r"iot_edge\.loadgen",
    "mosquitto": r"(^|/)mosquitto( |$)",
    "zigbee2mqtt": r"zigbee2mqtt",
}
TICKS = os.sysconf("SC_CLK_TCK")
PAGE_MB = os.sysconf("SC_PAGE_SIZE") / 2 ** 20


def processes() -> dict[int, tuple[str, int, float]]:
    # pid -> (cmdline, CPU w taktach, RSS MB)
    out = {}
    for name in os.listdir("/proc"):
        if not name.isdigit() or int(name) == os.getpid():
            continue
        try:
            with open(f"/proc/{name}/cmdline", "rb") as f:
                cmd = f.read().replace(b"\0", b" ").decode(errors="replace").strip()
            with open(f"/proc/{name}/stat") as f:
                fields = f.read().rsplit(")", 1)[1].split()
        except OSError:
            continue
        # po nazwie procesu: stan(0) ... utime(11) stime(12) ... rss(21)
        out[int(name)] = (cmd, int(fields[11]) + int(fields[12]), int(fields[21]) * PAGE_MB)
    return out


def system_cpu() -> tuple[int, int]:
    with open("/proc/stat") as f:
        v = [int(x) for x in f.readline().split()[1:]]
    idle = v[3] + v[4]
    return sum(v) - idle, sum(v)


def memory_used_mb() -> float:
    info = {}
    with open("/proc/meminfo") as f:
        for line in f:
            k, val = line.split(":")
            info[k] = int(val.split()[0])
    return (info["MemTotal"] - info["MemAvailable"]) / 1024


def cpu_temperature() -> float | None:
    try:
        with open("/sys/class/thermal/thermal_zone0/temp") as f:
            return int(f.read()) / 1000
    except OSError:
        return None


def percentile(values: list[float], q: float) -> float:
    s = sorted(values)
    return s[min(len(s) - 1, int(round(q * (len(s) - 1))))]


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--czas", type=float, default=600, help="czas pomiaru [s]")
    ap.add_argument("--okres", type=float, default=5, help="odstęp próbek [s]")
    ap.add_argument("--plik", default="t4_zasoby.csv", help="plik CSV z próbkami")
    ap.add_argument("--grupa", action="append", default=[], help="dodatkowa grupa: nazwa=regex")
    a = ap.parse_args()
    groups = dict(DEFAULT_GROUPS)
    for g in a.grupa:
        name, _, rx = g.partition("=")
        groups[name] = rx
    patterns = {k: re.compile(v) for k, v in groups.items()}

    def by_group(procs):
        res = {}
        for pid, (cmd, ticks, rss) in procs.items():
            for name, rx in patterns.items():
                if rx.search(cmd):
                    res.setdefault(name, {})[pid] = (ticks, rss)
                    break
        return res

    prev, prev_sys, prev_t = by_group(processes()), system_cpu(), time.monotonic()
    samples: dict[str, list[tuple[float, float]]] = {}
    sys_samples: list[tuple[float, float, float]] = []
    ncpu = os.cpu_count() or 1
    end = prev_t + a.czas
    with open(a.plik, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["czas", "grupa", "procesy", "cpu_proc", "rss_mb"])
        while time.monotonic() < end:
            time.sleep(a.okres)
            now, cur, cur_sys = time.monotonic(), by_group(processes()), system_cpu()
            dt = now - prev_t
            stamp = time.strftime("%Y-%m-%dT%H:%M:%S")
            for name in groups:
                pids = cur.get(name, {})
                if not pids:
                    continue
                old = prev.get(name, {})
                dticks = sum(t - old[p][0] for p, (t, _) in pids.items() if p in old)
                cpu = 100 * dticks / TICKS / dt
                rss = sum(r for _, r in pids.values())
                samples.setdefault(name, []).append((cpu, rss))
                w.writerow([stamp, name, len(pids), f"{cpu:.2f}", f"{rss:.1f}"])
            busy, total = cur_sys[0] - prev_sys[0], cur_sys[1] - prev_sys[1]
            sys_cpu = 100 * busy / total if total else 0.0
            mem = memory_used_mb()
            load = os.getloadavg()[0]
            temp = cpu_temperature()
            sys_samples.append((sys_cpu, mem, load))
            w.writerow([stamp, "system", ncpu, f"{sys_cpu:.2f}", f"{mem:.1f}"])
            w.writerow([stamp, "system_loadavg1", "", f"{load:.2f}", ""])
            if temp is not None:
                w.writerow([stamp, "system_temp_cpu", "", f"{temp:.1f}", ""])
            f.flush()
            prev, prev_sys, prev_t = cur, cur_sys, now

    print(f"\nPróbek: {len(sys_samples)}, plik: {a.plik}\n")
    print("| grupa | CPU śr. [%] | CPU p95 [%] | CPU maks. [%] | RSS śr. [MB] | RSS maks. [MB] |")
    print("|---|---|---|---|---|---|")
    for name, s in samples.items():
        cpu, rss = [x[0] for x in s], [x[1] for x in s]
        print(f"| {name} | {sum(cpu) / len(cpu):.2f} | {percentile(cpu, 0.95):.2f} | {max(cpu):.2f} | "
              f"{sum(rss) / len(rss):.1f} | {max(rss):.1f} |")
    if sys_samples:
        cpu, mem, load = zip(*sys_samples)
        print(f"| system ({ncpu} rdzenie, % wszystkich) | {sum(cpu) / len(cpu):.2f} | {percentile(cpu, 0.95):.2f} | "
              f"{max(cpu):.2f} | {sum(mem) / len(mem):.1f} | {max(mem):.1f} |")
        print(f"\nloadavg (1 min): średnio {sum(load) / len(load):.2f}, maks. {max(load):.2f}")


if __name__ == "__main__":
    main()
