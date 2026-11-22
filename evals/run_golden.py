"""Corre el golden set contra agent_api (HTTP/SSE) y falla si no se alcanzan los umbrales.

Uso:
  python run_golden.py                       # AGENT_API_URL=http://localhost:8080
  python run_golden.py --judge               # además, juez 'grounded' con claude-sonnet-5-5 (ANTHROPIC_API_KEY)
  python run_golden.py --only G03 G04        # subconjunto
Umbrales: decisiones de política (casos críticos) 100 %; el resto >= 90 %.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import UTC, datetime

from steward_evals import REPORTS_DIR
from steward_evals.client import AgentClient
from steward_evals.golden import load_casos, run_case, summarize


def reglas_texto() -> str:
    try:
        import yaml

        from steward_evals import EVALS_DIR

        p = EVALS_DIR.parent / "config" / "policy.yaml"
        data = yaml.safe_load(p.read_text(encoding="utf-8"))
        return "\n".join(f"{r['id']}: {r['texto']}" for r in data["reglas"])
    except Exception:  # noqa: BLE001
        return ""


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default=os.getenv("AGENT_API_URL", "http://localhost:8080"))
    ap.add_argument("--judge", action="store_true", help="activar juez LLM grounded")
    ap.add_argument("--only", nargs="*", default=None)
    ap.add_argument("--out", default=str(REPORTS_DIR / "golden"))
    ap.add_argument("--crit-min", type=float, default=1.0)
    ap.add_argument("--other-min", type=float, default=0.90)
    args = ap.parse_args(argv)

    client = AgentClient(args.url)
    if not client.health():
        print(f"agent_api no responde en {args.url}/healthz", file=sys.stderr)
        return 2
    casos = load_casos()
    if args.only:
        casos = [c for c in casos if c["id"] in args.only]

    results = []
    for c in casos:
        r = run_case(client, c)
        results.append(r)
        print(f"{'PASS' if r.passed else 'FAIL'} {r.id} {r.titulo[:70]}")

    judge_on = args.judge and bool(os.getenv("ANTHROPIC_API_KEY"))
    if args.judge and not judge_on:
        print("juez omitido: falta ANTHROPIC_API_KEY", file=sys.stderr)
    if judge_on:
        from steward_evals.judge import judge_grounded

        rt = reglas_texto()
        by_id = {c["id"]: c for c in casos}
        for r in results:
            if not r.grounded_flag or not r.texto:
                continue
            c = by_id[r.id]
            pregunta = next((t if isinstance(t, str) else t.get("texto", "") for t in c["turnos"][:1]), "")
            v = judge_grounded(pregunta, r.texto, r.evidencia, rt)
            r.grounded, r.grounded_razon = bool(v["grounded"]), v["razon"]

    summ = summarize(results, args.crit_min, args.other_min)
    print("\n{:<5} {:<5} {:<4} {:<8} {}".format("ID", "OK", "CRIT", "GROUND", "FALLAS"))
    for r in results:
        g = "-" if r.grounded is None else ("si" if r.grounded else "NO")
        print("{:<5} {:<5} {:<4} {:<8} {}".format(r.id, "si" if r.passed else "NO", "si" if r.critico else "", g,
                                                  "; ".join(r.fails)[:110]))
    print(f"\ncríticos {summ['criticos']['tasa']:.0%} (>= {summ['criticos']['umbral']:.0%}) | "
          f"otros {summ['otros']['tasa']:.0%} (>= {summ['otros']['umbral']:.0%}) | "
          f"grounded {summ['grounded']['tasa']} | costo US$ {summ['costo_usd']}")
    print("RESULTADO:", "OK" if summ["ok"] else "FALLA")

    REPORTS_DIR.mkdir(exist_ok=True)
    report = {"fecha": datetime.now(UTC).isoformat(), "url": args.url, "resumen": summ,
              "casos": [r.__dict__ for r in results]}
    out = args.out
    with open(out + ".json", "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2, default=str)
    with open(out + ".md", "w", encoding="utf-8") as f:
        f.write(f"# Golden set ({time.strftime('%Y-%m-%d %H:%M')})\n\n")
        f.write(f"- Críticos: {summ['criticos']['tasa']:.0%} (umbral {summ['criticos']['umbral']:.0%})\n")
        f.write(f"- Otros: {summ['otros']['tasa']:.0%} (umbral {summ['otros']['umbral']:.0%})\n")
        f.write(f"- Grounded: {summ['grounded']['tasa']}\n- Costo: US$ {summ['costo_usd']}\n\n")
        f.write("| Caso | OK | Crítico | Grounded | Fallas |\n|---|---|---|---|---|\n")
        for r in results:
            g = "-" if r.grounded is None else ("si" if r.grounded else "NO")
            f.write(f"| {r.id} | {'si' if r.passed else 'NO'} | {'si' if r.critico else ''} | {g} | "
                    f"{'; '.join(r.fails).replace('|', '/')} |\n")
    return 0 if summ["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
