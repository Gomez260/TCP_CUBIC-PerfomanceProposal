#!/usr/bin/env python3
"""Consolida as campanhas de scripts/run_orientador_campaigns.sh.

Gera CSV por fluxo, resumo por repeticao, tabela RTTmin/x/C/beta e graficos
comparativos da robustez sem BBR. Requer apenas Python 3 e matplotlib.
"""
from __future__ import annotations
import argparse
import csv
import math
import statistics
import xml.etree.ElementTree as ET
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

PORT = "50000"
DELAYS = ("10ms", "50ms", "100ms")
SCENARIOS = ("bw1_f4", "bw2_f8", "access100")


def read_trace_min(path: Path) -> float | None:
    if not path.exists():
        return None
    vals = []
    for line in path.read_text(errors="replace").splitlines():
        parts = line.split()
        if len(parts) >= 2:
            try:
                v = float(parts[1])
                if v > 0 and math.isfinite(v):
                    vals.append(v)
            except ValueError:
                pass
    return min(vals) * 1000 if vals else None  # trace RTT em segundos -> ms


def parse_flowmonitor(path: Path, duration: float):
    root = ET.parse(path).getroot()
    classifier = root.find(".//Ipv4FlowClassifier")
    stats = root.find(".//FlowStats")
    if classifier is None or stats is None:
        raise ValueError(f"FlowMonitor sem FlowStats/classifier: {path}")
    info = {}
    for f in classifier.findall("Flow"):
        if f.get("destinationPort") == PORT:
            info[f.get("flowId")] = f.get("sourceAddress", "")
    rows = []
    for f in stats.findall("Flow"):
        fid = f.get("flowId")
        if fid not in info:
            continue
        tx = int(f.get("txBytes", 0))
        rx = int(f.get("rxBytes", 0))
        txp = int(f.get("txPackets", 0))
        lost = int(f.get("lostPackets", 0))
        delay_sum = float(f.get("delaySum", "0").replace("ns", "")) / 1e9
        jitter_sum = float(f.get("jitterSum", "0").replace("ns", "")) / 1e9
        rxp = int(f.get("rxPackets", 0))
        first_rx = float(f.get("timeFirstRxPacket", "0").replace("ns", "")) / 1e9
        last_rx = float(f.get("timeLastRxPacket", "0").replace("ns", "")) / 1e9
        active_window = last_rx - first_rx
        throughput = rx * 8 / 1e6 / active_window if active_window > 0 else 0.0
        rows.append({
            "flow_id": int(fid), "source": info[fid], "tx_bytes": tx, "rx_bytes": rx,
            "tx_packets": txp, "rx_packets": rxp, "lost_packets": lost,
            "throughput_mbps": throughput,
            "mean_delay_ms": delay_sum / rxp * 1000 if rxp else 0.0,
            "mean_jitter_ms": jitter_sum / (rxp - 1) * 1000 if rxp > 1 else 0.0,
            "loss_percent": lost / txp * 100 if txp else 0.0,
        })
    return rows


def jain(values):
    s = sum(values)
    ss = sum(x*x for x in values)
    return (s*s / (len(values)*ss)) if values and ss else 0.0


def load_campaign(root: Path, duration: float, reference_ms: float, alpha: float, gamma: float):
    flows, runs, params = [], [], []
    for xml in sorted(root.rglob("CubicExperiment.flowmonitor")):
        rel = xml.relative_to(root)
        parts = rel.parts
        # Layout: equivalencia|homogeneos|robustez_sem_bbr / ...
        try:
            campaign = parts[0]
            if campaign == "robustez_sem_bbr":
                scenario, algorithm, delay, run_name = parts[1:5]
            elif campaign == "homogeneos":
                scenario, algorithm, delay, run_name = "homogeneos", parts[1], parts[2], parts[3]
            elif campaign == "equivalencia":
                scenario, algorithm, delay, run_name = "equivalencia", parts[1], parts[2], parts[3]
            else:
                continue
            run = int(run_name.replace("run_", ""))
            delay = delay
        except (ValueError, IndexError):
            continue

        rows = parse_flowmonitor(xml, duration if campaign != "equivalencia" else 100.0)
        if not rows:
            print(f"[AVISO] nenhum fluxo TCP porta {PORT}: {xml}")
            continue

        flow_values = []
        for row in rows:
            # Cada enlace de origem recebe uma sub-rede /24 em ordem; o IP
            # da origem é 10.0.<indice>.1. FlowId não identifica o trace.
            octets = row["source"].split(".")
            flow_index = int(octets[2]) - 1 if len(octets) == 4 else -1
            trace = xml.parent / f"CubicExperiment-flow{flow_index}-rtt.data"
            rttmin = read_trace_min(trace)
            x = max(-1.0, min(1.0, rttmin / 1000.0 / (reference_ms / 1000.0) - 1.0)) if rttmin is not None else None
            c_adapt = 0.4 * (1.0 + alpha * x) if x is not None else None
            beta = max(0.65, min(0.85, 0.7 + gamma * x)) if x is not None else None
            row.update({"campaign": campaign, "scenario": scenario, "algorithm": algorithm,
                        "delay": delay, "run": run, "rtt_min_ms": rttmin, "x": x,
                        "c_adapted": c_adapt, "beta_adapted": beta})
            flows.append(row)
            flow_values.append(row["throughput_mbps"])
            if "CubicRtt" in algorithm and rttmin is not None:
                params.append({k: row[k] for k in ("scenario","algorithm","delay","run","flow_id",
                              "rtt_min_ms","x","c_adapted","beta_adapted")})

        runs.append({
            "campaign": campaign, "scenario": scenario, "algorithm": algorithm,
            "delay": delay, "run": run, "flows": len(rows),
            "throughput_aggregate_mbps": sum(flow_values),
            "throughput_mean_flow_mbps": statistics.mean(flow_values),
            "jain_fairness": jain(flow_values),
            "mean_delay_ms": statistics.mean(r["mean_delay_ms"] for r in rows),
            "mean_jitter_ms": statistics.mean(r["mean_jitter_ms"] for r in rows),
            "loss_percent": sum(r["lost_packets"] for r in rows) /
                            max(1, sum(r["tx_packets"] for r in rows)) * 100,
        })
    return flows, runs, params


