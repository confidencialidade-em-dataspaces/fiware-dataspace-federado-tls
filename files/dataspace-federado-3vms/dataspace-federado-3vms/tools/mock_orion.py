"""
Orion NGSI-v2 *simulado*, em memória -- só para testar/rodar a demo sem Docker.

Implementa o subconjunto que a demo federada usa, imitando o comportamento do Orion:
  POST   /v2/entities[?options=upsert]   201 (cria) / 204 (upsert de existente) / 422
  GET    /v2/entities                     ?id=  (Fiware-ServicePath com /# recursivo)
  GET    /v2/entities/{id}                local ou via registration (forwarding POST {cpr}/op/query)
  PATCH  /v2/entities/{id}/attrs          204 e dispara notificações
  DELETE /v2/entities/{id}
  POST   /v2/subscriptions                201 + Location
  GET    /v2/subscriptions / DELETE /v2/subscriptions/{id}
  POST   /v2/registrations                201 + Location
  GET    /v2/registrations / DELETE /v2/registrations/{id}
  POST   /v2/op/notify                    200 (= /v2/op/update append) e dispara notificações
  POST   /v2/op/query                     200

Notificações são enviadas depois da resposta (como o Orion real), com os cabeçalhos
Fiware-ServicePath, Ngsiv2-AttrsFormat e Fiware-Correlator.

Uso:  python tools/mock_orion.py 1026
NÃO substitui o Orion real; serve para a aula rodar em qualquer notebook.
"""

import sys
import uuid
from datetime import datetime, timezone
from typing import Optional

import httpx
import uvicorn
from fastapi import BackgroundTasks, FastAPI, Header, Request, Response
from fastapi.responses import JSONResponse

app = FastAPI(title="mock-orion")
ENTITIES: dict = {}       # (servicePath, id) -> entity normalizado
SUBS: dict = {}           # id -> {"sp":..., "body":..., "timesSent":..., "failsCounter":...}
REGS: dict = {}           # id -> {"sp":..., "body":...}


def _sp(h: Optional[str]) -> str:
    return (h or "/").strip() or "/"


def _sp_match(query_sp: str, entity_sp: str) -> bool:
    if query_sp.endswith("/#"):
        base = query_sp[:-2] or "/"
        return entity_sp == base or entity_sp.startswith(base.rstrip("/") + "/")
    return query_sp == entity_sp


def _oid() -> str:
    return uuid.uuid4().hex[:24]


def _not_found():
    return JSONResponse(status_code=404, content={
        "error": "NotFound", "description": "The requested entity has not been found. Check type and id"})


def _notify(sp: str, entity: dict, changed: set, background: BackgroundTasks, correlator: str):
    now = datetime.now(timezone.utc)
    for sid, s in SUBS.items():
        b = s["body"]
        if not _sp_match(s["sp"], sp):
            continue
        exp = b.get("expires")
        if exp and datetime.fromisoformat(exp.replace("Z", "+00:00")) < now:
            continue
        if not any(e.get("id") == entity["id"] and e.get("type", entity["type"]) == entity["type"]
                   for e in b["subject"]["entities"]):
            continue
        cond = (b["subject"].get("condition") or {}).get("attrs") or []
        if cond and not (set(cond) & changed):
            continue
        attrs = b["notification"].get("attrs") or []
        data = {k: v for k, v in entity.items() if k in ("id", "type") or not attrs or k in attrs}
        url = b["notification"]["http"]["url"]
        payload = {"subscriptionId": sid, "data": [data]}
        headers = {"Content-Type": "application/json", "Fiware-ServicePath": sp,
                   "Ngsiv2-AttrsFormat": b["notification"].get("attrsFormat", "normalized"),
                   "Fiware-Correlator": correlator}
        background.add_task(_send, sid, url, payload, headers)


def _send(sid, url, payload, headers):
    s = SUBS.get(sid)
    try:
        r = httpx.post(url, json=payload, headers=headers, timeout=15.0)
        ok = r.status_code < 300
    except httpx.HTTPError:
        ok = False
    if s:
        s["timesSent"] += 1
        s["failsCounter"] = 0 if ok else s["failsCounter"] + 1
        s["last"] = "success" if ok else "failure"


def _upsert(sp: str, ent: dict) -> tuple:
    key = (sp, ent["id"])
    existed = key in ENTITIES
    cur = ENTITIES.setdefault(key, {"id": ent["id"], "type": ent.get("type", "Thing")})
    changed = set()
    for k, v in ent.items():
        if k in ("id", "type"):
            continue
        attr = {"type": v.get("type", "Text"), "value": v.get("value"), "metadata": v.get("metadata", {})}
        cur[k] = attr
        changed.add(k)
    return existed, cur, changed


@app.get("/version")
def version():
    return {"orion": {"version": "mock-for-dataspace-demo"}}


@app.post("/v2/entities")
async def create_entity(request: Request, background: BackgroundTasks, options: str = "",
                        fiware_servicepath: Optional[str] = Header(None),
                        fiware_correlator: Optional[str] = Header(None)):
    sp, ent = _sp(fiware_servicepath), await request.json()
    if (sp, ent["id"]) in ENTITIES and "upsert" not in options:
        return JSONResponse(status_code=422, content={"error": "Unprocessable", "description": "Already Exists"})
    existed, cur, changed = _upsert(sp, ent)
    _notify(sp, cur, changed, background, fiware_correlator or str(uuid.uuid4()))
    return Response(status_code=204 if existed else 201,
                    headers={} if existed else {"Location": f"/v2/entities/{ent['id']}?type={cur['type']}"})


