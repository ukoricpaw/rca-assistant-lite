from __future__ import annotations

import argparse
import csv
import json
import math
import os
import random
import sys
import time
from typing import Dict, List

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from rca_assistant.analyzer import (  # noqa: E402
    _downstream,
    analyze,
    build_call_graph,
    detect_anomalies,
    pearson,
)

SYMPTOM = "frontend"
SERIES_LEN = 60
FAULT_START = 50
INHERIT = 0.8
THRESHOLD = 3.0
NOISE_LEVELS = [0.02, 0.05, 0.10, 0.20]
METHODS = ["threshold", "pearson", "graph_corr"]


# ---------------------------------------------------------------- генератор
def make_graph(rng: random.Random) -> Dict[str, List[str]]:
    """Случайный DAG: остовное дерево от frontend + дополнительные рёбра вниз."""
    n = rng.randint(10, 20)
    nodes = [SYMPTOM] + [f"svc{i:02d}" for i in range(1, n)]
    graph: Dict[str, List[str]] = {s: [] for s in nodes}
    for i in range(1, n):
        parent = nodes[rng.randrange(0, i)]
        graph[parent].append(nodes[i])
    for _ in range(rng.randint(1, n // 3)):
        i, j = sorted(rng.sample(range(1, n), 2))  # i < j: ребро только вниз, циклов нет
        if nodes[j] not in graph[nodes[i]]:
            graph[nodes[i]].append(nodes[j])
    return graph


def make_spans(graph: Dict[str, List[str]]) -> List[dict]:
    """Один спан на каждое ребро вызова; родитель - первый спан вызывающего."""
    spans, first_span, counter = [], {}, 0

    def new_span(service, parent_id):
        nonlocal counter
        counter += 1
        sid = str(counter)
        spans.append({"span_id": sid, "parent_id": parent_id, "service": service})
        first_span.setdefault(service, sid)
        return sid

    new_span(SYMPTOM, None)
    order = topo_order(graph)
    for caller in order:
        for callee in graph[caller]:
            new_span(callee, first_span[caller])
    return spans


def topo_order(graph: Dict[str, List[str]]) -> List[str]:
    """Сервисы сверху вниз (по номеру: рёбра идут только к большему номеру)."""
    return sorted(graph, key=lambda s: -1 if s == SYMPTOM else int(s[3:]))


def make_incident(rng: random.Random, noise: float, with_distractor: bool) -> dict:
    graph = make_graph(rng)
    services = topo_order(graph)
    root = rng.choice(services[1:])
    factor = rng.uniform(2.0, 5.0)
    base = {s: rng.uniform(20.0, 200.0) for s in services}

    own_extra = {s: [0.0] * SERIES_LEN for s in services}
    for t in range(FAULT_START, SERIES_LEN):
        frac = (t - FAULT_START + 1) / (SERIES_LEN - FAULT_START)
        own_extra[root][t] = base[root] * (factor - 1.0) * frac

    distractor = None
    if with_distractor:
        distractor = rng.choice([s for s in services[1:] if s != root])
        spike_len = rng.randint(2, 4)
        amp = base[distractor] * rng.uniform(1.0, 3.0)
        for t in range(SERIES_LEN - spike_len, SERIES_LEN):
            own_extra[distractor][t] += amp

    # распространение вверх: снизу вверх по топологическому порядку
    total_extra = {}
    for s in reversed(services):
        total_extra[s] = [
            own_extra[s][t] + INHERIT * sum(total_extra[c][t] for c in graph[s])
            for t in range(SERIES_LEN)
        ]
    # дистрактор независимый: убираем его вклад у вызывающих
    if distractor is not None:
        only_d = {s: [0.0] * SERIES_LEN for s in services}
        only_d[distractor] = list(own_extra[distractor])
        for s in reversed(services):
            if s == distractor:
                continue
            only_d[s] = [INHERIT * sum(only_d[c][t] for c in graph[s]) for t in range(SERIES_LEN)]
        for s in services:
            if s != distractor:
                total_extra[s] = [a - b for a, b in zip(total_extra[s], only_d[s])]

    metrics = {}
    for s in services:
        clean = [base[s] + total_extra[s][t] for t in range(SERIES_LEN)]
        metrics[s] = [v + rng.gauss(0.0, noise * v) for v in clean]

    return {
        "graph": graph,
        "spans": make_spans(graph),
        "metrics": metrics,
        "root": root,
        "distractor": distractor,
    }


# ---------------------------------------------------------------- методы
def rank_threshold(inc: dict) -> List[str]:
    anomalies = detect_anomalies(inc["metrics"], THRESHOLD)
    return sorted(anomalies, key=lambda s: abs(anomalies[s]), reverse=True)


def rank_pearson(inc: dict) -> List[str]:
    anomalies = detect_anomalies(inc["metrics"], THRESHOLD)
    sym = inc["metrics"][SYMPTOM]
    return sorted(anomalies, key=lambda s: abs(pearson(inc["metrics"][s], sym)), reverse=True)


def rank_graph_corr(inc: dict) -> List[str]:
    return [c["service"] for c in analyze(inc["spans"], inc["metrics"], SYMPTOM, THRESHOLD)]


RANKERS = {"threshold": rank_threshold, "pearson": rank_pearson, "graph_corr": rank_graph_corr}


def classify_miss(inc: dict) -> str:
    """Причина, по которой Graph+Corr не поставил корень на 1-е место."""
    anomalies = detect_anomalies(inc["metrics"], THRESHOLD)
    if inc["root"] not in anomalies:
        return "root_not_detected"
    graph = build_call_graph(inc["spans"])
    if _downstream(graph, inc["root"]) & anomalies.keys():
        return "penalized_by_downstream"
    return "other"


# ---------------------------------------------------------------- статистика
def wilson(k: int, n: int, z: float = 1.96):
    if n == 0:
        return (0.0, 0.0)
    p = k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return (c - h, c + h)


def evaluate(n: int, seed: int) -> dict:
    rng = random.Random(seed)
    summary, errors = [], []
    for noise in NOISE_LEVELS:
        stats = {m: {"h1": 0, "h3": 0, "rank": 0.0, "time": 0.0} for m in METHODS}
        miss = {"root_not_detected": 0, "penalized_by_downstream": 0, "other": 0}
        for i in range(n):
            inc = make_incident(rng, noise, with_distractor=(i % 2 == 0))
            n_services = len(inc["metrics"])
            for m in METHODS:
                t0 = time.perf_counter()
                ranking = RANKERS[m](inc)
                stats[m]["time"] += time.perf_counter() - t0
                rank = ranking.index(inc["root"]) + 1 if inc["root"] in ranking else n_services
                stats[m]["h1"] += rank == 1
                stats[m]["h3"] += rank <= 3
                stats[m]["rank"] += rank
                if m == "graph_corr" and rank != 1:
                    miss[classify_miss(inc)] += 1
        for m in METHODS:
            s = stats[m]
            lo, hi = wilson(s["h1"], n)
            summary.append({
                "noise": noise, "method": m, "n": n,
                "hits1": round(s["h1"] / n, 3),
                "hits1_ci_low": round(lo, 3), "hits1_ci_high": round(hi, 3),
                "hits3": round(s["h3"] / n, 3),
                "mean_rank": round(s["rank"] / n, 2),
                "latency_ms": round(1000 * s["time"] / n, 3),
            })
        errors.append({"noise": noise, **miss, "total_misses": sum(miss.values())})
    return {"seed": seed, "n_per_level": n, "summary": summary, "errors": errors}


def save(res: dict, out: str) -> None:
    os.makedirs(out, exist_ok=True)
    with open(os.path.join(out, "results.json"), "w", encoding="utf-8") as f:
        json.dump(res, f, indent=2, ensure_ascii=False)
    for name, rows in (("summary.csv", res["summary"]), ("errors.csv", res["errors"])):
        with open(os.path.join(out, name), "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=list(rows[0]))
            w.writeheader()
            w.writerows(rows)


def print_report(res: dict) -> None:
    print(f"seed={res['seed']}, инцидентов на уровень шума: {res['n_per_level']}\n")
    print(f"{'noise':>5}  {'method':<10} {'Hits@1':>6} {'95% CI':>15} {'Hits@3':>6} "
          f"{'rank':>5} {'ms':>6}")
    for r in res["summary"]:
        ci = f"[{r['hits1_ci_low']:.3f}, {r['hits1_ci_high']:.3f}]"
        print(f"{r['noise']:>5}  {r['method']:<10} {r['hits1']:>6.3f} {ci:>15} "
              f"{r['hits3']:>6.3f} {r['mean_rank']:>5.2f} {r['latency_ms']:>6.3f}")
    print("\nПромахи graph_corr (не на 1-м месте):")
    for e in res["errors"]:
        print(f"  noise={e['noise']}: корень не обнаружен={e['root_not_detected']}, "
              f"понижен из-за аномалии ниже={e['penalized_by_downstream']}, "
              f"прочее={e['other']}")


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description="Оценка RCA-прототипа на синтетических инцидентах")
    p.add_argument("--n", type=int, default=300, help="инцидентов на уровень шума")
    p.add_argument("--seed", type=int, default=42)
    p.add_argument("--out", default="results", help="папка для результатов")
    args = p.parse_args(argv)
    res = evaluate(args.n, args.seed)
    save(res, args.out)
    print_report(res)
    return 0


if __name__ == "__main__":
    sys.exit(main())
