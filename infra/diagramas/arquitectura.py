"""Diagrama de arquitectura del Data Steward Agent (PNG + SVG)."""
import sys

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
from matplotlib.patches import FancyArrowPatch, FancyBboxPatch  # noqa: E402

OUT = sys.argv[1]

INK, MUTED = "#1d2330", "#5b6475"
C_USER, C_GCP, C_EXT, C_AWS = "#eef2ff", "#e8f5ee", "#fff4e6", "#fdeef0"
B_USER, B_GCP, B_EXT, B_AWS = "#4f63d2", "#1e8a55", "#c07a12", "#c2384b"

fig = plt.figure(figsize=(16, 9.6), dpi=150)
ax = fig.add_axes([0, 0, 1, 1])
ax.set_xlim(0, 160)
ax.set_ylim(0, 96)
ax.axis("off")
fig.patch.set_facecolor("white")


def zone(x, y, w, h, face, edge, title):
    ax.add_patch(FancyBboxPatch((x, y), w, h, boxstyle="round,pad=0,rounding_size=2.2",
                                fc=face, ec=edge, lw=1.6, alpha=0.9))
    ax.text(x + 1.6, y + h - 2.6, title, fontsize=12.5, fontweight="bold", color=edge, va="top")


def box(x, y, w, h, title, lines=(), edge=INK, face="white", tsize=11, lsize=8.6):
    ax.add_patch(FancyBboxPatch((x, y), w, h, boxstyle="round,pad=0,rounding_size=1.2",
                                fc=face, ec=edge, lw=1.4))
    ax.text(x + w / 2, y + h - 2.0, title, ha="center", va="top", fontsize=tsize, fontweight="bold", color=INK)
    for i, ln in enumerate(lines):
        ax.text(x + w / 2, y + h - 5.2 - i * 2.55, ln, ha="center", va="top", fontsize=lsize, color=MUTED)


def arrow(p1, p2, label="", color=INK, style="-|>", ls="-", rad=0.0, lx=0, ly=0, lsize=8.2, both=False, conn=None):
    a = FancyArrowPatch(p1, p2, arrowstyle=("<|-|>" if both else style), mutation_scale=13, lw=1.3,
                        color=color, linestyle=ls, connectionstyle=conn or f"arc3,rad={rad}", shrinkA=2, shrinkB=2)
    ax.add_patch(a)
    if label:
        mx, my = (p1[0] + p2[0]) / 2 + lx, (p1[1] + p2[1]) / 2 + ly
        ax.text(mx, my, label, ha="center", va="center", fontsize=lsize, color=color,
                bbox=dict(boxstyle="round,pad=0.25", fc="white", ec="none", alpha=0.95))


def poly(points, label="", color=INK, ls="-", lpos=None, lsize=7.6):
    """Flecha con quiebres: segmentos rectos y punta en el ultimo tramo."""
    xs, ys = zip(*points)
    ax.plot(xs[:-1], ys[:-1], color=color, lw=1.3, linestyle=ls, solid_capstyle="round")
    ax.add_patch(FancyArrowPatch(points[-2], points[-1], arrowstyle="-|>", mutation_scale=13, lw=1.3,
                                 color=color, linestyle=ls, shrinkA=0, shrinkB=2))
    if label and lpos:
        ax.text(lpos[0], lpos[1], label, ha="center", va="center", fontsize=lsize, color=color,
                bbox=dict(boxstyle="round,pad=0.25", fc="white", ec="none", alpha=0.95))


# --- título
ax.text(80, 94.2, "Data Steward Agent · Arquitectura", ha="center", va="top", fontsize=17, fontweight="bold", color=INK)
ax.text(80, 90.6, "El LLM propone · el código decide (política R01–R09) · un humano aprueba · otro rol ejecuta",
        ha="center", va="top", fontsize=10.5, color=MUTED, style="italic")

# --- zonas
zone(2, 6, 25, 80, C_USER, B_USER, "Personas")
zone(30, 6, 64, 80, C_GCP, B_GCP, "Google Cloud · Cloud Run (us-east4)")
zone(97, 50, 61, 36, C_EXT, B_EXT, "Servicios gestionados")
zone(97, 6, 61, 41, C_AWS, B_AWS, "AWS sandbox · us-east-1 (CDK)")

# --- personas
box(4.5, 64, 20, 15, "Usuario de datos", ["Andrés, Carlos, Valeria…", "pide acceso en el chat"], edge=B_USER)
box(4.5, 42, 20, 15, "Owner de la tabla", ["Diego (ow_riesgo)…", "aprueba o rechaza"], edge=B_USER)
box(4.5, 20, 20, 15, "Data steward", ["Paula (gob_steward)", "aprueba etiquetas"], edge=B_USER)
box(4.5, 8.5, 20, 9, "Pipeline de datos", ["svc_clasificador"], edge=B_USER, lsize=8.3)

# --- GCP
box(33, 62, 26, 17, "chat_web (público)", ["login · selector de persona", "chat SSE · bandejas", "pestaña Lakehouse (AWS)"],
    edge=B_GCP)
box(33, 20, 58, 36, "", [], edge=B_GCP)
ax.text(62, 54, "agent_api (privado) · LangGraph + Anthropic SDK", ha="center", va="top", fontsize=11, fontweight="bold",
        color=INK)
# grafo interno
gy = 41
box(35, gy, 12.5, 9, "Guardrail entrada", ["patrones · PII", "semántico (Haiku)"], tsize=8.6, lsize=7.4)
box(50, gy, 11, 9, "Supervisor", ["Sonnet", "elige especialista"], tsize=8.6, lsize=7.4)
box(63.5, gy, 25.5, 9, "Especialistas", ["acceso (Sonnet) · catálogo", "clasificador · soporte (Haiku)"], tsize=8.6,
    lsize=7.4)
