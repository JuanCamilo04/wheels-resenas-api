"""
Wheels Alpes - Entrega 3
API REST (FastAPI + PyMongo) que conecta la aplicacion APEX con MongoDB.
Cubre RF1-RF9 (resenas y calificaciones) y RFC1-RFC3 / RFA1-RFA2 (consultas y tableros).

Variables de entorno:
  MONGODB_URI  cadena de conexion de Atlas (obligatoria en produccion)
  MONGODB_DB   nombre de la base (por defecto WheelsAlpes)
  API_KEY      (opcional) si se define, cada peticion debe enviar el header X-API-Key
"""
import os
from datetime import datetime, timedelta, timezone
from typing import Optional

from bson import ObjectId
from bson.errors import InvalidId
from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from pymongo import MongoClient
from pymongo.errors import DuplicateKeyError, WriteError

PUBLICAS = ["PUBLICADA", "DESTACADA"]  # estados visibles en el perfil publico

_db = None


def get_db():
    """Conexion perezosa; en las pruebas se reemplaza main._db por una base simulada."""
    global _db
    if _db is None:
        uri = os.environ.get("MONGODB_URI", "mongodb://localhost:27017")
        _db = MongoClient(uri, serverSelectionTimeoutMS=8000)[os.environ.get("MONGODB_DB", "WheelsAlpes")]
    return _db


def check_key(x_api_key: Optional[str] = Header(default=None)):
    key = os.environ.get("API_KEY")
    if key and x_api_key != key:
        raise HTTPException(status_code=401, detail="API key invalida.")


app = FastAPI(title="Wheels Alpes - API de resenas", version="1.0", dependencies=[Depends(check_key)])


@app.exception_handler(RequestValidationError)
async def validation_handler(request: Request, exc: RequestValidationError):
    e = exc.errors()[0]
    campo = ".".join(str(x) for x in e.get("loc", []) if x not in ("body", "query", "path"))
    return JSONResponse(status_code=422, content={"detail": f"Dato invalido en '{campo}': {e.get('msg')}"})


@app.exception_handler(WriteError)
async def write_error_handler(request: Request, exc: WriteError):
    # Error del validador $jsonSchema de MongoDB (code 121) u otro error de escritura
    return JSONResponse(status_code=422, content={"detail": f"MongoDB rechazo el documento: {exc}"})


# Utilidades
def ahora() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def fecha_txt(d) -> Optional[str]:
    return d.strftime("%Y-%m-%d") if d else None


def a_oid(texto: str) -> ObjectId:
    try:
        return ObjectId(texto)
    except (InvalidId, TypeError):
        raise HTTPException(status_code=404, detail="La resena no existe.")


def parse_dia(texto: Optional[str], nombre: str) -> Optional[datetime]:
    if not texto:
        return None
    try:
        return datetime.strptime(texto[:10], "%Y-%m-%d")
    except ValueError:
        raise HTTPException(status_code=422, detail=f"'{nombre}' debe tener formato YYYY-MM-DD.")


def rango(campo: str, desde: Optional[str], hasta: Optional[str]) -> dict:
    """Filtro de fechas inclusivo para ambos extremos."""
    d, h = parse_dia(desde, "desde"), parse_dia(hasta, "hasta")
    if d and h and h < d:
        raise HTTPException(status_code=422, detail="'hasta' no puede ser anterior a 'desde'.")
    cond = {}
    if d:
        cond["$gte"] = d
    if h:
        cond["$lt"] = h + timedelta(days=1)
    return {campo: cond} if cond else {}


def redondea(x, n=2):
    return round(x, n) if x is not None else None


def resena_publica(r: dict) -> dict:
    resp = r.get("respuesta")
    return {
        "id": str(r["_id"]),
        "fecha_creacion": fecha_txt(r.get("fecha_creacion")),
        "calificacion": r.get("calificacion"),
        "comentario": r.get("comentario"),
        "pasajero_nombre": r["pasajero"]["nombre"],
        "votos_utiles": r.get("votos_utiles", 0),
        "destacada": "SI" if r.get("estado") == "DESTACADA" else "NO",
        "respuesta_texto": resp["texto"] if resp else None,
        "respuesta_fecha": fecha_txt(resp.get("fecha")) if resp else None,
    }