@app.get("/v2/entities")
def list_entities(id: str = "", type: str = "", limit: int = 20,
                  fiware_servicepath: Optional[str] = Header(None)):
    sp = _sp(fiware_servicepath)
    out = [e for (esp, eid), e in ENTITIES.items() if _sp_match(sp, esp)
           and (not id or eid in id.split(",")) and (not type or e["type"] == type)]
    return out[:limit]


@app.get("/v2/entities/{eid}")
def get_entity(eid: str, type: str = "", fiware_servicepath: Optional[str] = Header(None)):
    sp = _sp(fiware_servicepath)
    for (esp, i), e in ENTITIES.items():
        if i == eid and _sp_match(sp, esp) and (not type or e["type"] == type):
            return e
    # forwarding para context provider registrado
    for r in REGS.values():
        dp = r["body"]["dataProvided"]
        if r["sp"] == sp and any(x.get("id") == eid for x in dp["entities"]):
            ents = [x for x in dp["entities"] if x.get("id") == eid]
            url = r["body"]["provider"]["http"]["url"].rstrip("/") + "/op/query"
            try:
                resp = httpx.post(url, json={"entities": ents, "attrs": dp.get("attrs", [])},
                                  headers={"Fiware-ServicePath": sp}, timeout=15.0)
            except httpx.HTTPError:
                return _not_found()
            if resp.status_code == 200 and resp.json():
                return resp.json()[0]
            return _not_found()
    return _not_found()


@app.patch("/v2/entities/{eid}/attrs")
async def patch_attrs(eid: str, request: Request, background: BackgroundTasks, type: str = "",
                      fiware_servicepath: Optional[str] = Header(None),
                      fiware_correlator: Optional[str] = Header(None)):
    sp = _sp(fiware_servicepath)
    if (sp, eid) not in ENTITIES:
        return _not_found()
    body = await request.json()
    _, cur, changed = _upsert(sp, {"id": eid, "type": ENTITIES[(sp, eid)]["type"], **body})
    _notify(sp, cur, changed, background, fiware_correlator or str(uuid.uuid4()))
    return Response(status_code=204)


@app.delete("/v2/entities/{eid}")
def delete_entity(eid: str, fiware_servicepath: Optional[str] = Header(None)):
    if ENTITIES.pop((_sp(fiware_servicepath), eid), None) is None:
        return _not_found()
    return Response(status_code=204)


@app.post("/v2/subscriptions")
async def create_sub(request: Request, fiware_servicepath: Optional[str] = Header(None)):
    sid = _oid()
    SUBS[sid] = {"sp": _sp(fiware_servicepath), "body": await request.json(), "timesSent": 0, "failsCounter": 0}
    return Response(status_code=201, headers={"Location": f"/v2/subscriptions/{sid}"})


@app.get("/v2/subscriptions")
def list_subs(limit: int = 20, fiware_servicepath: Optional[str] = Header(None)):
    sp = _sp(fiware_servicepath)
    out = []
    for sid, s in SUBS.items():
        if s["sp"] != sp:
            continue
        b = s["body"]
        out.append({"id": sid, "description": b.get("description"), "subject": b["subject"],
                    "notification": {**b["notification"], "timesSent": s["timesSent"],
                                     "failsCounter": s["failsCounter"], "lastNotification": s.get("last")},
                    "expires": b.get("expires"), "status": "active"})
    return out[:limit]


@app.delete("/v2/subscriptions/{sid}")
def delete_sub(sid: str):
    SUBS.pop(sid, None)
    return Response(status_code=204)


@app.post("/v2/registrations")
async def create_reg(request: Request, fiware_servicepath: Optional[str] = Header(None)):
    rid = _oid()
    REGS[rid] = {"sp": _sp(fiware_servicepath), "body": await request.json()}
    return Response(status_code=201, headers={"Location": f"/v2/registrations/{rid}"})


@app.get("/v2/registrations")
def list_regs(fiware_servicepath: Optional[str] = Header(None)):
    sp = _sp(fiware_servicepath)
    return [{"id": rid, **r["body"], "status": "active"} for rid, r in REGS.items() if r["sp"] == sp]


@app.delete("/v2/registrations/{rid}")
def delete_reg(rid: str):
    REGS.pop(rid, None)
    return Response(status_code=204)


@app.post("/v2/op/notify")
async def op_notify(request: Request, background: BackgroundTasks,
                    fiware_servicepath: Optional[str] = Header(None),
                    fiware_correlator: Optional[str] = Header(None)):
    sp, body = _sp(fiware_servicepath), await request.json()
    for ent in body.get("data", []):
        _, cur, changed = _upsert(sp, ent)
        _notify(sp, cur, changed, background, fiware_correlator or str(uuid.uuid4()))
    return Response(status_code=200)


@app.post("/v2/op/query")
async def op_query(request: Request, fiware_servicepath: Optional[str] = Header(None)):
    sp, body = _sp(fiware_servicepath), await request.json()
    attrs = body.get("attrs") or []
    out = []
    for sel in body.get("entities", []):
        for (esp, eid), e in ENTITIES.items():
            if _sp_match(sp, esp) and eid == sel.get("id") and e["type"] == sel.get("type", e["type"]):
                out.append({k: v for k, v in e.items() if k in ("id", "type") or not attrs or k in attrs})
    return out


if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=int(sys.argv[1]) if len(sys.argv) > 1 else 1026, log_level="warning")