def write_csv(path, rows):
    if not rows:
        print(f"[AVISO] sem registros para {path}")
        return
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)


def plot_robustness(runs, out):
    selected = [r for r in runs if r["campaign"] == "robustez_sem_bbr"
                and r["algorithm"] in ("Cubic", "CubicRtt_A0.25_G0.05")]
    for scenario in SCENARIOS:
        for metric, ylabel, filename in (
            ("throughput_mean_flow_mbps", "Vazão média por fluxo (Mbps)", "throughput"),
            ("jain_fairness", "Índice de justiça de Jain", "jain"),
        ):
            plt.figure(figsize=(8.5, 5))
            for alg in ("Cubic", "CubicRtt_A0.25_G0.05"):
                means, stds = [], []
                for delay in DELAYS:
                    vals = [r[metric] for r in selected if r["scenario"] == scenario
                            and r["algorithm"] == alg and r["delay"] == delay]
                    means.append(statistics.mean(vals) if vals else float("nan"))
                    stds.append(statistics.stdev(vals) if len(vals) > 1 else 0.0)
                plt.errorbar(DELAYS, means, yerr=stds, marker="o", capsize=4, label=alg)
            plt.title(f"Robustez sem BBR — {scenario}")
            plt.xlabel("Atraso do gargalo")
            plt.ylabel(ylabel)
            plt.grid(True, linestyle="--", alpha=0.4)
            plt.legend()
            plt.tight_layout()
            dest = out / f"robustez_{scenario}_{filename}.png"
            plt.savefig(dest, dpi=300)
            plt.close()
            print(f"Gráfico: {dest}")


def read_series(path: Path):
    points = []
    if not path.exists():
        return points
    for line in path.read_text(errors="replace").splitlines():
        parts = line.split()
        if len(parts) >= 2:
            try:
                points.append((float(parts[0]), float(parts[1])))
            except ValueError:
                pass
    return points


def interpolate(series, t):
    if not series or t < series[0][0] or t > series[-1][0]:
        return None
    lo, hi = 0, len(series) - 1
    while lo + 1 < hi:
        mid = (lo + hi) // 2
        if series[mid][0] <= t:
            lo = mid
        else:
            hi = mid
    t0, v0 = series[lo]
    t1, v1 = series[hi]
    if t1 == t0:
        return v1
    return v0 + (v1 - v0) * (t - t0) / (t1 - t0)