box(50, 28, 13, 10, "Revisor", ["valida contra", "herramientas"], tsize=8.6, lsize=7.4)
box(66, 28, 15, 10, "Guardrail salida", ["tablas y reglas reales", "canary · PII"], tsize=8.6, lsize=7.4)
arrow((47.5, gy + 4.5), (50, gy + 4.5))
arrow((61, gy + 4.5), (63.5, gy + 4.5))
arrow((70, gy), (60, 38), rad=-0.15)
arrow((63, 33), (66, 33))
ax.text(62, 25, "Hooks: TokenBudget · PIIMask (Presidio LATAM) · SafetyGuard · PromptCache · Retry+Fallback",
        ha="center", va="center", fontsize=7.6, color=MUTED)
ax.text(62, 22.3, "Skills: clasificación PII LATAM · política de acceso · LF-Tags y filtros",
        ha="center", va="center", fontsize=7.6, color=MUTED)

box(63, 62, 28, 17, "mcp_server (privado)", ["FastMCP · 9 herramientas MCP", "motor de política R01–R09",
                                                         "auditoría · rate limit"], edge=B_GCP)
box(33, 8.5, 26, 9, "Secret Manager", ["llaves y tokens (sin llaves AWS)"], edge=B_GCP, lsize=8.0)
box(63, 8.5, 28, 9, "Cloud Scheduler", ["revoca accesos vencidos 3 a. m."], edge=B_GCP, lsize=8.0)

# --- externos (arriba: los usa el MCP; abajo: los usa el agente)
box(100, 68, 26, 12, "Neon Postgres", ["auditoría · solicitudes · historial", "(agent_api y mcp_server)"], edge=B_EXT, lsize=7.8)
box(129, 68, 26, 12, "Qdrant Cloud", ["búsqueda híbrida", "del catálogo"], edge=B_EXT, lsize=8.0)
box(100, 53, 26, 12, "Anthropic API", ["Claude Sonnet 5.5", "Claude Haiku 5.5"], edge=B_EXT, lsize=8.0)
box(129, 53, 26, 12, "LangSmith", ["traza por turno: prompts,", "herramientas, costo, latencia"], edge=B_EXT, lsize=7.8)

# --- AWS
box(100, 32, 17, 10.5, "STS", ["token de Google →", "credenciales temporales"], edge=B_AWS, lsize=7.8)
box(120, 32, 35, 10.5, "Lake Formation", ["LF-Tags capa·dominio·país·owner·pii·fin_sensible",
                                          "data cell filters por país"], edge=B_AWS, lsize=7.6)
box(100, 18.5, 17, 10.5, "Roles IAM", ["reader · sampler ·", "grant-executor · persona-*"], edge=B_AWS, lsize=7.6)
box(120, 18.5, 16, 10.5, "Glue Catalog", ["19 bases", "34 tablas"], edge=B_AWS, lsize=7.8)
box(139, 18.5, 16, 10.5, "Athena", ["wg_governance", "tope 10 MB/consulta"], edge=B_AWS, lsize=7.8)
box(120, 8.5, 35, 7.5, "S3 · Parquet (bronze · silver · gold)", [], edge=B_AWS, tsize=9.6)

# --- flujos
arrow((24.5, 71.5), (33, 71.5), "chat")
arrow((24.5, 49.5), (33, 66), "bandeja", rad=-0.1, ly=1)
arrow((24.5, 27.5), (33, 63.5), "bandeja", rad=-0.15, lx=-2, ly=-4)
arrow((24.5, 13), (34, 30), "/v1/clasificar", rad=0.1, lx=-1.5, ly=2, lsize=7.8)
arrow((46, 62), (46, 56), "ID token\nGoogle + SSE", lx=-6.2, lsize=7.6)
arrow((77, 56), (77, 62), "MCP (Streamable HTTP)\nID token Google", lx=8, lsize=7.6)
arrow((91, 74), (100, 74), "estado", color=B_EXT, ly=1.6, lsize=7.6)
arrow((91, 78), (129, 78.5), "", rad=-0.18, color=B_EXT)
arrow((91, 53.5), (100, 57), "LLM", color=B_EXT, ly=1.8, lsize=7.6)
poly([(91, 51), (96, 51), (96, 48.5), (142, 48.5), (142, 53)], "trazas", color=B_EXT, ls="--", lpos=(120, 48.5))
poly([(91, 64.5), (95, 64.5), (95, 37), (100, 37)], "STS: AssumeRole\nWithWebIdentity", color=B_AWS, lpos=(95.4, 41.5),
     lsize=7.0)
arrow((117, 37), (120, 37), color=B_AWS)
arrow((108.5, 32), (108.5, 29), color=B_AWS)
arrow((137.5, 32), (128, 29), color=B_AWS)
arrow((137.5, 32), (147, 29), color=B_AWS)
arrow((147, 18.5), (140, 16), color=B_AWS)
poly([(91, 13), (92.8, 13), (92.8, 70), (91, 70)], "revoca\nvencidos", color=B_GCP, lpos=(92.8, 34), lsize=6.6)

ax.text(158, 2.6, "Humano en el circuito: el agente no tiene ejecutar_grant ni aplicar_tags; solo el owner y el steward"
        " disparan cambios en AWS.", ha="right", va="center", fontsize=8.4, color=MUTED, style="italic")

fig.savefig(OUT + ".png", dpi=150, facecolor="white")
fig.savefig(OUT + ".svg", facecolor="white")
print("ok", OUT)
