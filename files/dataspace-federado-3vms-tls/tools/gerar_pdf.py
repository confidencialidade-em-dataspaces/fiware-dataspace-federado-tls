"""
Gera fluxo-dataspace-federado.pdf a partir do trace real (tools/roteiro-trace.json).

Página 1: diagrama de sequência completo (7 linhas de vida, 3 domínios de rede).
Página 2: anatomia das mensagens NGSI federadas (payloads reais extraídos do trace).

Uso: python tools/gerar_pdf.py [saida.pdf]
"""

import json
import os
import re
import sys
import textwrap

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.backends.backend_pdf import PdfPages
from matplotlib.patches import FancyBboxPatch, Rectangle

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = sys.argv[1] if len(sys.argv) > 1 else os.path.join(ROOT, "fluxo-dataspace-federado.pdf")
DATA = json.load(open(os.path.join(ROOT, "tools", "roteiro-trace.json"), encoding="utf-8"))

LANES = [
    ("simulador", "Simulador\n(navegador)", None),
    ("orion-baterias", "Orion\nBaterias", "bat"),
    ("connector-baterias", "Conector\nBaterias", "bat"),
    ("connector-montadora", "Conector\nMontadora", "mont"),
    ("orion-montadora", "Orion\nMontadora", "mont"),
    ("connector-assentos", "Conector\nAssentos", "ass"),
    ("orion-assentos", "Orion\nAssentos", "ass"),
]
DOMS = {
    "bat": ("FORNECEDOR TIER-1 BATERIAS — domínio de rede próprio", "#e8f3ec", "#2e8b57"),
    "mont": ("MONTADORA (OEM) — domínio de rede próprio", "#e8eff8", "#3b73b9"),
    "ass": ("FORNECEDOR TIER-1 ASSENTOS JIS — domínio de rede próprio", "#f1ebf8", "#7a4fb5"),
}
KIND = {
    "sim": ("#333333", "chamada orquestrada pelo simulador (REST)"),
    "control": ("#c77700", "control plane conector ↔ conector (catálogo, negociação, subscribe)"),
    "ngsi": ("#1b7f5a", "NGSI-v2 intra-domínio (conector ↔ seu Orion)"),
    "fed-push": ("#1f5fa8", "federação PUSH: subscription → egress → ingress → /v2/op/notify"),
    "fed-pull": ("#6b3fa0", "federação PULL: registration → forwarding → /v2/op/query"),
}
STAGES = {s["id"]: s["title"] for s in DATA["stages"]}
STAGE_COLOR = {"E0": "#2f6b4f", "E1": "#2f6b4f", "E2": "#1f5fa8", "E3": "#1f5fa8", "E4": "#1f5fa8",
               "E5": "#6b3fa0", "E6": "#b4532a", "E7": "#b4532a"}

X0, DX = 1.1, 2.05
LX = {lid: X0 + i * DX for i, (lid, _, _) in enumerate(LANES)}
W = X0 + DX * (len(LANES) - 1) + 1.2
ROW, ROW_NOTE, STAGE_H, HEAD = 0.36, 0.5, 0.62, 1.35


