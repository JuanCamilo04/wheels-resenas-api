# Wheels Alpes - API de resenas (FastAPI + MongoDB)

Puente entre la aplicacion APEX (Oracle) y MongoDB Atlas. APEX llama estos endpoints por HTTPS
desde el paquete `wheels_mongo` (script `06_integracion_mongo.sql`).

## Ejecucion local
```
pip install -r requirements.txt
set MONGODB_URI=mongodb+srv://...      (Windows)   |   export MONGODB_URI=...   (Linux/Mac)
uvicorn main:app --reload
```

## Endpoints
| Requerimiento | Metodo y ruta |
|---|---|
| RF1 crear resena | `POST /resenas` (+ `GET /pasajeros/{doc}/recorridos-resenables`) |
| RF2 editar resena | `PUT /resenas/{id}` |
| RF3 eliminar (pasajero) | `DELETE /resenas/{id}/pasajero?documento_pasajero=` |
| RF4 resenas de un conductor | `GET /conductores/{doc}/resenas?orden=fecha\|utilidad&pagina=&tam=` |
| RF5 historial del pasajero | `GET /pasajeros/{doc}/resenas` |
| RF6 calificar pasajero | `POST /calificaciones` (+ `GET /conductores/{doc}/calificables`, `GET /pasajeros/{doc}/calificaciones`) |
| RF7 responder | `PUT /resenas/{id}/respuesta` |
| RF8 eliminar (conductor) | `DELETE /resenas/{id}/conductor?documento_conductor=` |
| RF9 historial del conductor | `GET /conductores/{doc}/resenas-recibidas?orden=fecha\|calificacion` |
| RFC1 | `GET /rfc1?desde=&hasta=&zona=` |
| RFC2 | `GET /rfc2?doc=&anio=` |
| RFC3 | `GET /rfc3?universidad=` |
| RFA1 | `GET /rfa1?doc=&desde=&hasta=` |
| RFA2 | `GET /rfa2?doc=&desde=&hasta=` |

Reglas aplicadas en la API: elegibilidad por recorrido (coleccion `recorridos`), una resena/calificacion por
pasajero y recorrido, solo el autor edita/elimina su resena, solo el conductor reseñado responde o elimina,
una resena eliminada no se puede editar ni responder (eliminacion logica con marca de tiempo y autor).
Todo documento que se inserta cumple el validador `$jsonSchema` de las colecciones.
