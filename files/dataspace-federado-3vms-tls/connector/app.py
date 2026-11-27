"""
Conector didático de data space FEDERADO (cadeia automotiva).

Evolução do conector da `dataspace-demo`: agora cada participante (montadora e dois
fornecedores Tier-1) tem o seu próprio Orion e o seu próprio conector, e os brokers
passam a trocar contexto NGSI-v2 entre si (federação de Context Brokers) -- mas sempre
atravessando os conectores, que fazem o papel de PEP (Policy Enforcement Point) na
borda de cada domínio.

Dois modos de federação NGSI-v2 do Orion são demonstrados:

  PUSH (subscription -> /v2/op/notify)
    Orion do provedor --notify--> conector provedor /federation/egress (filtra atributos,
    checa acordo) --> conector consumidor /federation/ingress (verifica identidade,
    carimba metadados de política) --> Orion do consumidor POST /v2/op/notify

  PULL (registration / context provider -> /v2/op/query)
    app local --GET--> Orion do consumidor --forwarding POST /v2/op/query--> conector
    consumidor /federation/forward --> conector provedor /federation/provider -->
    Orion do provedor POST /v2/op/query

O mesmo código roda nos três participantes; PARTICIPANT_ID escolhe o bloco em
participants.json. Todo request/response que cruza um conector é registrado em /trace,
de onde o simulador monta o diagrama de sequência ao vivo.

Simplificações (as mesmas da demo original): token compartilhado no lugar de
mTLS/DAPS/Verifiable Credentials, e negociação request/response no lugar do Dataspace
Protocol (DSP). Orion clássico NGSI-v2.
"""

import json
import os
import threading
import time
import uuid
from collections import deque
from datetime import datetime, timedelta, timezone
from typing import Optional
from urllib.parse import urlsplit

import httpx
from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel

PID = os.getenv("PARTICIPANT_ID", "montadora")
SHARED_TOKEN = os.getenv("SHARED_TOKEN", "dataspace-demo-trust-2026")
POLICY_TTL_MINUTES = int(os.getenv("POLICY_TTL_MINUTES", "15"))
# TLS entre conectores: arquivo da CA do laboratorio usada para validar o certificado
# dos outros conectores (que ficam atras de um proxy HTTPS). Sem a variavel, usa a
# validacao padrao do httpx.
PEER_CA_FILE = os.getenv("PEER_CA_FILE", "")
PEER_VERIFY = PEER_CA_FILE if PEER_CA_FILE else True
PARTICIPANTS_FILE = os.getenv(
    "PARTICIPANTS_FILE", os.path.join(os.path.dirname(os.path.abspath(__file__)), "participants.json")
)

with open(PARTICIPANTS_FILE, encoding="utf-8") as fh:
    PARTICIPANTS = json.load(fh)

# Endereços podem ser sobrescritos por variável de ambiente (útil fora do Docker).
for _pid, _p in PARTICIPANTS.items():
    _p["orionUrl"] = os.getenv(f"ORION_URL_{_pid.upper()}", _p["orionUrl"])
    _p["publicUrl"] = os.getenv(f"PUBLIC_URL_{_pid.upper()}", _p["publicUrl"])

ME = PARTICIPANTS[PID]
CONNECTOR_ID = ME["connectorId"]
ORION_URL = ME["orionUrl"]
PUBLIC_URL = ME["publicUrl"]
SERVICE_PATH = ME["servicePath"]
OFFER = ME["offer"]
ORION_LANE = f"orion-{PID}"
BY_CONNECTOR = {p["connectorId"]: (pid, p) for pid, p in PARTICIPANTS.items()}

app = FastAPI(title=f"Conector federado - {CONNECTOR_ID}")

PROVIDED: dict = {}   # acordos em que ESTE participante é provedor
CONSUMED: dict = {}   # acordos em que ESTE participante é consumidor
UPDATE_STEP = {"push": 0, "pull": 0}


def now() -> datetime:
    return datetime.now(timezone.utc)


def ngsi_date(dt: datetime) -> str:
    """NGSI-v2 exige milissegundos + 'Z' em atributos DateTime."""
    return dt.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def federated_path(provider_pid: str) -> str:
    """ServicePath onde o Orion consumidor guarda as cópias federadas de um provedor."""
    return f"/federado/{provider_pid}"


# ---------------------------------------------------------------------------
# Trace: tudo que cruza o conector vira evento para o diagrama de sequência
# ---------------------------------------------------------------------------

