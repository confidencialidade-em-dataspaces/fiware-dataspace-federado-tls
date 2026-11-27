"""
Executa o roteiro completo da demo federada contra os conectores em execução e grava o
trace consolidado (todas as mensagens, em ordem) em:
  - simulator/roteiro.js        (usado pelo simulador no "modo roteiro", sem backend)
  - tools/roteiro-trace.json    (usado por tools/gerar_pdf.py)

Uso: python tools/roteiro.py [host]      (padrão: localhost; portas 8080/8081/8082)
  Em 3 VMs: URL_MONTADORA=http://IP1:8080 URL_BATERIAS=http://IP2:8080 URL_ASSENTOS=http://IP3:8080 \
            python tools/roteiro.py
"""

import json
import os
import sys
import time

import httpx

# Cenario TLS: CA_FILE=tls/certs/ca.crt para validar o certificado dos proxies HTTPS.
VERIFY = os.getenv("CA_FILE") or True

HOST = sys.argv[1] if len(sys.argv) > 1 else "localhost"
TOKEN = os.getenv("SHARED_TOKEN", "dataspace-demo-trust-2026")
C = {
    "montadora": os.getenv("URL_MONTADORA", f"http://{HOST}:8080"),
    "baterias": os.getenv("URL_BATERIAS", f"http://{HOST}:8081"),
    "assentos": os.getenv("URL_ASSENTOS", f"http://{HOST}:8082"),
}
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

STAGES = [
    ("E0", "Publicar contexto local (cada domínio no seu Orion)"),
    ("E1", "Descoberta e negociação (conector ↔ conector)"),
    ("E2", "Estabelecer a federação NGSI (subscriptions + registrations)"),
    ("E3", "Federação PUSH: fornecedores → montadora"),
    ("E4", "Federação PUSH: montadora → fornecedores (fan-out)"),
    ("E5", "Federação PULL: montadora consulta estoque (forwarding)"),
    ("E6", "Soberania após a federação (uso da cópia)"),
    ("E7", "Revogação do acordo pelo fornecedor"),
]


def post(who, path, body, stage, expect_ok=True):
    r = httpx.post(C[who] + path, json=body, timeout=30.0, verify=VERIFY,
                   headers={"Authorization": f"Bearer {TOKEN}", "X-Stage": stage})
    flag = "ok " if r.status_code < 300 else "ERR"
    print(f"  [{flag}] {who:9s} POST {path} -> {r.status_code}")
    if expect_ok and r.status_code >= 300:
        raise SystemExit(f"falhou: {r.text}")
    return r


def settle():
    time.sleep(0.8)  # notificações do Orion são assíncronas


def main():
    for who in C:
        httpx.post(C[who] + "/reset", timeout=10.0, verify=VERIFY)
    s = {k: k for k, _ in STAGES}  # X-Stage leva só o id (cabeçalho HTTP é ASCII)

    titles = dict(STAGES)
    print("E0", titles["E0"])
    for who in ("montadora", "baterias", "assentos"):
        post(who, "/seed", {}, s["E0"])

    print("E1", titles["E1"])
    ag = {}
    ag["mont<-bat"] = post("montadora", "/contract/request", {"providerId": "connector-baterias"}, s["E1"]).json()
    ag["mont<-ass"] = post("montadora", "/contract/request", {"providerId": "connector-assentos"}, s["E1"]).json()
    ag["bat<-mont"] = post("baterias", "/contract/request", {"providerId": "connector-montadora"}, s["E1"]).json()
    ag["ass<-mont"] = post("assentos", "/contract/request", {"providerId": "connector-montadora"}, s["E1"]).json()

    print("E2", titles["E2"])
    post("montadora", "/federation/start", {"agreementId": ag["mont<-bat"]["agreementId"]}, s["E2"])
    post("montadora", "/federation/start", {"agreementId": ag["mont<-ass"]["agreementId"]}, s["E2"])
    post("baterias", "/federation/start", {"agreementId": ag["bat<-mont"]["agreementId"]}, s["E2"])
    post("assentos", "/federation/start", {"agreementId": ag["ass<-mont"]["agreementId"]}, s["E2"])

    print("E3", titles["E3"])
    post("baterias", "/simulate/update", {"target": "push"}, s["E3"]); settle()
    post("assentos", "/simulate/update", {"target": "push"}, s["E3"]); settle()

    print("E4", titles["E4"])
    post("montadora", "/simulate/update", {"target": "push"}, s["E4"]); settle()

    print("E5", titles["E5"])
    post("baterias", "/simulate/update", {"target": "pull"}, s["E5"])
    post("montadora", "/app/query", {"providerId": "connector-baterias"}, s["E5"])
    post("assentos", "/simulate/update", {"target": "pull"}, s["E5"])
    post("montadora", "/app/query", {"providerId": "connector-assentos"}, s["E5"])

    print("E6", titles["E6"])
    lot = "urn:ngsi-ld:SupplyLot:baterias:L-2026-0412"
    post("montadora", "/use", {"entityId": lot, "action": "visualizar"}, s["E6"])
    post("montadora", "/use", {"entityId": lot, "action": "redistribuir", "targetConnectorId": "connector-assentos"},
         s["E6"], expect_ok=False)

    print("E7", titles["E7"])
    post("baterias", "/federation/revoke", {"consumerId": "connector-montadora"}, s["E7"])
    post("baterias", "/simulate/update", {"target": "push"}, s["E7"]); settle()
    post("montadora", "/app/query", {"providerId": "connector-baterias"}, s["E7"], expect_ok=False)
    settle()

    events = []
    for who in C:
        events += httpx.get(C[who] + "/trace", timeout=10.0, verify=VERIFY).json()
    events.sort(key=lambda e: (e["ts"], e["connector"], e["seq"]))
    t0 = events[0]["ts"]
    for e in events:
        e["t"] = round((e["ts"] - t0) * 1000)  # ms relativos, para o modo roteiro
    states = {who: httpx.get(C[who] + "/entities", timeout=10.0, verify=VERIFY).json() for who in C}
    out = {"stages": [{"id": k, "title": v} for k, v in STAGES], "events": events, "finalState": states}
    # Rodando com tools/run_local.sh os endereços saem como localhost:porta; normaliza para os
    # nomes de serviço do docker-compose, que é como a demo é implantada de verdade.
    txt = json.dumps(out, ensure_ascii=False)
    for port, name in ((8080, "connector-montadora:8080"), (8081, "connector-baterias:8080"),
                       (8082, "connector-assentos:8080"), (1026, "orion-montadora:1026"),
                       (1027, "orion-baterias:1026"), (1028, "orion-assentos:1026")):
        txt = txt.replace(f"{HOST}:{port}", name)
    for pid_, url_ in C.items():  # modo 3 VMs: normaliza IP:porta dos conectores para o nome do servico
        txt = txt.replace(url_.split("://", 1)[1], f"connector-{pid_}:8080")
    out = json.loads(txt)

    with open(os.path.join(ROOT, "tools", "roteiro-trace.json"), "w", encoding="utf-8") as fh:
        json.dump(out, fh, ensure_ascii=False, indent=1)
    with open(os.path.join(ROOT, "simulator", "roteiro.js"), "w", encoding="utf-8") as fh:
        fh.write("// Gerado por tools/roteiro.py -- trace real de uma execução completa da demo.\n")
        fh.write("window.ROTEIRO = " + json.dumps(out, ensure_ascii=False) + ";\n")
    print(f"\n{len(events)} eventos gravados (simulator/roteiro.js, tools/roteiro-trace.json)")


if __name__ == "__main__":
    main()