def resena_propia(r: dict) -> dict:
    resp = r.get("respuesta")
    elim = r.get("eliminacion")
    return {
        "id": str(r["_id"]),
        "id_viaje": r.get("id_viaje"),
        "fecha_creacion": fecha_txt(r.get("fecha_creacion")),
        "estado": r.get("estado"),
        "calificacion": r.get("calificacion"),
        "comentario": r.get("comentario"),
        "conductor_nombre": r["conductor"]["nombre"],
        "pasajero_nombre": r["pasajero"]["nombre"],
        "tiene_respuesta": "SI" if resp else "NO",
        "respuesta_texto": resp["texto"] if resp else None,
        "fecha_eliminacion": fecha_txt(elim.get("fecha")) if elim else None,
        "eliminada_por": elim.get("eliminada_por") if elim else None,
    }


def paginar(coleccion, filtro, orden, pagina, tam):
    total = coleccion.count_documents(filtro)
    docs = list(coleccion.find(filtro).sort(orden).skip((pagina - 1) * tam).limit(tam))
    paginas = max(1, -(-total // tam))
    return docs, {"total": total, "pagina": pagina, "tam": tam, "paginas": paginas}


# Modelos de entrada
class ResenaIn(BaseModel):
    id_viaje: int
    documento_pasajero: str = Field(min_length=1)
    calificacion: int = Field(ge=1, le=5)
    comentario: str = Field(min_length=1, max_length=1000)


class ResenaEdit(BaseModel):
    documento_pasajero: str = Field(min_length=1)
    calificacion: int = Field(ge=1, le=5)
    comentario: str = Field(min_length=1, max_length=1000)


class CalificacionIn(BaseModel):
    id_viaje: int
    documento_conductor: str = Field(min_length=1)
    documento_pasajero: str = Field(min_length=1)
    puntuacion: int = Field(ge=1, le=5)
    comentario: Optional[str] = Field(default=None, max_length=300)


class RespuestaIn(BaseModel):
    documento_conductor: str = Field(min_length=1)
    texto: str = Field(min_length=1, max_length=1000)


@app.get("/health")
def health():
    get_db().command("ping")
    return {"status": "ok"}


# RF4 - Consultar resenas de un conductor (publico)
@app.get("/conductores/{doc}/resenas")
def resenas_de_conductor(doc: str, orden: str = Query("fecha", pattern="^(fecha|utilidad)$"),
                         pagina: int = Query(1, ge=1), tam: int = Query(10, ge=1, le=50)):
    db = get_db()
    filtro = {"conductor.documento_identidad": doc, "estado": {"$in": PUBLICAS}}
    sort = [("fecha_creacion", -1)] if orden == "fecha" else [("votos_utiles", -1), ("fecha_creacion", -1)]
    docs, meta = paginar(db.resenas, filtro, sort, pagina, tam)
    resumen = list(db.resenas.aggregate([
        {"$match": filtro},
        {"$group": {"_id": None, "promedio": {"$avg": "$calificacion"}, "total": {"$sum": 1}}},
    ]))
    nombre = None
    primera = db.resenas.find_one({"conductor.documento_identidad": doc}, {"conductor.nombre": 1})
    if primera:
        nombre = primera["conductor"]["nombre"]
    meta["conductor_nombre"] = nombre
    meta["promedio"] = redondea(resumen[0]["promedio"]) if resumen else None
    meta["total_resenas"] = resumen[0]["total"] if resumen else 0
    meta["items"] = [resena_publica(r) for r in docs]
    return meta


# RF1 - Crear resena (pasajero -> conductor)
@app.get("/pasajeros/{doc}/recorridos-resenables")
def recorridos_resenables(doc: str):
    db = get_db()
    ya = set(db.resenas.distinct("id_viaje", {"pasajero.documento_identidad": doc}))
    items = []
    for r in db.recorridos.find({"pasajeros.documento_identidad": doc}).sort("fecha", -1):
        if r["id_viaje"] in ya:
            continue
        items.append({
            "id_viaje": r["id_viaje"], "fecha": fecha_txt(r["fecha"]),
            "conductor_nombre": r["conductor"]["nombre"], "zona_origen": r["zona_origen"],
            "etiqueta": f'Viaje {r["id_viaje"]} - {fecha_txt(r["fecha"])} - {r["conductor"]["nombre"]} ({r["zona_origen"]})',
        })
    return {"items": items}


@app.post("/resenas", status_code=201)
def crear_resena(body: ResenaIn):
    db = get_db()
    rec = db.recorridos.find_one({"id_viaje": body.id_viaje})
    if not rec:
        raise HTTPException(404, "No existe un recorrido completado con ese id de viaje.")
    pas = next((p for p in rec["pasajeros"] if p["documento_identidad"] == body.documento_pasajero), None)
    if not pas:
        raise HTTPException(403, "Solo puedes reseñar recorridos completados en los que participaste.")
    if db.resenas.find_one({"id_viaje": body.id_viaje, "pasajero.documento_identidad": body.documento_pasajero}):
        raise HTTPException(409, "Ya reseñaste este recorrido.")
    comentario = body.comentario.strip()
    if not comentario:
        raise HTTPException(422, "El comentario no puede estar vacio.")
    doc = {
        "id_viaje": body.id_viaje,
        "conductor": {
            "documento_identidad": rec["conductor"]["documento_identidad"],
            "nombre": rec["conductor"]["nombre"],
            "universidad": rec["conductor"]["universidad"],
            "zona_origen": rec["zona_origen"],
        },
        "pasajero": {"documento_identidad": pas["documento_identidad"], "nombre": pas["nombre"]},
        "calificacion": body.calificacion,
        "comentario": comentario,
        "fecha_creacion": ahora(),
        "estado": "PUBLICADA",
        "votos_utiles": 0,
    }
    try:
        res = db.resenas.insert_one(doc)
    except DuplicateKeyError:
        raise HTTPException(409, "Ya reseñaste este recorrido.")
    return {"id": str(res.inserted_id), "mensaje": "Reseña creada."}


# RF2 / RF3 - Editar y eliminar resena (pasajero)
def _resena_o_404(db, rid: str) -> dict:
    r = db.resenas.find_one({"_id": a_oid(rid)})
    if not r:
        raise HTTPException(404, "La resena no existe.")
    return r


@app.put("/resenas/{rid}")
def editar_resena(rid: str, body: ResenaEdit):
    db = get_db()
    r = _resena_o_404(db, rid)
    if r["pasajero"]["documento_identidad"] != body.documento_pasajero:
        raise HTTPException(403, "Solo el autor puede editar su reseña.")
    if r["estado"] == "ELIMINADA":
        raise HTTPException(409, "No se puede editar: la reseña fue eliminada.")
    comentario = body.comentario.strip()
    if not comentario:
        raise HTTPException(422, "El comentario no puede estar vacio.")
    db.resenas.update_one({"_id": r["_id"]}, {"$set": {
        "calificacion": body.calificacion, "comentario": comentario, "fecha_edicion": ahora()}})
    return {"mensaje": "Reseña actualizada."}


@app.delete("/resenas/{rid}/pasajero")
def eliminar_resena_pasajero(rid: str, documento_pasajero: str = Query(..., min_length=1)):
    db = get_db()
    r = _resena_o_404(db, rid)
    if r["pasajero"]["documento_identidad"] != documento_pasajero:
        raise HTTPException(403, "Solo el autor puede eliminar su reseña.")
    if r["estado"] == "ELIMINADA":
        raise HTTPException(409, "La reseña ya estaba eliminada.")
    db.resenas.update_one({"_id": r["_id"]}, {"$set": {
        "estado": "ELIMINADA", "eliminacion": {"fecha": ahora(), "eliminada_por": "PASAJERO"}}})
    return {"mensaje": "Reseña eliminada."}


# RF5 - Historial de resenas propias (pasajero)
@app.get("/pasajeros/{doc}/resenas")
def historial_pasajero(doc: str):
    db = get_db()
    docs = db.resenas.find({"pasajero.documento_identidad": doc}).sort("fecha_creacion", -1)
    return {"items": [resena_propia(r) for r in docs]}


# RF6 - Calificar pasajero (conductor)
@app.get("/conductores/{doc}/calificables")
def calificables(doc: str):
    db = get_db()
    ya = {(c["id_viaje"], c["pasajero"]["documento_identidad"])
          for c in db.calificaciones.find({"conductor.documento_identidad": doc})}
    items = []
    for r in db.recorridos.find({"conductor.documento_identidad": doc}).sort("fecha", -1):
        for p in r["pasajeros"]:
            if (r["id_viaje"], p["documento_identidad"]) in ya:
                continue
            items.append({
                "id_viaje": r["id_viaje"], "fecha": fecha_txt(r["fecha"]),
                "documento_pasajero": p["documento_identidad"], "pasajero_nombre": p["nombre"],
                "valor": f'{r["id_viaje"]}|{p["documento_identidad"]}',
                "etiqueta": f'Viaje {r["id_viaje"]} - {fecha_txt(r["fecha"])} - {p["nombre"]}',
            })
    return {"items": items}


@app.post("/calificaciones", status_code=201)
def calificar_pasajero(body: CalificacionIn):
    db = get_db()
    rec = db.recorridos.find_one({"id_viaje": body.id_viaje})
    if not rec:
        raise HTTPException(404, "No existe un recorrido completado con ese id de viaje.")
    if rec["conductor"]["documento_identidad"] != body.documento_conductor:
        raise HTTPException(403, "Solo el conductor de ese recorrido puede calificar a sus pasajeros.")
    pas = next((p for p in rec["pasajeros"] if p["documento_identidad"] == body.documento_pasajero), None)
    if not pas:
        raise HTTPException(403, "Ese pasajero no participo en el recorrido.")
    if db.calificaciones.find_one({"id_viaje": body.id_viaje, "pasajero.documento_identidad": body.documento_pasajero}):
        raise HTTPException(409, "Ya calificaste a este pasajero en este recorrido.")
    doc = {
        "id_viaje": body.id_viaje,
        "conductor": {"documento_identidad": rec["conductor"]["documento_identidad"], "nombre": rec["conductor"]["nombre"]},
        "pasajero": {"documento_identidad": pas["documento_identidad"], "nombre": pas["nombre"]},
        "puntuacion": body.puntuacion,
        "fecha_creacion": ahora(),
    }
    if body.comentario and body.comentario.strip():
        doc["comentario"] = body.comentario.strip()
    try:
        res = db.calificaciones.insert_one(doc)
    except DuplicateKeyError:
        raise HTTPException(409, "Ya calificaste a este pasajero en este recorrido.")
    return {"id": str(res.inserted_id), "mensaje": "Calificación registrada."}


@app.get("/pasajeros/{doc}/calificaciones")
def calificaciones_de_pasajero(doc: str, pagina: int = Query(1, ge=1), tam: int = Query(10, ge=1, le=50)):
    """Perfil publico del pasajero: calificaciones recibidas de los conductores."""
    db = get_db()
    filtro = {"pasajero.documento_identidad": doc}
    docs, meta = paginar(db.calificaciones, filtro, [("fecha_creacion", -1)], pagina, tam)
    resumen = list(db.calificaciones.aggregate([
        {"$match": filtro}, {"$group": {"_id": None, "promedio": {"$avg": "$puntuacion"}, "total": {"$sum": 1}}}]))
    meta["promedio"] = redondea(resumen[0]["promedio"]) if resumen else None
    meta["total_calificaciones"] = resumen[0]["total"] if resumen else 0
    meta["items"] = [{
        "fecha_creacion": fecha_txt(c["fecha_creacion"]), "puntuacion": c["puntuacion"],
        "comentario": c.get("comentario"), "conductor_nombre": c["conductor"]["nombre"],
    } for c in docs]
    return meta


# RF7 - Responder resena (conductor)
@app.put("/resenas/{rid}/respuesta")
def responder_resena(rid: str, body: RespuestaIn):
    db = get_db()
    r = _resena_o_404(db, rid)
    if r["conductor"]["documento_identidad"] != body.documento_conductor:
        raise HTTPException(403, "Solo el conductor reseñado puede responder esta reseña.")
    if r["estado"] == "ELIMINADA":
        raise HTTPException(409, "No se puede responder una reseña eliminada.")
    texto = body.texto.strip()
    if not texto:
        raise HTTPException(422, "La respuesta no puede estar vacia.")
    if r.get("respuesta"):
        cambios = {"respuesta.texto": texto, "respuesta.fecha_edicion": ahora()}
    else:
        cambios = {"respuesta": {"texto": texto, "fecha": ahora()}}
    db.resenas.update_one({"_id": r["_id"]}, {"$set": cambios})
    return {"mensaje": "Respuesta guardada."}


# RF8 - Eliminar resena (conductor)
@app.delete("/resenas/{rid}/conductor")
def eliminar_resena_conductor(rid: str, documento_conductor: str = Query(..., min_length=1)):
    db = get_db()
    r = _resena_o_404(db, rid)
    if r["conductor"]["documento_identidad"] != documento_conductor:
        raise HTTPException(403, "Solo el conductor reseñado puede eliminar reseñas de su perfil.")
    if r["estado"] == "ELIMINADA":
        raise HTTPException(409, "La reseña ya estaba eliminada.")
    db.resenas.update_one({"_id": r["_id"]}, {"$set": {
        "estado": "ELIMINADA", "eliminacion": {"fecha": ahora(), "eliminada_por": "CONDUCTOR"}}})
    return {"mensaje": "Reseña eliminada."}


# RF9 - Historial de resenas recibidas (conductor)
@app.get("/conductores/{doc}/resenas-recibidas")
def resenas_recibidas(doc: str, orden: str = Query("fecha", pattern="^(fecha|calificacion)$"),
                      pagina: int = Query(1, ge=1), tam: int = Query(10, ge=1, le=50)):
    db = get_db()
    filtro = {"conductor.documento_identidad": doc}
    sort = [("fecha_creacion", -1)] if orden == "fecha" else [("calificacion", -1), ("fecha_creacion", -1)]
    docs, meta = paginar(db.resenas, filtro, sort, pagina, tam)
    meta["items"] = [resena_propia(r) for r in docs]
    return meta


# RFC1 - Top 10 conductores por calificacion promedio en un periodo
@app.get("/rfc1")
def rfc1(desde: Optional[str] = None, hasta: Optional[str] = None, zona: Optional[str] = None):
    db = get_db()
    match = {"estado": {"$in": PUBLICAS}}
    match.update(rango("fecha_creacion", desde, hasta))
    if zona:
        match["conductor.zona_origen"] = zona
    top = list(db.resenas.aggregate([
        {"$match": match},
        {"$group": {"_id": "$conductor.documento_identidad",
                    "nombre": {"$first": "$conductor.nombre"},
                    "universidad": {"$first": "$conductor.universidad"},
                    "promedio": {"$avg": "$calificacion"},
                    "total_resenas": {"$sum": 1}}},
        {"$sort": {"promedio": -1, "total_resenas": -1, "_id": 1}},
        {"$limit": 10},
    ]))
    ids = [t["_id"] for t in top]
    mrec = {"conductor.documento_identidad": {"$in": ids}}
    mrec.update(rango("fecha", desde, hasta))
    if zona:
        mrec["zona_origen"] = zona
    viajes = {v["_id"]: v["n"] for v in db.recorridos.aggregate([
        {"$match": mrec}, {"$group": {"_id": "$conductor.documento_identidad", "n": {"$sum": 1}}}])}
    return {"items": [{
        "posicion": i + 1, "documento": t["_id"], "nombre": t["nombre"], "universidad": t["universidad"],
        "promedio": redondea(t["promedio"]), "total_resenas": t["total_resenas"],
        "viajes_completados": viajes.get(t["_id"], 0),
    } for i, t in enumerate(top)]}


# RFC2 - Evolucion mensual de la reputacion de un conductor en un anio
MESES = ["Ene", "Feb", "Mar", "Abr", "May", "Jun", "Jul", "Ago", "Sep", "Oct", "Nov", "Dic"]


@app.get("/rfc2")
def rfc2(doc: str = Query(..., min_length=1), anio: int = Query(..., ge=2000, le=2100)):
    db = get_db()
    match = {"conductor.documento_identidad": doc, "estado": {"$in": PUBLICAS},
             "fecha_creacion": {"$gte": datetime(anio, 1, 1), "$lt": datetime(anio + 1, 1, 1)}}
    por_mes = {g["_id"]: g for g in db.resenas.aggregate([
        {"$match": match},
        {"$group": {"_id": {"$month": "$fecha_creacion"}, "promedio": {"$avg": "$calificacion"},
                    "total": {"$sum": 1}}}])}
    items, previo = [], None
    for m in range(1, 13):
        g = por_mes.get(m)
        prom = redondea(g["promedio"]) if g else None
        cambio, tend = None, None
        if prom is not None:
            if previo is not None:
                cambio = round(prom - previo, 2)
                tend = "SUBE" if cambio > 0 else ("BAJA" if cambio < 0 else "IGUAL")
            previo = prom
        items.append({"mes": f"{anio}-{m:02d}", "mes_nombre": MESES[m - 1], "promedio": prom,
                      "total_resenas": g["total"] if g else 0,
                      "variacion": cambio, "tendencia": tend})
    primera = db.resenas.find_one({"conductor.documento_identidad": doc}, {"conductor.nombre": 1})
    return {"conductor_nombre": primera["conductor"]["nombre"] if primera else None, "items": items}


# RFC3 - Perfil comparativo de conductores de una universidad
@app.get("/rfc3")
def rfc3(universidad: str = Query(..., min_length=1)):
    db = get_db()
    # conductores activos: los que tienen al menos un recorrido completado
    activos = {a["_id"]: a["nombre"] for a in db.recorridos.aggregate([
        {"$match": {"conductor.universidad": universidad}},
        {"$group": {"_id": "$conductor.documento_identidad", "nombre": {"$first": "$conductor.nombre"}}}])}
    ids = list(activos)
    base = {"estado": {"$in": PUBLICAS}}
    stats = {s["_id"]: s for s in db.resenas.aggregate([
        {"$match": dict(base, **{"conductor.documento_identidad": {"$in": ids}})},
        {"$group": {"_id": "$conductor.documento_identidad", "promedio": {"$avg": "$calificacion"},
                    "total": {"$sum": 1}}}])}
    con_resp = {s["_id"]: s["n"] for s in db.resenas.aggregate([
        {"$match": dict(base, **{"conductor.documento_identidad": {"$in": ids}, "respuesta": {"$exists": True}})},
        {"$group": {"_id": "$conductor.documento_identidad", "n": {"$sum": 1}}}])}
    # promedio por zona (todas las resenas publicas de la plataforma)
    zona_prom = {z["_id"]: z["promedio"] for z in db.resenas.aggregate([
        {"$match": base}, {"$group": {"_id": "$conductor.zona_origen", "promedio": {"$avg": "$calificacion"}}}])}
    # zonas en las que opera cada conductor (con peso = numero de resenas)
    zonas_cond = list(db.resenas.aggregate([
        {"$match": dict(base, **{"conductor.documento_identidad": {"$in": ids}})},
        {"$group": {"_id": {"c": "$conductor.documento_identidad", "z": "$conductor.zona_origen"}, "n": {"$sum": 1}}}]))
    esperado = {}
    for g in zonas_cond:
        c = g["_id"]["c"]
        s, n = esperado.get(c, (0.0, 0))
        esperado[c] = (s + zona_prom[g["_id"]["z"]] * g["n"], n + g["n"])
    items = []
    for d in ids:
        st = stats.get(d)
        total = st["total"] if st else 0
        prom = redondea(st["promedio"]) if st else None
        pz = redondea(esperado[d][0] / esperado[d][1]) if d in esperado else None
        items.append({
            "documento": d, "nombre": activos[d], "promedio": prom, "total_resenas": total,
            "pct_respuesta": redondea(100.0 * con_resp.get(d, 0) / total, 1) if total else 0,
            "promedio_zonal": pz,
            "por_debajo_promedio_zonal": ("SI" if (prom is not None and pz is not None and prom < pz) else "NO"),
        })
    items.sort(key=lambda x: (-(x["promedio"] or 0), x["nombre"]))
    prom_uni = [i["promedio"] for i in items if i["promedio"] is not None]
    return {"universidad": universidad, "total_conductores": len(items),
            "promedio_universidad": redondea(sum(prom_uni) / len(prom_uni)) if prom_uni else None, "items": items}


# RFA1 - Tablero de reputacion del conductor
@app.get("/rfa1")
def rfa1(doc: str = Query(..., min_length=1), desde: Optional[str] = None, hasta: Optional[str] = None):
    db = get_db()
    base = {"conductor.documento_identidad": doc}
    base.update(rango("fecha_creacion", desde, hasta))
    por_estado = {g["_id"]: g["n"] for g in db.resenas.aggregate([
        {"$match": base}, {"$group": {"_id": "$estado", "n": {"$sum": 1}}}])}
    eliminadas = por_estado.get("ELIMINADA", 0)
    vigentes = sum(n for e, n in por_estado.items() if e != "ELIMINADA")
    pub = dict(base, estado={"$in": PUBLICAS})
    prom = list(db.resenas.aggregate([{"$match": pub}, {"$group": {"_id": None, "p": {"$avg": "$calificacion"}}}]))
    respondidas = db.resenas.count_documents(dict(pub, respuesta={"$exists": True}))
    evol = db.resenas.aggregate([
        {"$match": pub},
        {"$group": {"_id": {"$dateToString": {"format": "%Y-%m", "date": "$fecha_creacion"}},
                    "promedio": {"$avg": "$calificacion"}, "total": {"$sum": 1}}},
        {"$sort": {"_id": 1}}])
    primera = db.resenas.find_one({"conductor.documento_identidad": doc}, {"conductor.nombre": 1})
    return {
        "conductor_nombre": primera["conductor"]["nombre"] if primera else None,
        "resumen": {
            "promedio_general": redondea(prom[0]["p"]) if prom else None,
            "total_recibidas": vigentes,
            "pct_respondidas": redondea(100.0 * respondidas / vigentes, 1) if vigentes else 0,
            "eliminadas": eliminadas,
        },
        "evolucion": [{"mes": e["_id"], "promedio": redondea(e["promedio"]), "total": e["total"]} for e in evol],
    }


# RFA2 - Tablero de reputacion del pasajero
@app.get("/rfa2")
def rfa2(doc: str = Query(..., min_length=1), desde: Optional[str] = None, hasta: Optional[str] = None):
    db = get_db()
    base = {"pasajero.documento_identidad": doc}
    base.update(rango("fecha_creacion", desde, hasta))
    escritas = db.resenas.count_documents(base)
    vigentes = dict(base, estado={"$ne": "ELIMINADA"})
    otorgada = list(db.resenas.aggregate([{"$match": vigentes}, {"$group": {"_id": None, "p": {"$avg": "$calificacion"}}}]))
    con_resp = db.resenas.count_documents(dict(vigentes, respuesta={"$exists": True}))
    recibida = list(db.calificaciones.aggregate([{"$match": base}, {"$group": {"_id": None, "p": {"$avg": "$puntuacion"}, "n": {"$sum": 1}}}]))
    return {"resumen": {
        "resenas_escritas": escritas,
        "promedio_otorgado": redondea(otorgada[0]["p"]) if otorgada else None,
        "resenas_con_respuesta": con_resp,
        "promedio_recibido": redondea(recibida[0]["p"]) if recibida else None,
        "calificaciones_recibidas": recibida[0]["n"] if recibida else 0,
    }}
