from fastapi import FastAPI, Request, BackgroundTasks
from fastapi.staticfiles import StaticFiles
from fastapi.responses import StreamingResponse, HTMLResponse, JSONResponse, FileResponse
import numpy as np
import cv2
import time
import os
import io
import csv
import threading
import sqlite3
from datetime import datetime, timezone

from modelo.procesamiento import ejecutar_modelo
from modelo.database import inicializar_bd, obtener_pruebas_campo
from modelo.evaluador import EvaluadorCampo

app = FastAPI()
os.makedirs("./evidencias_normales", exist_ok=True)

app.mount("/static", StaticFiles(directory="./static"), name="static")
app.mount("/evidencias", StaticFiles(directory="./evidencias"), name="evidencias")
app.mount("/evidencias_normales", StaticFiles(directory="./evidencias_normales"), name="evidencias_normales")

OUTPUT_DIR = "./output_images"
os.makedirs(OUTPUT_DIR, exist_ok=True)

# Inicializar SQLite y evaluador de pruebas al arrancar
inicializar_bd()
evaluador = EvaluadorCampo()
procesando_lock = threading.Lock()
ultima_comunicacion_camara = 0.0
CAMERA_TIMEOUT_SECONDS = 10.0


def _procesar_en_segundo_plano(img, t_captura_ms: float, t_transmision_ms: float):
    try:
        ejecutar_modelo(
            img,
            t_captura_ms=t_captura_ms,
            t_transmision_ms=t_transmision_ms,
            evaluador=evaluador,
        )
    finally:
        procesando_lock.release()


# Página informativa del proyecto
@app.get("/acerca", response_class=HTMLResponse)
def acerca():
    return FileResponse("./templates/acerca.html")


# Historial unificado
@app.get("/historial", response_class=HTMLResponse)
def historial():
    return FileResponse("./templates/historial.html")


@app.get("/api/historial")
def datos_historial(tipo: str = "todos"):
    conn = sqlite3.connect("alpr_edge.db")
    conn.row_factory = sqlite3.Row
    cursor = conn.cursor()
    registros = []

    if tipo in ("todos", "normal"):
        cursor.execute("""
            SELECT id, timestamp, placa, estado, confianza_ocr, latencia_ms, imagen_path
            FROM historial_lecturas ORDER BY id DESC LIMIT 200
        """)
        registros.extend({
            "id": row["id"], "tipo": "normal", "timestamp": row["timestamp"],
            "placa": row["placa"], "resultado": row["estado"],
            "confianza": row["confianza_ocr"], "latencia": row["latencia_ms"],
            "imagen": f"/evidencias_normales/{os.path.basename(row['imagen_path'])}" if row["imagen_path"] else None,
            "recorte": None,
        } for row in cursor.fetchall())

    if tipo in ("todos", "pruebas"):
        columnas, filas = obtener_pruebas_campo()
        registros_pruebas = [dict(zip(columnas, fila)) for fila in filas[-200:]]
        registros.extend({
            "id": caso["id_caso"], "tipo": "pruebas", "timestamp": caso["timestamp"],
            "placa": caso["texto_normalizado"] or caso["texto_ocr_crudo"],
            "resultado": caso["decision"], "confianza": caso["confianza_ocr"],
            "latencia": caso["t_total_ms"],
            "imagen": f"/evidencias/{os.path.basename(caso['img_original'])}" if caso.get("img_original") else None,
            "recorte": f"/evidencias/{os.path.basename(caso['img_recorte'])}" if caso.get("img_recorte") else None,
        } for caso in registros_pruebas)

    conn.close()
    registros.sort(key=lambda registro: registro["timestamp"] or "", reverse=True)
    return {"tipo": tipo, "total": len(registros), "registros": registros}


# Dashboard general
@app.get("/", response_class=HTMLResponse)
def dashboard():
    return FileResponse("./templates/dashboard.html")