def analyze_equivalence(root: Path, out: Path):
    rows = []
    base = root / "equivalencia"
    for run in sorted((base / "Cubic" / "10ms").glob("run_*")):
        run_id = run.name
        variant = base / "CubicRtt_A0_G0" / "10ms" / run_id
        if not variant.exists():
            continue
        for idx in range(4):
            c_file = run / f"CubicExperiment-flow{idx}-cwnd.data"
            r_file = variant / f"CubicExperiment-flow{idx}-cwnd.data"
            cs, rs = read_series(c_file), read_series(r_file)
            if not cs or not rs:
                rows.append({"run": run_id, "flow": idx, "status": "trace ausente"})
                continue
            start = max(cs[0][0], rs[0][0])
            end = min(cs[-1][0], rs[-1][0])
            times = sorted({t for t, _ in cs if start <= t <= end} |
                           {t for t, _ in rs if start <= t <= end})
            diffs = []
            for t in times:
                a, b = interpolate(cs, t), interpolate(rs, t)
                if a is not None and b is not None:
                    diffs.append(abs(a - b))
            if not diffs:
                rows.append({"run": run_id, "flow": idx, "status": "sem intervalo comum"})
                continue
            rmse = math.sqrt(sum(d*d for d in diffs) / len(diffs))
            scale = statistics.mean([v for t, v in cs if start <= t <= end]) if cs else 0
            rows.append({"run": run_id, "flow": idx, "status": "comparado",
                         "cwnd_rmse_bytes": rmse, "cwnd_max_abs_diff_bytes": max(diffs),
                         "cwnd_rmse_percent_of_mean_cubic": rmse / scale * 100 if scale else None,
                         "common_samples": len(diffs)})
    write_csv(out / "equivalencia_cwnd.csv", rows)
    compared = [r for r in rows if r.get("status") == "comparado"]
    if compared:
        print("Equivalência: RMSE CWND médio = "
              f"{statistics.mean(r['cwnd_rmse_bytes'] for r in compared):.3f} bytes; "
              "diferença máxima observada = "
              f"{max(r['cwnd_max_abs_diff_bytes'] for r in compared):.3f} bytes.")
    else:
        print("[AVISO] Não foi possível comparar os traces CWND de equivalência.")


def plot_homogeneous(flows, runs, out):
    # Cada ponto representa um fluxo individual: vazão em função do RTT mínimo.
    for algorithm in ("Cubic", "TcpCubicRtt"):
        selected = [r for r in flows if r["campaign"] == "homogeneos"
                    and r["algorithm"] == algorithm and r["rtt_min_ms"] is not None]
        if selected:
            plt.figure(figsize=(8.5, 5))
            for delay in DELAYS:
                pts = [r for r in selected if r["delay"] == delay]
                plt.scatter([r["rtt_min_ms"] for r in pts],
                            [r["throughput_mbps"] for r in pts], label=delay, alpha=0.75)
            plt.title(f"Vazão individual em função do RTT mínimo — {algorithm}")
            plt.xlabel("RTT mínimo medido (ms)")
            plt.ylabel("Vazão individual (Mbps)")
            plt.grid(True, linestyle="--", alpha=0.4)
            plt.legend(title="Atraso do gargalo")
            plt.tight_layout()
            dest = out / f"homogeneos_vazao_por_rtt_{algorithm}.png"
            plt.savefig(dest, dpi=300)
            plt.close()
            print(f"Gráfico: {dest}")

    selected_runs = [r for r in runs if r["campaign"] == "homogeneos"]
    if selected_runs:
        plt.figure(figsize=(8.5, 5))
        for alg in ("Cubic", "TcpCubicRtt"):
            means, stds = [], []
            for delay in DELAYS:
                vals = [r["jain_fairness"] for r in selected_runs
                        if r["algorithm"] == alg and r["delay"] == delay]
                means.append(statistics.mean(vals) if vals else float("nan"))
                stds.append(statistics.stdev(vals) if len(vals) > 1 else 0.0)
            plt.errorbar(DELAYS, means, yerr=stds, marker="o", capsize=4, label=alg)
        plt.title("Justiça de Jain — oito fluxos homogêneos")
        plt.xlabel("Atraso do gargalo")
        plt.ylabel("Índice de Jain")
        plt.ylim(0, 1.05)
        plt.grid(True, linestyle="--", alpha=0.4)
        plt.legend()
        plt.tight_layout()
        dest = out / "homogeneos_indice_jain.png"
        plt.savefig(dest, dpi=300)
        plt.close()
        print(f"Gráfico: {dest}")


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--root", default="results/orientador", help="Raiz da campanha")
    p.add_argument("--out", default="results/orientador/consolidated")
    p.add_argument("--duration", type=float, default=300.0,
                   help="Janela em segundos para campanhas de 300 s (homogeneos)")
    p.add_argument("--reference-ms", type=float, default=200.0)
    p.add_argument("--alpha", type=float, default=0.25)
    p.add_argument("--gamma", type=float, default=0.05)
    a = p.parse_args()
    root, out = Path(a.root), Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    flows, runs, params = load_campaign(root, a.duration, a.reference_ms, a.alpha, a.gamma)
    write_csv(out / "metricas_por_fluxo.csv", flows)
    write_csv(out / "resumo_por_repeticao.csv", runs)
    write_csv(out / "tabela_rtt_x_C_beta.csv", params)
    plot_robustness(runs, out)
    plot_homogeneous(flows, runs, out)
    analyze_equivalence(root, out)
    print(f"Fluxos: {len(flows)} | execuções: {len(runs)} | tabela parâmetros: {len(params)}")
    print("Observação: RTT mínimo é extraído dos traces RTT (socket), não estimado pelo atraso configurado.")


if __name__ == "__main__":
    main()