TRACE: deque = deque(maxlen=3000)
_lock = threading.Lock()
_seq = 0
CURRENT_STAGE = "-"
TRACED_HEADERS = {
    "authorization", "content-type", "fiware-service", "fiware-servicepath", "ngsiv2-attrsformat",
    "x-connector-id", "x-agreement-id", "x-stage", "location", "fiware-correlator",
}
UNTRACED_PATHS = ("/health", "/trace", "/entities", "/info", "/agreements", "/reset", "/docs", "/openapi.json")


def _emit(ev: dict):
    global _seq
    with _lock:
        _seq += 1
        ev.update({"seq": _seq, "ts": time.time(), "connector": CONNECTOR_ID, "stage": CURRENT_STAGE})
        TRACE.append(ev)


def _new_rid() -> str:
    return f"{CONNECTOR_ID}-{uuid.uuid4().hex[:8]}"


def _clean_headers(headers) -> dict:
    out = {}
    for k, v in headers.items():
        if k.lower() in TRACED_HEADERS:
            if k.lower() == "authorization" and v.startswith("Bearer "):
                v = "Bearer " + v[7:17] + "…"
            out[k] = v
    return out


def _parse(raw: bytes):
    if not raw:
        return None
    try:
        return json.loads(raw)
    except ValueError:
        return raw.decode("utf-8", "replace")[:2000]


def lane_for_url(url: str) -> str:
    if url.startswith(ORION_URL):
        return ORION_LANE
    for pid, p in PARTICIPANTS.items():
        if url.startswith(p["publicUrl"]):
            return p["connectorId"]
    return urlsplit(url).netloc


def call(method: str, url: str, *, kind: str, note: str = "", headers: Optional[dict] = None,
         json_body=None, params: Optional[dict] = None) -> httpx.Response:
    """Faz a chamada de saída e registra request e response no trace."""
    to = lane_for_url(url)
    hdrs = dict(headers or {})
    hdrs.setdefault("X-Stage", CURRENT_STAGE)
    if to.startswith("connector-"):
        hdrs.setdefault("Authorization", f"Bearer {SHARED_TOKEN}")
        hdrs.setdefault("X-Connector-Id", CONNECTOR_ID)
    if json_body is not None:
        hdrs.setdefault("Content-Type", "application/json")
    parts = urlsplit(url)
    path = parts.path + (("?" + parts.query) if parts.query else "")
    if params:
        path += ("&" if "?" in path else "?") + "&".join(f"{k}={v}" for k, v in params.items())
    rid = _new_rid()
    _emit({"rid": rid, "phase": "req", "from": CONNECTOR_ID, "to": to, "method": method, "path": path,
           "headers": _clean_headers({k: v for k, v in hdrs.items() if k != "X-Stage"}),
           "body": json_body, "kind": kind, "note": note})
    last_exc = None
    for _ in range(5):
        try:
            with httpx.Client(timeout=15.0, verify=PEER_VERIFY) as client:
                r = client.request(method, url, headers=hdrs, json=json_body, params=params)
            break
        except httpx.TransportError as exc:  # DNS do Docker / broker ainda subindo
            last_exc = exc
            time.sleep(1.5)
    else:
        _emit({"rid": rid, "phase": "res", "from": to, "to": CONNECTOR_ID, "method": method, "path": path,
               "status": 0, "body": {"erro": str(last_exc)}, "kind": kind, "headers": {}})
        raise HTTPException(status_code=502, detail=f"{to} inacessível: {last_exc}")
    _emit({"rid": rid, "phase": "res", "from": to, "to": CONNECTOR_ID, "method": method, "path": path,
           "status": r.status_code, "headers": _clean_headers(r.headers), "body": _parse(r.content),
           "kind": kind})
    return r


def inbound_kind(path: str) -> str:
    if path.startswith("/federation/egress") or path.startswith("/federation/ingress"):
        return "fed-push"
    if path.startswith("/federation/forward") or path.startswith("/federation/provider"):
        return "fed-pull"
    return "sim"