def short(p):
    p = re.sub(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", lambda m: "{" + m.group(0)[:8] + "}", p)
    p = re.sub(r"urn:ngsi-ld:([A-Za-z]+):[a-z]+:([A-Za-z0-9\-]+)", r"{\1:\2}", p)
    return re.sub(r"\?.*$", "", p)


def res_label(e):
    t = str(e.get("status") or "erro")
    body = e.get("body")
    if isinstance(body, dict) and e.get("status", 0) >= 400 and body.get("detail"):
        d = body["detail"] if isinstance(body["detail"], str) else json.dumps(body["detail"])
        t += " " + d
    elif e.get("status") == 201 and (e.get("headers") or {}).get("Location"):
        t += " Created  Location " + short(e["headers"]["Location"]).replace("/v2/", "")
    elif e.get("status") == 204:
        t += " No Content"
    return t[:78] + ("…" if len(t) > 78 else "")


# ----------------------------------------------------------------------------- layout
events = DATA["events"]
rows, y, last = [], HEAD + 0.25, None
for e in events:
    if e["stage"] != last:
        rows.append(("stage", y, e["stage"]))
        y += STAGE_H
        last = e["stage"]
    note = e["phase"] == "req" and e["kind"] in ("fed-push", "fed-pull", "control") and e.get("note")
    rows.append(("msg", y, e))
    y += ROW_NOTE if note else ROW
H = y + 1.4

with PdfPages(OUT) as pdf:
    fig = plt.figure(figsize=(W, H))
    ax = fig.add_axes([0, 0, 1, 1])
    ax.set_xlim(0, W)
    ax.set_ylim(H, 0)
    ax.axis("off")

    # faixas de domínio
    for k, (label, fill, stroke) in DOMS.items():
        xs = [LX[l] for l, _, d in LANES if d == k]
        x1, x2 = min(xs) - DX / 2 + 0.1, max(xs) + DX / 2 - 0.1
        ax.add_patch(FancyBboxPatch((x1, 0.2), x2 - x1, H - 1.1, boxstyle="round,pad=0,rounding_size=0.12",
                                    fc=fill, ec=stroke, lw=1.0, zorder=0))
        ax.text((x1 + x2) / 2, 0.42, label, ha="center", va="center", fontsize=7, weight="bold", color=stroke)

    # blocos de etapa (fundo) para federação e política
    stage_rows = [r for r in rows if r[0] == "stage"]
    for i, (_, sy, sid) in enumerate(stage_rows):
        ey = stage_rows[i + 1][1] if i + 1 < len(stage_rows) else H - 0.95
        if sid in ("E2", "E3", "E4"):
            fc = "#d7e6f6"
        elif sid == "E5":
            fc = "#e6dcf3"
        elif sid in ("E6", "E7"):
            fc = "#fbe3d3"
        else:
            continue
        ax.add_patch(FancyBboxPatch((0.15, sy + 0.05), W - 0.3, ey - sy - 0.12,
                                    boxstyle="round,pad=0,rounding_size=0.1", fc=fc, ec="none", alpha=0.55, zorder=0.5))

    # linhas de vida e cabeçalhos
    for lid, label, dom in LANES:
        x = LX[lid]
        ax.plot([x, x], [HEAD - 0.2, H - 0.95], color="#888", lw=0.7, ls=(0, (2, 3)), zorder=1)
        ec = DOMS[dom][2] if dom else "#333"
        ax.add_patch(FancyBboxPatch((x - 0.62, 0.62), 1.24, 0.5, boxstyle="round,pad=0,rounding_size=0.06",
                                    fc="white", ec=ec, lw=1.1, zorder=3))
        ax.text(x, 0.87, label, ha="center", va="center", fontsize=7.5, weight="bold", zorder=4, linespacing=1.1)

    # mensagens
    for kind_, ry, payload in rows:
        if kind_ == "stage":
            sid = payload
            ax.plot([0.15, W - 0.15], [ry + 0.12, ry + 0.12], color="#bbb", lw=0.6, zorder=1)
            ax.add_patch(FancyBboxPatch((0.25, ry + 0.24), 0.5, 0.22, boxstyle="round,pad=0,rounding_size=0.1",
                                        fc=STAGE_COLOR[sid], ec="none", zorder=3))
            ax.text(0.5, ry + 0.35, sid, ha="center", va="center", fontsize=7, color="white", weight="bold", zorder=4)
            ax.text(0.85, ry + 0.35, STAGES[sid], va="center", fontsize=8, weight="bold", zorder=4)
            continue
        e = payload
        x1, x2 = LX.get(e["from"], LX["simulador"]), LX.get(e["to"], LX["simulador"])
        yy = ry + 0.26
        is_res = e["phase"] == "res"
        err = is_res and (e.get("status", 0) >= 400 or e.get("status") == 0)
        color = "#c62828" if err else KIND[e["kind"]][0]
        fed = e["kind"] in ("fed-push", "fed-pull")
        lw = 1.6 if fed else 0.9
        d = 1 if x2 > x1 else -1
        ax.annotate("", xy=(x2 - d * 0.04, yy), xytext=(x1 + d * 0.04, yy), zorder=3,
                    arrowprops=dict(arrowstyle="-|>", color=color, lw=lw, ls="--" if is_res else "-",
                                    shrinkA=0, shrinkB=0, mutation_scale=7))
        label = res_label(e) if is_res else f"{e['method']} {short(e['path'])}"
        ax.text((x1 + x2) / 2, yy - 0.06, label, ha="center", va="bottom", fontsize=5.6, zorder=4,
                color=color if (fed or err or not is_res) else "#555",
                weight="bold" if (fed and not is_res) else "normal",
                bbox=dict(fc="white", ec="none", alpha=0.75, pad=0.3) if not is_res else None)
        if e["phase"] == "req" and e["kind"] in ("fed-push", "fed-pull", "control") and e.get("note"):
            ax.text((x1 + x2) / 2, yy + 0.05, e["note"], ha="center", va="top", fontsize=5,
                    style="italic", color="#444", zorder=4)

    # legenda
    ly = H - 0.75
    lx = 0.3
    for k, (c, txt) in KIND.items():
        ax.annotate("", xy=(lx + 0.45, ly), xytext=(lx, ly),
                    arrowprops=dict(arrowstyle="-|>", color=c, lw=1.4 if k.startswith("fed") else 0.9, mutation_scale=7))
        ax.text(lx + 0.52, ly, txt, va="center", fontsize=6, color=c, weight="bold" if k.startswith("fed") else "normal")
        lx += 0.65 + len(txt) * 0.052
        if lx > W - 3:
            lx, ly = 0.3, ly + 0.25
    ax.annotate("", xy=(lx + 0.45, ly), xytext=(lx, ly),
                arrowprops=dict(arrowstyle="-|>", color="#c62828", lw=0.9, ls="--", mutation_scale=7))
    ax.text(lx + 0.52, ly, "resposta 4xx (política aplicada pelo conector)", va="center", fontsize=6, color="#c62828")
    ax.text(0.3, H - 0.3, "Data space federado na cadeia automotiva — Orion NGSI-v2 com federação mediada por conectores "
            "(trace real gerado por tools/roteiro.py)", fontsize=6.5, color="#555")
    pdf.savefig(fig)
    plt.close(fig)

    # ------------------------------------------------------------------ página 2: anatomia NGSI
    def find(pred):
        return next(e for e in events if pred(e))

    def res_of(e):
        return next((x for x in events if x["rid"] == e["rid"] and x["phase"] == "res"), None)

    sub_req = find(lambda e: e["phase"] == "req" and e["path"].startswith("/v2/subscriptions") and e["from"] == "connector-baterias")
    egress = find(lambda e: e["phase"] == "req" and e["path"].startswith("/federation/egress") and e["from"] == "orion-baterias")
    ingress = find(lambda e: e["phase"] == "req" and e["path"].startswith("/federation/ingress") and e["from"] == "connector-baterias")
    notify = find(lambda e: e["phase"] == "req" and e["path"].startswith("/v2/op/notify") and e["from"] == "connector-montadora")
    reg = find(lambda e: e["phase"] == "req" and e["path"].startswith("/v2/registrations") and e["from"] == "connector-montadora")
    fwd = find(lambda e: e["phase"] == "req" and e["path"].startswith("/federation/forward") and e["stage"] == "E5")
    q = find(lambda e: e["phase"] == "req" and e["path"].startswith("/v2/op/query") and e["from"] == "connector-baterias" and e["stage"] == "E5")
    q_res = res_of(q)

    def compact(obj, keep_md=False, max_lines=34):
        def trim(o):
            if isinstance(o, dict):
                out = {}
                for k, v in o.items():
                    if k == "metadata" and not v:
                        continue
                    if k == "metadata" and not keep_md:
                        out[k] = "{…}"
                        continue
                    out[k] = trim(v)
                return out
            if isinstance(o, list):
                return [trim(x) for x in o]
            return o
        txt = json.dumps(trim(obj), ensure_ascii=False, indent=1)
        txt = re.sub(r'\{\n\s*"type": ("[^"]+"),\n\s*"value": ([^\n]+)\n\s*\}', r'{"type": \1, "value": \2}', txt)
        lines = txt.splitlines()
        return "\n".join(lines[:max_lines] + (["  …"] if len(lines) > max_lines else []))

    def headers_txt(e):
        return "\n".join(f"{k}: {v}" for k, v in (e.get("headers") or {}).items())

    md_only = {"id": notify["body"]["data"][0]["id"], "type": notify["body"]["data"][0]["type"],
               "quantityReady": notify["body"]["data"][0]["quantityReady"]}
    panels = [
        ("1 · Subscription criada no Orion do fornecedor (E2)",
         f"POST /v2/subscriptions   (conector-baterias → orion-baterias)\n{headers_txt(sub_req)}",
         compact(sub_req["body"]), KIND["ngsi"][0],
         "O destino da notificação é o egress do PRÓPRIO conector — o Orion do fornecedor nunca conhece o Orion da montadora. "
         "O 'expires' é o TTL do acordo."),
        ("2 · Notificação NGSI do Orion para o egress (E3)",
         f"POST {short(egress['path'])}   (orion-baterias → conector-baterias)\n{headers_txt(egress)}",
         compact(egress["body"]), KIND["fed-push"][0],
         "Payload completo, inclusive unitCost e cellSupplier, que são confidenciais. Ainda está dentro do domínio do fornecedor."),
        ("3 · Mensagem federada entre domínios (E3)",
         f"POST {short(ingress['path'])}   (conector-baterias → conector-montadora)\n{headers_txt(ingress)}",
         compact(ingress["body"]), KIND["fed-push"][0],
         "Única mensagem que cruza a fronteira. O egress removeu os atributos fora do acordo; identidade (X-Connector-Id) e "
         "acordo (X-Agreement-Id) vão nos cabeçalhos."),
        ("4 · /v2/op/notify no Orion da montadora (E3)",
         f"POST /v2/op/notify   (conector-montadora → orion-montadora)\n{headers_txt(notify)}",
         compact({"subscriptionId": notify["body"]["subscriptionId"], "data": [md_only]}, keep_md=True), KIND["fed-push"][0],
         "Federação nativa do Orion (equivale a /v2/op/update append). O ingress carimba o acordo como METADADO NGSI em cada "
         "atributo e grava em /federado/baterias: a política viaja junto com a cópia."),
        ("5 · Registration (context provider) no Orion da montadora (E2)",
         f"POST /v2/registrations   (conector-montadora → orion-montadora)\n{headers_txt(reg)}",
         compact(reg["body"]), KIND["ngsi"][0],
         "Para o pull, o provider registrado é o conector da própria montadora; supportedForwardingMode = query."),
        ("6 · Consulta federada por forwarding (E5)",
         f"POST {short(fwd['path'])}  (orion-montadora → conector-montadora)\n"
         f"→ POST /federation/provider/…/v2/op/query → POST /v2/op/query no orion-baterias\nresposta:",
         compact(fwd["body"]) + "\n\n" + compact(q_res["body"], max_lines=14), KIND["fed-pull"][0],
         "O Orion da montadora encaminha POST {provider}/op/query. O conector do fornecedor restringe entidade e atributos "
         "(warehouseCost não sai) antes de consultar o seu Orion."),
    ]

    fig = plt.figure(figsize=(16.5, 23.4))
    fig.text(0.04, 0.975, "Anatomia das mensagens NGSI-v2 na federação (payloads reais do trace)", fontsize=17, weight="bold")
    fig.text(0.04, 0.962, "Fluxo PUSH: Orion fornecedor → conector fornecedor (egress) → conector montadora (ingress) → "
             "Orion montadora /v2/op/notify   ·   Fluxo PULL: Orion montadora → registration/forwarding → conector → "
             "conector → Orion fornecedor /v2/op/query", fontsize=9, color="#444")
    cols, rws = 2, 3
    for i, (title, head, body, color, expl) in enumerate(panels):
        c, r = i % cols, i // cols
        x0, y0 = 0.04 + c * 0.475, 0.935 - r * 0.31
        axp = fig.add_axes([x0, y0 - 0.29, 0.445, 0.29])
        axp.axis("off")
        axp.add_patch(Rectangle((0, 0), 1, 1, transform=axp.transAxes, fc="#fafafa", ec=color, lw=1.4))
        axp.add_patch(Rectangle((0, 0.93), 1, 0.07, transform=axp.transAxes, fc=color, ec=color))
        axp.text(0.02, 0.965, title, transform=axp.transAxes, va="center", fontsize=10.5, color="white", weight="bold")
        axp.text(0.02, 0.915, "\n".join(textwrap.wrap(expl, 95)), transform=axp.transAxes, va="top", fontsize=8.6,
                 color="#333", style="italic")
        axp.text(0.02, 0.83, head, transform=axp.transAxes, va="top", fontsize=7.6, family="DejaVu Sans Mono",
                 color=color, weight="bold")
        axp.text(0.02, 0.83 - 0.03 * (head.count("\n") + 1) - 0.01, body, transform=axp.transAxes, va="top",
                 fontsize=7.4, family="DejaVu Sans Mono", color="#222")
    pdf.savefig(fig)
    plt.close(fig)

print("gerado:", OUT)
