#!/usr/bin/env bash
set -euo pipefail

# Campanhas solicitadas pelo orientador:
# 1) equivalencia CUBIC x CUBIC-RTT (alpha=gamma=0), gargalo 10 ms;
# 2) justica com oito fluxos homogeneos (todos CUBIC / todos CUBIC-RTT);
# 3) robustez sem BBR, preservando a matriz legada.
#
# Este script usa somente argumentos declarados em cubic-experiment.cc.
# Nao altera o submodule ns3.

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
NS3_DIR="$ROOT/ns3/ns-3-dev-git"
OUT="$ROOT/results/orientador"
REPS="${REPETITIONS:-5}"

if [[ ! -x "$NS3_DIR/ns3" ]]; then
    echo "ERRO: launcher ns-3 nao encontrado em $NS3_DIR/ns3" >&2
    exit 1
fi
if ! [[ "$REPS" =~ ^[1-9][0-9]*$ ]]; then
    echo "REPETITIONS deve ser inteiro positivo." >&2
    exit 1
fi

run_one() {
    local label="$1"; shift
    local run_dir="$OUT/$label"
    local xml="$run_dir/CubicExperiment.flowmonitor"
    mkdir -p "$run_dir"

    if [[ -s "$xml" ]]; then
        echo "[PULANDO] $label (FlowMonitor ja existe)"
        return 0
    fi

    local -a args=(cubic-experiment "$@" "--tracing=true" "--flow_monitor=true"
                   "--results_dir=$run_dir" "--run=$RUN_ID")
    echo "[EXECUTANDO] $label"
    if (cd "$NS3_DIR" && ./ns3 run "${args[*]}") >"$run_dir/execution.log" 2>&1 && [[ -s "$xml" ]]; then
        echo "[OK] $label"
    else
        echo "[FALHA] $label; consulte $run_dir/execution.log" >&2
        return 1
    fi
}

echo "=== 1. Equivalencia em 10 ms ==="
for algorithm in Cubic CubicRtt_A0_G0; do
    for run in $(seq 1 "$REPS"); do
        RUN_ID="$run"
        if [[ "$algorithm" == "Cubic" ]]; then
            run_one "equivalencia/$algorithm/10ms/run_$run" \
                "--transport_prot=TcpCubic" --num_flows=4 --bandwidth=2Mbps \
                --delay=10ms --access_bandwidth=10Mbps --access_delay=45ms --duration=100
        else
            run_one "equivalencia/$algorithm/10ms/run_$run" \
                "--transport_prot=TcpCubicRtt" --num_flows=4 --bandwidth=2Mbps \
                --delay=10ms --access_bandwidth=10Mbps --access_delay=45ms --duration=100 \
                --ns3::TcpCubicRtt::Alpha=0 --ns3::TcpCubicRtt::Gamma=0
        fi
    done
done

echo "=== 2. Justiça: oito fluxos homogeneos ==="
ACCESS_DELAYS="10ms,10ms,30ms,30ms,60ms,60ms,90ms,90ms"
for algorithm in Cubic TcpCubicRtt; do
    for delay in 10 50 100; do
        for run in $(seq 1 "$REPS"); do
            RUN_ID="$run"
            if [[ "$algorithm" == "Cubic" ]]; then
                run_one "homogeneos/Cubic/${delay}ms/run_$run" \
                    --transport_prot=TcpCubic --num_flows=8 --bandwidth=10Mbps \
                    "--delay=${delay}ms" --access_bandwidth=1Gbps "--access_delays=$ACCESS_DELAYS" --duration=300
            else
                run_one "homogeneos/CubicRtt/${delay}ms/run_$run" \
                    --transport_prot=TcpCubicRtt --num_flows=8 --bandwidth=10Mbps \
                    "--delay=${delay}ms" --access_bandwidth=1Gbps "--access_delays=$ACCESS_DELAYS" --duration=300 \
                    --ns3::TcpCubicRtt::Alpha=0.25 --ns3::TcpCubicRtt::Gamma=0.05
            fi
        done
    done
done

echo "=== 3. Robustez sem BBR ==="
SCENARIOS=(
    "bw1_f4 1Mbps 4 45ms"
    "bw2_f8 2Mbps 8 45ms"
    "access100 2Mbps 4 100ms"
)
# Mesmas configuracoes CUBIC/CUBIC-RTT do script legado, removendo apenas BBR.
CONFIGS=(
    "Cubic TcpCubic - -"
    "CubicRtt_A0.25_G0.05 TcpCubicRtt 0.25 0.05"
    "CubicRtt_A0.10_G0.00 TcpCubicRtt 0.10 0.00"
    "CubicRtt_A0.10_G0.025 TcpCubicRtt 0.10 0.025"
    "CubicRtt_A0.10_G0.05 TcpCubicRtt 0.10 0.05"
    "CubicRtt_A0.10_G0.10 TcpCubicRtt 0.10 0.10"
    "CubicRtt_A0.25_G0.00 TcpCubicRtt 0.25 0.00"
    "CubicRtt_A0.25_G0.025 TcpCubicRtt 0.25 0.025"
    "CubicRtt_A0.50_G0.00 TcpCubicRtt 0.50 0.00"
    "CubicRtt_A0.50_G0.025 TcpCubicRtt 0.50 0.025"
    "CubicRtt_A0.75_G0.00 TcpCubicRtt 0.75 0.00"
    "CubicRtt_A0.75_G0.025 TcpCubicRtt 0.75 0.025"
    "CubicRtt_A0.75_G0.05 TcpCubicRtt 0.75 0.05"
    "CubicRtt_A0.75_G0.10 TcpCubicRtt 0.75 0.10"
)
for scenario_cfg in "${SCENARIOS[@]}"; do
    read -r scenario bandwidth flows access_delay <<< "$scenario_cfg"
    for config in "${CONFIGS[@]}"; do
        read -r label protocol alpha gamma <<< "$config"
        for delay in 10 50 100; do
            for run in $(seq 1 "$REPS"); do
                RUN_ID="$run"
                common=( "--transport_prot=$protocol" "--num_flows=$flows"
                         "--bandwidth=$bandwidth" "--delay=${delay}ms"
                         --access_bandwidth=10Mbps "--access_delay=$access_delay" --duration=100 )
                if [[ "$protocol" == "TcpCubicRtt" ]]; then
                    run_one "robustez_sem_bbr/$scenario/$label/${delay}ms/run_$run" \
                        "${common[@]}" "--ns3::TcpCubicRtt::Alpha=$alpha" "--ns3::TcpCubicRtt::Gamma=$gamma"
                else
                    run_one "robustez_sem_bbr/$scenario/$label/${delay}ms/run_$run" "${common[@]}"
                fi
            done
        done
    done
done

echo "Campanhas finalizadas. Saidas em: $OUT"
echo "Matriz de robustez sem BBR: 3 cenarios x 14 configuracoes x 3 atrasos x $REPS repeticoes."