class TraceMiddleware:
    """Registra as chamadas que CHEGAM ao conector vindas do simulador ou do Orion local.
    Chamadas vindas de outro conector (cabeçalho X-Connector-Id) já foram registradas
    pelo remetente e não são duplicadas."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        global CURRENT_STAGE
        if scope["type"] != "http" or scope["method"] == "OPTIONS" or scope["path"].startswith(UNTRACED_PATHS):
            return await self.app(scope, receive, send)
        headers = {k.decode().lower(): v.decode() for k, v in scope["headers"]}
        if headers.get("x-stage"):
            CURRENT_STAGE = headers["x-stage"]
        if "x-connector-id" in headers:
            return await self.app(scope, receive, send)

        path = scope["path"]
        from_orion = path.startswith("/federation/egress") or path.startswith("/federation/forward")
        src = ORION_LANE if from_orion else "simulador"
        chunks, more = [], True
        while more:
            msg = await receive()
            chunks.append(msg.get("body", b""))
            more = msg.get("more_body", False)
        raw = b"".join(chunks)
        replayed = False

        async def replay():
            nonlocal replayed
            if not replayed:
                replayed = True
                return {"type": "http.request", "body": raw, "more_body": False}
            return await receive()

        qs = scope.get("query_string", b"").decode()
        full = path + (("?" + qs) if qs else "")
        rid = _new_rid()
        kind = inbound_kind(path)
        _emit({"rid": rid, "phase": "req", "from": src, "to": CONNECTOR_ID, "method": scope["method"],
               "path": full, "headers": _clean_headers({k.title(): v for k, v in headers.items()}),
               "body": _parse(raw), "kind": kind,
               "note": "notificação/forwarding do Orion local" if from_orion else ""})
        status, out = {"code": 0}, []

        async def capture(message):
            if message["type"] == "http.response.start":
                status["code"] = message["status"]
            elif message["type"] == "http.response.body":
                out.append(message.get("body", b""))
                if not message.get("more_body", False):
                    _emit({"rid": rid, "phase": "res", "from": CONNECTOR_ID, "to": src, "method": scope["method"],
                           "path": full, "status": status["code"], "headers": {}, "body": _parse(b"".join(out)),
                           "kind": kind})
            await send(message)

        await self.app(scope, replay, capture)


app.add_middleware(TraceMiddleware)
app.add_middleware(
    CORSMiddleware, allow_origins=["*"], allow_methods=["*"],
    allow_headers=["Authorization", "Content-Type", "X-Stage"],
)


def check_token(authorization: Optional[str]):
    if authorization != f"Bearer {SHARED_TOKEN}":
        raise HTTPException(status_code=401, detail="conector não confiável: token de confiança ausente ou inválido")


def orion_headers(service_path: str, extra: Optional[dict] = None) -> dict:
    h = {"Fiware-ServicePath": service_path}
    if os.getenv("FIWARE_SERVICE"):
        h["Fiware-Service"] = os.getenv("FIWARE_SERVICE")
    h.update(extra or {})
    return h


def is_expired(policy: dict) -> bool:
    return now() > datetime.fromisoformat(policy["expiresAt"].replace("Z", "+00:00"))


def filter_entity(entity: dict, allowed: list) -> tuple:
    kept = {k: v for k, v in entity.items() if k in ("id", "type") or k in allowed}
    removed = sorted(k for k in entity if k not in kept)
    return kept, removed


def stamp_provenance(entity: dict, ag: dict) -> dict:
    """Carimba em cada atributo, como metadado NGSI, de onde o dado veio e sob qual acordo.
    É isso que faz a política 'viajar junto' com a cópia federada dentro do Orion consumidor."""
    md = {
        "dsAgreementId": {"type": "Text", "value": ag["agreementId"]},
        "dsProvider": {"type": "Text", "value": ag["providerId"]},
        "dsPurpose": {"type": "Text", "value": ag["policy"]["purpose"]},
        "dsAllowRedistribution": {"type": "Boolean", "value": ag["policy"]["allowRedistribution"]},
        "dsExpiresAt": {"type": "DateTime", "value": ag["policy"]["expiresAt"]},
    }
    out = {"id": entity["id"], "type": entity["type"]}
    for k, v in entity.items():
        if k in ("id", "type") or not isinstance(v, dict):
            continue
        attr = {"type": v.get("type"), "value": v.get("value")}
        attr["metadata"] = {**(v.get("metadata") or {}), **md}
        out[k] = attr
    return out


# ---------------------------------------------------------------------------
# Utilitários (não entram no trace)
# ---------------------------------------------------------------------------

@app.get("/health")
def health():
    return {"status": "ok", "participant": PID, "connectorId": CONNECTOR_ID}


@app.get("/info")
def info():
    return {"participant": PID, "label": ME["label"], "connectorId": CONNECTOR_ID, "orionLane": ORION_LANE,
            "servicePath": SERVICE_PATH, "assetId": OFFER["assetId"]}


@app.get("/trace")
def trace(since: int = 0):
    return [e for e in list(TRACE) if e["seq"] > since]


@app.get("/agreements")
def agreements():
    return {"provided": list(PROVIDED.values()), "consumed": list(CONSUMED.values())}


def _raw_orion(method, path, sp, **kw):
    with httpx.Client(timeout=10.0) as c:
        return c.request(method, f"{ORION_URL}{path}", headers=orion_headers(sp), **kw)


@app.get("/entities")
def entities():
    """Estado do Orion local: entidades próprias, cópias federadas, subscriptions e registrations."""
    try:
        local = _raw_orion("GET", "/v2/entities?limit=100", SERVICE_PATH).json()
        fed = _raw_orion("GET", "/v2/entities?limit=100", "/federado/#").json()
        subs = _raw_orion("GET", "/v2/subscriptions?limit=100", SERVICE_PATH).json()
        regs = []
        for ag in CONSUMED.values():
            if ag.get("registrationId"):
                regs += _raw_orion("GET", "/v2/registrations", federated_path(ag["providerPid"])).json()
        return {"local": local, "federated": fed, "subscriptions": subs, "registrations": regs}
    except (httpx.HTTPError, ValueError) as exc:
        raise HTTPException(status_code=502, detail=f"orion inacessível: {exc}")


@app.post("/reset")
def reset():
    """Limpa acordos, subscriptions/registrations criadas e cópias federadas (para repetir a aula)."""
    global CURRENT_STAGE
    for ag in PROVIDED.values():
        if ag.get("subscriptionId"):
            try:
                _raw_orion("DELETE", f"/v2/subscriptions/{ag['subscriptionId']}", SERVICE_PATH)
            except httpx.HTTPError:
                pass
    for ag in CONSUMED.values():
        sp = federated_path(ag["providerPid"])
        try:
            if ag.get("registrationId"):
                _raw_orion("DELETE", f"/v2/registrations/{ag['registrationId']}", sp)
            for e in _raw_orion("GET", "/v2/entities?limit=100", sp).json():
                _raw_orion("DELETE", f"/v2/entities/{e['id']}?type={e['type']}", sp)
        except (httpx.HTTPError, ValueError):
            pass
    PROVIDED.clear()
    CONSUMED.clear()
    TRACE.clear()
    UPDATE_STEP.update({"push": 0, "pull": 0})
    CURRENT_STAGE = "-"
    return {"status": "reiniciado", "connectorId": CONNECTOR_ID}


# ---------------------------------------------------------------------------
# Etapa 0 -- publicar entidades no Orion local (intra-domínio)
# ---------------------------------------------------------------------------

@app.post("/seed")
def seed(authorization: Optional[str] = Header(None)):
    check_token(authorization)
    created = []
    for key in ("push", "pull"):
        ent = OFFER.get(key)
        if not ent:
            continue
        body = {"id": ent["id"], "type": ent["type"], **ent["attrs"],
                "dateObserved": {"type": "DateTime", "value": ngsi_date(now())}}
        r = call("POST", f"{ORION_URL}/v2/entities", params={"options": "upsert"}, json_body=body,
                 headers=orion_headers(SERVICE_PATH), kind="ngsi",
                 note=f"publica {ent['type']} no Orion local ({SERVICE_PATH})")
        if r.status_code not in (201, 204):
            raise HTTPException(status_code=502, detail=f"orion recusou o seed: {r.status_code} {r.text}")
        created.append(ent["id"])
    return {"status": "seed aplicado", "entities": created}


# ---------------------------------------------------------------------------
# Etapas 1-2 -- catálogo e negociação (control plane, conector <-> conector)
# ---------------------------------------------------------------------------

@app.get("/catalog")
def catalog(authorization: Optional[str] = Header(None)):
    check_token(authorization)
    entities_ = [{"type": OFFER["push"]["type"], "id": OFFER["push"]["id"], "delivery": "push (subscription → /v2/op/notify)"}]
    if OFFER.get("pull"):
        entities_.append({"type": OFFER["pull"]["type"], "id": OFFER["pull"]["id"],
                          "delivery": "pull (registration → /v2/op/query)"})
    return [{
        "assetId": OFFER["assetId"], "connectorId": CONNECTOR_ID, "participant": ME["label"],
        "description": OFFER["description"], "entities": entities_,
        "policy": {**OFFER["policy"], "ttlMinutes": POLICY_TTL_MINUTES,
                   "pullAttrs": (OFFER.get("pull") or {}).get("allowedAttrs", [])},
    }]


class NegotiateRequest(BaseModel):
    assetId: str
    consumerId: str


@app.post("/negotiate")
def negotiate(body: NegotiateRequest, authorization: Optional[str] = Header(None),
              x_connector_id: Optional[str] = Header(None)):
    check_token(authorization)
    if body.assetId != OFFER["assetId"]:
        raise HTTPException(status_code=404, detail="assetId não encontrado no catálogo deste conector")
    if x_connector_id != body.consumerId or body.consumerId not in BY_CONNECTOR:
        raise HTTPException(status_code=403, detail="consumerId não confere com a identidade do conector chamador")
    consumer_pid, consumer = BY_CONNECTOR[body.consumerId]
    issued = now()
    ag = {
        "agreementId": str(uuid.uuid4()),
        "assetId": body.assetId,
        "providerId": CONNECTOR_ID, "providerPid": PID,
        "consumerId": body.consumerId, "consumerPid": consumer_pid,
        "assets": {
            "push": {"id": OFFER["push"]["id"], "type": OFFER["push"]["type"]},
            "pull": ({"id": OFFER["pull"]["id"], "type": OFFER["pull"]["type"], "attrs": OFFER["pull"]["allowedAttrs"]}
                     if OFFER.get("pull") else None),
        },
        "policy": {
            "purpose": OFFER["policy"]["purpose"],
            "allowRedistribution": OFFER["policy"]["allowRedistribution"],
            "allowedAttrs": OFFER["policy"]["allowedAttrs"],
            "expiresAt": ngsi_date(issued + timedelta(minutes=POLICY_TTL_MINUTES)),
        },
        "issuedAt": ngsi_date(issued),
        "status": "active",
    }
    PROVIDED[ag["agreementId"]] = {**ag, "consumerUrl": consumer["publicUrl"]}
    return ag


class ContractRequest(BaseModel):
    providerId: str


@app.post("/contract/request")
def contract_request(body: ContractRequest, authorization: Optional[str] = Header(None)):
    """O conector deste participante descobre o catálogo do provedor e negocia um acordo."""
    check_token(authorization)
    if body.providerId not in BY_CONNECTOR or body.providerId == CONNECTOR_ID:
        raise HTTPException(status_code=404, detail="provedor desconhecido")
    provider_pid, provider = BY_CONNECTOR[body.providerId]
    r = call("GET", f"{provider['publicUrl']}/catalog", kind="control", note="descoberta: lê o catálogo do provedor")
    if r.status_code != 200:
        raise HTTPException(status_code=r.status_code, detail=r.json())
    offer = r.json()[0]
    r = call("POST", f"{provider['publicUrl']}/negotiate", kind="control",
             json_body={"assetId": offer["assetId"], "consumerId": CONNECTOR_ID},
             note=f"negociação: aceita política '{offer['policy']['purpose']}'")
    if r.status_code != 200:
        raise HTTPException(status_code=r.status_code, detail=r.json())
    ag = r.json()
    CONSUMED[ag["agreementId"]] = {**ag, "providerUrl": provider["publicUrl"]}
    return ag


# ---------------------------------------------------------------------------
# Etapa 3 -- estabelecer a federação NGSI (subscription no provedor, registration no consumidor)
# ---------------------------------------------------------------------------

class AgreementRef(BaseModel):
    agreementId: str


@app.post("/federation/start")
def federation_start(body: AgreementRef, authorization: Optional[str] = Header(None)):
    """Lado consumidor: pede ao provedor a subscription (push) e registra o provedor como
    context provider no Orion local (pull)."""
    check_token(authorization)
    ag = CONSUMED.get(body.agreementId)
    if not ag:
        raise HTTPException(status_code=404, detail="acordo não encontrado; negocie antes de federar")
    r = call("POST", f"{ag['providerUrl']}/federation/subscribe", kind="control",
             json_body={"agreementId": ag["agreementId"]},
             note="pede ao provedor que assine o Orion dele em nome deste acordo")
    if r.status_code != 200:
        raise HTTPException(status_code=r.status_code, detail=r.json())
    result = {"subscription": r.json()}
    ag["federated"] = True

    pull = ag["assets"].get("pull")
    if pull:
        reg = {
            "description": f"federacao pull {ag['agreementId'][:8]} de {ag['providerId']}",
            "dataProvided": {"entities": [{"id": pull["id"], "type": pull["type"]}], "attrs": pull["attrs"]},
            "provider": {"http": {"url": f"{PUBLIC_URL}/federation/forward/{ag['agreementId']}/v2"},
                         "supportedForwardingMode": "query"},
        }
        r = call("POST", f"{ORION_URL}/v2/registrations", json_body=reg,
                 headers=orion_headers(federated_path(ag["providerPid"])), kind="ngsi",
                 note="registra o provedor (via este conector) como context provider no Orion local")
        if r.status_code != 201:
            raise HTTPException(status_code=502, detail=f"orion recusou a registration: {r.status_code} {r.text}")
        ag["registrationId"] = r.headers.get("Location", "").rsplit("/", 1)[-1]
        result["registrationId"] = ag["registrationId"]
    return result


@app.post("/federation/subscribe")
def federation_subscribe(body: AgreementRef, authorization: Optional[str] = Header(None),
                         x_connector_id: Optional[str] = Header(None)):
    """Lado provedor: cria no Orion local a subscription cujo destino é o PRÓPRIO conector
    (egress). O Orion nunca recebe o endereço do outro domínio -- é isso que mantém o
    conector no caminho de toda notificação federada."""
    check_token(authorization)
    ag = PROVIDED.get(body.agreementId)
    if not ag or ag["consumerId"] != x_connector_id:
        raise HTTPException(status_code=403, detail="acordo inexistente ou não pertence ao conector chamador")
    push = ag["assets"]["push"]
    sub = {
        "description": f"federacao push {ag['agreementId'][:8]} para {ag['consumerId']}",
        "subject": {"entities": [{"id": push["id"], "type": push["type"]}]},
        "notification": {"http": {"url": f"{PUBLIC_URL}/federation/egress/{ag['agreementId']}"},
                         "attrsFormat": "normalized"},
        "expires": ag["policy"]["expiresAt"],
    }
    r = call("POST", f"{ORION_URL}/v2/subscriptions", json_body=sub, headers=orion_headers(SERVICE_PATH),
             kind="ngsi", note="subscription aponta para o egress do próprio conector (não para o outro Orion)")
    if r.status_code != 201:
        raise HTTPException(status_code=502, detail=f"orion recusou a subscription: {r.status_code} {r.text}")
    ag["subscriptionId"] = r.headers.get("Location", "").rsplit("/", 1)[-1]
    return {"subscriptionId": ag["subscriptionId"], "notifyUrl": sub["notification"]["http"]["url"],
            "expires": sub["expires"]}


# ---------------------------------------------------------------------------
# Fluxo federado PUSH: Orion provedor -> egress -> ingress -> Orion consumidor (/v2/op/notify)
# ---------------------------------------------------------------------------

@app.post("/federation/egress/{agreement_id}")
async def federation_egress(agreement_id: str, request: Request):
    ag = PROVIDED.get(agreement_id)
    if not ag:
        raise HTTPException(status_code=404, detail="notificação sem acordo correspondente")
    if ag["status"] != "active":
        raise HTTPException(status_code=403, detail="saída bloqueada: acordo revogado pelo provedor")
    if is_expired(ag["policy"]):
        raise HTTPException(status_code=403, detail="saída bloqueada: acordo expirado")
    notification = await request.json()
    data, removed = [], set()
    for ent in notification.get("data", []):
        kept, rm = filter_entity(ent, ag["policy"]["allowedAttrs"])
        data.append(kept)
        removed.update(rm)
    note = "saída soberana: " + (f"removidos {sorted(removed)}" if removed else "nenhum atributo removido")
    r = call("POST", f"{ag['consumerUrl']}/federation/ingress/{agreement_id}", kind="fed-push", note=note,
             json_body={"subscriptionId": notification.get("subscriptionId"), "data": data},
             headers={"Ngsiv2-AttrsFormat": "normalized", "X-Agreement-Id": agreement_id})
    if r.status_code >= 300:
        raise HTTPException(status_code=502, detail={"downstream": r.status_code, "body": _parse(r.content)})
    return {"forwardedTo": ag["consumerId"], "removedAttrs": sorted(removed)}


@app.post("/federation/ingress/{agreement_id}")
async def federation_ingress(agreement_id: str, request: Request, authorization: Optional[str] = Header(None),
                             x_connector_id: Optional[str] = Header(None)):
    check_token(authorization)
    ag = CONSUMED.get(agreement_id)
    if not ag or ag["providerId"] != x_connector_id:
        raise HTTPException(status_code=403, detail="entrada recusada: remetente não é o provedor do acordo")
    if is_expired(ag["policy"]):
        raise HTTPException(status_code=403, detail="entrada recusada: acordo expirado")
    notification = await request.json()
    expected = ag["assets"]["push"]["type"]
    if any(e.get("type") != expected for e in notification.get("data", [])):
        raise HTTPException(status_code=403, detail=f"entrada recusada: acordo só cobre entidades {expected}")
    data = [stamp_provenance(e, ag) for e in notification.get("data", [])]
    r = call("POST", f"{ORION_URL}/v2/op/notify", kind="fed-push",
             json_body={"subscriptionId": notification.get("subscriptionId"), "data": data},
             headers=orion_headers(federated_path(ag["providerPid"]), {"Ngsiv2-AttrsFormat": "normalized"}),
             note="Orion local persiste a cópia federada (= /v2/op/update append) com metadados do acordo")
    if r.status_code >= 300:
        raise HTTPException(status_code=502, detail=f"orion recusou /v2/op/notify: {r.status_code} {r.text}")
    return {"persistedIn": federated_path(ag["providerPid"]), "entities": [e["id"] for e in data]}


# ---------------------------------------------------------------------------
# Fluxo federado PULL: Orion consumidor -> forward -> provider -> Orion provedor (/v2/op/query)
# ---------------------------------------------------------------------------

@app.post("/federation/forward/{agreement_id}/v2/op/query")
async def federation_forward(agreement_id: str, request: Request):
    ag = CONSUMED.get(agreement_id)
    if not ag:
        raise HTTPException(status_code=404, detail="registration sem acordo correspondente")
    query = await request.json()
    r = call("POST", f"{ag['providerUrl']}/federation/provider/{agreement_id}/v2/op/query", kind="fed-pull",
             json_body=query, headers={"X-Agreement-Id": agreement_id},
             note="encaminha a consulta do Orion local ao conector do provedor")
    if r.status_code != 200:
        return JSONResponse(status_code=r.status_code, content=_parse(r.content))
    return [stamp_provenance(e, ag) for e in r.json()]


@app.post("/federation/provider/{agreement_id}/v2/op/query")
async def federation_provider(agreement_id: str, request: Request, authorization: Optional[str] = Header(None),
                              x_connector_id: Optional[str] = Header(None)):
    check_token(authorization)
    ag = PROVIDED.get(agreement_id)
    if not ag or ag["consumerId"] != x_connector_id:
        raise HTTPException(status_code=403, detail="consulta recusada: acordo não pertence ao conector chamador")
    if ag["status"] != "active":
        raise HTTPException(status_code=403, detail="consulta recusada: acordo revogado pelo provedor")
    if is_expired(ag["policy"]):
        raise HTTPException(status_code=403, detail="consulta recusada: acordo expirado")
    pull = ag["assets"].get("pull")
    if not pull:
        raise HTTPException(status_code=404, detail="acordo não inclui entrega pull")
    query = await request.json()
    asked = query.get("attrs") or pull["attrs"]
    attrs = [a for a in asked if a in pull["attrs"]]
    r = call("POST", f"{ORION_URL}/v2/op/query", kind="fed-pull",
             json_body={"entities": [{"id": pull["id"], "type": pull["type"]}], "attrs": attrs},
             headers=orion_headers(SERVICE_PATH), note="consulta restrita à entidade e atributos do acordo")
    if r.status_code != 200:
        raise HTTPException(status_code=502, detail=f"orion: {r.status_code} {r.text}")
    return [filter_entity(e, pull["attrs"])[0] for e in r.json()]


# ---------------------------------------------------------------------------
# Ações do simulador: atualizar contexto, consultar, usar, revogar
# ---------------------------------------------------------------------------

class UpdateRequest(BaseModel):
    target: str = "push"  # push | pull


@app.post("/simulate/update")
def simulate_update(body: UpdateRequest, authorization: Optional[str] = Header(None)):
    """Simula o sistema interno do participante (MES/ERP/WMS) atualizando o Orion local."""
    check_token(authorization)
    ent = OFFER.get(body.target)
    steps = ME.get("updates" if body.target == "push" else "pullUpdates") or []
    if not ent or not steps:
        raise HTTPException(status_code=404, detail="nada para atualizar neste participante")
    patch = dict(steps[UPDATE_STEP[body.target] % len(steps)])
    UPDATE_STEP[body.target] += 1
    patch["dateObserved"] = {"type": "DateTime", "value": ngsi_date(now())}
    origin = "MES/ERP" if body.target == "push" else "WMS"
    r = call("PATCH", f"{ORION_URL}/v2/entities/{ent['id']}/attrs", params={"type": ent["type"]},
             json_body=patch, headers=orion_headers(SERVICE_PATH), kind="ngsi",
             note=f"{origin} interno atualiza {ent['type']} no Orion local")
    if r.status_code != 204:
        raise HTTPException(status_code=502, detail=f"orion: {r.status_code} {r.text}")
    return {"updated": ent["id"], "attrs": {k: v["value"] for k, v in patch.items()}}


class QueryRequest(BaseModel):
    providerId: str


@app.post("/app/query")
def app_query(body: QueryRequest, authorization: Optional[str] = Header(None)):
    """Simula uma aplicação da montadora (ex.: planejamento) consultando SÓ o seu Orion.
    A entidade não existe localmente: o Orion resolve pela registration (forwarding)."""
    check_token(authorization)
    ag = next((a for a in CONSUMED.values() if a["providerId"] == body.providerId and a["assets"].get("pull")), None)
    if not ag:
        raise HTTPException(status_code=404, detail="nenhum acordo pull com esse provedor")
    pull = ag["assets"]["pull"]
    r = call("GET", f"{ORION_URL}/v2/entities/{pull['id']}", params={"type": pull["type"]},
             headers=orion_headers(federated_path(ag["providerPid"])), kind="ngsi",
             note="app local consulta o próprio Orion; entidade registrada → Orion faz forwarding")
    return JSONResponse(status_code=r.status_code, content=_parse(r.content))


class UseRequest(BaseModel):
    entityId: str
    action: str                   # visualizar | redistribuir
    targetConnectorId: Optional[str] = None


@app.post("/use")
def use(body: UseRequest, authorization: Optional[str] = Header(None)):
    """Soberania depois da federação: a cópia está no Orion local, mas o uso é decidido
    pelo acordo cujo id viaja como metadado em cada atributo."""
    check_token(authorization)
    r = call("GET", f"{ORION_URL}/v2/entities", params={"id": body.entityId},
             headers=orion_headers("/federado/#"), kind="ngsi",
             note="lê a cópia federada e os metadados dsAgreementId/dsAllowRedistribution")
    found = r.json() if r.status_code == 200 else []
    if not found:
        raise HTTPException(status_code=404, detail="entidade federada não encontrada no Orion local")
    attr = next(v for k, v in found[0].items() if isinstance(v, dict) and "dsAgreementId" in (v.get("metadata") or {}))
    ag = CONSUMED.get(attr["metadata"]["dsAgreementId"]["value"])
    if not ag:
        raise HTTPException(status_code=403, detail="uso bloqueado: cópia sem acordo válido neste conector")
    if is_expired(ag["policy"]):
        raise HTTPException(status_code=403, detail="uso bloqueado: acordo expirado")
    if body.action == "redistribuir" and not ag["policy"]["allowRedistribution"]:
        raise HTTPException(status_code=403, detail=(
            f"uso bloqueado: o acordo {ag['agreementId'][:8]} com {ag['providerId']} proíbe redistribuição"
            + (f" (destino pretendido: {body.targetConnectorId})" if body.targetConnectorId else "")))
    return {"status": "uso permitido", "action": body.action, "entityId": body.entityId,
            "agreementId": ag["agreementId"], "purpose": ag["policy"]["purpose"]}


class RevokeRequest(BaseModel):
    consumerId: str


@app.post("/federation/revoke")
def federation_revoke(body: RevokeRequest, authorization: Optional[str] = Header(None)):
    """Lado provedor: revoga o acordo. A subscription continua no Orion de propósito,
    para mostrar o conector barrando a próxima notificação no egress."""
    check_token(authorization)
    revoked = []
    for ag in PROVIDED.values():
        if ag["consumerId"] == body.consumerId and ag["status"] == "active":
            ag["status"] = "revoked"
            revoked.append(ag["agreementId"])
    if not revoked:
        raise HTTPException(status_code=404, detail="nenhum acordo ativo com esse consumidor")
    return {"revoked": revoked}