@app.get("/api/dashboard")
def dashboard_data():
    conn = sqlite3.connect("alpr_edge.db")
    conn.row_factory = sqlite3.Row
    cursor = conn.cursor()

    cursor.execute("SELECT estado, COUNT(*) AS total FROM historial_lecturas GROUP BY estado")
    conteos = {row["estado"]: row["total"] for row in cursor.fetchall()}
    cursor.execute("SELECT AVG(latencia_ms) FROM historial_lecturas WHERE latencia_ms IS NOT NULL")
    promedio = cursor.fetchone()[0] or 0.0
    cursor.execute("""
        SELECT placa, estado, latencia_ms, confianza_ocr, timestamp
        FROM historial_lecturas
        ORDER BY id DESC
        LIMIT 8
    """)
    historial = [dict(row) for row in cursor.fetchall()]
    conn.close()

    ultima = historial[0] if historial else None
    if ultima:
        try:
            marca_tiempo = datetime.strptime(ultima["timestamp"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
            ultima["ago_segundos"] = max(0, int((datetime.now(timezone.utc) - marca_tiempo).total_seconds()))
        except (ValueError, TypeError, OverflowError):
            ultima["ago_segundos"] = 0

    registradas = conteos.get("REGISTRADA", 0)
    no_registradas = conteos.get("NO REGISTRADA", 0)
    no_concluyentes = conteos.get("NO CONCLUYENTE", 0)
    return {
        "resumen": {
            "total": registradas + no_registradas + no_concluyentes,
            "registradas": registradas,
            "no_registradas": no_registradas,
            "no_concluyentes": no_concluyentes,
            "latencia_promedio": round(promedio, 2),
        },
        "ultima": ultima,
        "historial": historial,
        "estado_sistema": {
            "camara_conectada": (time.monotonic() - ultima_comunicacion_camara) < CAMERA_TIMEOUT_SECONDS,
            "procesador_activo": procesando_lock.locked(),
        },
    }


# 1. Endpoint para recibir la foto de la ESP32-CAM y medir t_transmision real
@app.post("/upload")
async def receive_image(request: Request, background_tasks: BackgroundTasks):
    try:
        t_captura_ms = round(float(request.headers.get("X-Capture-Ms", "0")), 2)
    except ValueError:
        t_captura_ms = 0.0

    # Medición real de transferencia del payload JPEG desde la ESP32-CAM
    t_inicio_rx = time.perf_counter()
    form = await request.form()
    file = form.get("file")
    if file is None:
        return JSONResponse({"status": "error", "message": "No se recibió el campo file"}, status_code=400)

    contents = await file.read()
    t_transmision_ms = round((time.perf_counter() - t_inicio_rx) * 1000.0, 2)

    nparr = np.frombuffer(contents, np.uint8)
    img = cv2.imdecode(nparr, cv2.IMREAD_COLOR)

    if img is not None:
        global ultima_comunicacion_camara
        ultima_comunicacion_camara = time.monotonic()
        # Si el nodo sigue procesando el frame anterior, descarta este para evitar atraso en cola
        if procesando_lock.acquire(blocking=False):
            background_tasks.add_task(_procesar_en_segundo_plano, img, t_captura_ms, t_transmision_ms)
        else:
            return {"status": "busy", "message": "Frame omitido: nodo ocupado"}

    return {"status": "success", "t_captura_ms": t_captura_ms, "t_transmision_ms": t_transmision_ms}


# 2. Generador MJPEG reutilizable
def iterar_imagen(nombre_archivo: str):
    output_path = f"{OUTPUT_DIR}/{nombre_archivo}"
    while True:
        if os.path.exists(output_path):
            try:
                with open(output_path, "rb") as image_file:
                    data = image_file.read()
                if data:
                    yield (b'--frame\r\n'
                           b'Content-Type: image/jpeg\r\n\r\n' + data + b'\r\n')
            except OSError:
                pass
        time.sleep(0.1)


# 3. Stream normal (limpio, sin ROI ni carteles de prueba)
@app.get("/stream")
def video_feed():
    return StreamingResponse(
        iterar_imagen("resultado_actual.jpg"),
        media_type="multipart/x-mixed-replace; boundary=frame",
    )


# 4. Stream dedicado al modo pruebas (con ROI y estado en vivo)
@app.get("/stream_pruebas")
def video_feed_pruebas():
    return StreamingResponse(
        iterar_imagen("resultado_pruebas.jpg"),
        media_type="multipart/x-mixed-replace; boundary=frame",
    )


# 5. Panel web de Pruebas de Campo
@app.get("/pruebas", response_class=HTMLResponse)
def panel_pruebas():
    return FileResponse("./templates/pruebas.html")


@app.get("/api/pruebas")
def datos_pruebas():
    columnas, filas = obtener_pruebas_campo()
    casos = [dict(zip(columnas, fila)) for fila in filas[-20:]][::-1]
    for caso in casos:
        caso["evidencia_original"] = f"/evidencias/{os.path.basename(caso['img_original'])}" if caso.get("img_original") else None
        caso["evidencia_recorte"] = f"/evidencias/{os.path.basename(caso['img_recorte'])}" if caso.get("img_recorte") else None
    estado = evaluador.obtener_estado_json()
    if estado["ultimo_caso"] is None and casos:
        ultimo = casos[0]
        estado["ultimo_caso"] = {
            "id_caso": ultimo["id_caso"],
            "placa": ultimo["texto_normalizado"] or ultimo["texto_ocr_crudo"] or "—",
            "decision": ultimo["decision"],
            "confianza": ultimo["confianza_ocr"],
            "t_captura_ms": ultimo["t_captura_ms"],
            "t_transmision_ms": ultimo["t_transmision_ms"],
            "t_deteccion_ms": ultimo["t_deteccion_ms"],
            "t_ocr_ms": ultimo["t_ocr_ms"],
            "t_total_ms": ultimo["t_total_ms"],
        }
    return {
        **estado,
        "casos": casos,
        "estado_sistema": {
            "camara_conectada": (time.monotonic() - ultima_comunicacion_camara) < CAMERA_TIMEOUT_SECONDS,
            "procesador_activo": procesando_lock.locked(),
        },
    }


@app.get("/pruebas/legacy", response_class=HTMLResponse)
def panel_pruebas_legacy():
    return """
    <!DOCTYPE html>
    <html lang="es">
    <head>
      <meta charset="UTF-8">
      <title>ALPR Edge - Modo Pruebas</title>
      <style>
        body { font-family: sans-serif; background: #121212; color: #eee; margin: 20px; text-align: center; }
        .bar { display: flex; justify-content: center; gap: 12px; margin-bottom: 16px; flex-wrap: wrap; }
        button, a.btn {
          padding: 10px 18px; font-size: 15px; border: none; border-radius: 6px;
          cursor: pointer; text-decoration: none; font-weight: bold;
        }
        #btnToggle { background: #2e7d32; color: white; }
        #btnToggle.activo { background: #c62828; }
        a.btn { background: #1565c0; color: white; }
        img { max-width: 100%; border: 2px solid #333; border-radius: 8px; }
        #info { margin-top: 14px; font-size: 16px; color: #ccc; }
      </style>
    </head>
    <body>
      <h2>ALPR Edge — Evaluación Automática en Campo</h2>
      <div class="bar">
        <button id="btnToggle" onclick="togglePruebas()">Activar Modo Pruebas</button>
        <a class="btn" href="/pruebas/exportar">Descargar CSV</a>
      </div>
      <img src="/stream_pruebas" alt="Stream de pruebas">
      <div id="info">Cargando estado...</div>

      <script>
        async function actualizarEstado() {
          const res = await fetch('/pruebas/estado');
          const d = await res.json();
          const btn = document.getElementById('btnToggle');
          btn.textContent = d.activo ? 'Pausar Modo Pruebas' : 'Activar Modo Pruebas';
          btn.className = d.activo ? 'activo' : '';

          let ultimo = 'Ninguno aún';
          if (d.ultimo_caso) {
            const u = d.ultimo_caso;
            ultimo = `${u.id_caso} | Placa: ${u.placa} | ${u.decision} (${u.t_total_ms} ms)`;
          }
          document.getElementById('info').textContent =
            `Estado: ${d.estado} | Casos guardados: ${d.total_guardados} | Último: ${ultimo}`;
        }

        async function togglePruebas() {
          await fetch('/pruebas/toggle', { method: 'POST' });
          actualizarEstado();
        }

        setInterval(actualizarEstado, 1000);
        actualizarEstado();
      </script>
    </body>
    </html>
    """


@app.post("/pruebas/toggle")
def toggle_pruebas():
    activo = evaluador.toggle()
    return {"activo": activo, "estado": evaluador.estado}


@app.get("/pruebas/estado")
def estado_pruebas():
    return evaluador.obtener_estado_json()


@app.get("/pruebas/exportar")
def exportar_pruebas_csv():
    columnas, filas = obtener_pruebas_campo()
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(columnas)
    writer.writerows(filas)
    buffer.seek(0)

    return StreamingResponse(
        iter([buffer.getvalue()]),
        media_type="text/csv",
        headers={"Content-Disposition": "attachment; filename=resultados_pruebas.csv"},
    )


# 6. Métricas del modo normal (intacto)
@app.get("/metricas")
def obtener_metricas():
    conn = sqlite3.connect("alpr_edge.db")
    c = conn.cursor()

    c.execute("SELECT AVG(latencia_ms) FROM historial_lecturas WHERE latencia_ms IS NOT NULL")
    latencia_promedio = c.fetchone()[0]
    latencia_promedio = round(latencia_promedio, 2) if latencia_promedio else 0.0

    c.execute("SELECT estado, COUNT(*) FROM historial_lecturas GROUP BY estado")
    conteos = dict(c.fetchall())

    total_registradas = conteos.get("REGISTRADA", 0)
    total_no_registradas = conteos.get("NO REGISTRADA", 0)
    total_no_concluyentes = conteos.get("NO CONCLUYENTE", 0)
    total_procesadas = total_registradas + total_no_registradas + total_no_concluyentes

    conn.close()

    return {
        "resumen_ejecucion": {
            "total_imagenes_procesadas": total_procesadas,
            "latencia_promedio_ms": latencia_promedio,
            "casos_no_concluyentes": total_no_concluyentes,
        },
        "instrucciones_matriz_confusion": {
            "nota": "Para calcular VP, FP, VN y FN exactos, cruza estos datos con tu lista de 100 imágenes de prueba reales.",
            "metricas_a_calcular": [
                "Precision = VP / (VP + FP)",
                "Recall (Tasa VP) = VP / (VP + FN)",
                "Especificidad = VN / (VN + FP)",
                "Accuracy = (VP + VN) / Total",
            ],
        },
        "datos_crudos": conteos,
    }