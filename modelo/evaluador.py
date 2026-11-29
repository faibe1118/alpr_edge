import os
import time
from collections import Counter
import cv2
from modelo.database import consultar_autorizacion, guardar_prueba_campo, contar_pruebas_campo

# ================= PARÁMETROS AJUSTABLES =================
FRAMES_DISPARO = 3           # Fotogramas seguidos dentro del ROI para iniciar evaluación
FRAMES_CONSENSO = 5          # Fotogramas a acumular para sacar consenso
MIN_VOTOS_CONSENSO = 3       # Mínimo de coincidencias para declarar lectura concluyente
TIMEOUT_EVALUACION_SEG = 3.5 # Tope máximo de espera durante EVALUANDO
SEGUNDOS_SALIDA_BLOQUEO = 2.0 # Tiempo sin placa en el ROI para pasar al siguiente vehículo

# Recuadro ROI central (proporciones de ancho y alto: 20% a 80%)
ROI_X1, ROI_Y1 = 0.20, 0.20
ROI_X2, ROI_Y2 = 0.80, 0.80
AREA_MINIMA_PX = 1000        # Área mínima de la caja de placa en píxeles

OUTPUT_DIR = "./output_images"
EVIDENCIAS_DIR = "./evidencias"
# =========================================================


class EvaluadorCampo:
    def __init__(self):
        os.makedirs(OUTPUT_DIR, exist_ok=True)
        os.makedirs(EVIDENCIAS_DIR, exist_ok=True)

        self.activo = False
        self.estado = "ESPERANDO"  # ESPERANDO | EVALUANDO | BLOQUEADO
        self.frames_disparo = 0
        self.inicio_evaluacion = 0.0
        self.sin_placa_desde = None
        self.muestras = []
        self.ultimo_caso = None

    def toggle(self) -> bool:
        self.activo = not self.activo
        self.reiniciar_estado()
        return self.activo

    def reiniciar_estado(self):
        self.estado = "ESPERANDO"
        self.frames_disparo = 0
        self.inicio_evaluacion = 0.0
        self.sin_placa_desde = None
        self.muestras = []

    def _en_roi_y_tamano(self, bbox, ancho_img, alto_img) -> bool:
        if bbox is None:
            return False
        x1, y1, x2, y2 = bbox
        cx = (x1 + x2) / 2.0
        cy = (y1 + y2) / 2.0
        area = max(0, x2 - x1) * max(0, y2 - y1)

        rx1, ry1 = ancho_img * ROI_X1, alto_img * ROI_Y1
        rx2, ry2 = ancho_img * ROI_X2, alto_img * ROI_Y2

        dentro_roi = (rx1 <= cx <= rx2) and (ry1 <= cy <= ry2)
        return dentro_roi and (area >= AREA_MINIMA_PX)

    def _finalizar_caso(self):
        """Aplica votación por mayoría sobre las muestras, consulta BD, guarda evidencias y registra 1 fila."""
        t_dec_inicio = time.perf_counter()

        # Filtrar lecturas con formato válido y confianza suficiente
        validas = [m for m in self.muestras if m["es_valida"]]
        t_consulta_ms = 0.0

        placa_ganadora = ""
        decision = "NO CONCLUYENTE"
        motivo_no_concluyente = ""
        muestra_rep = self.muestras[0]

        if validas:
            conteo = Counter(m["texto_normalizado"] for m in validas)
            candidata, votos = conteo.most_common(1)[0]

            if votos >= MIN_VOTOS_CONSENSO:
                placa_ganadora = candidata
                # Muestra representativa: la de mayor confianza entre las que coincidieron
                ganadoras = [m for m in validas if m["texto_normalizado"] == placa_ganadora]
                muestra_rep = max(ganadoras, key=lambda x: x["confianza_ocr"])

                # Medir consulta a SQLite por separado para no duplicarla en t_decision
                t_con_inicio = time.perf_counter()
                decision = consultar_autorizacion(placa_ganadora)
                t_consulta_ms = (time.perf_counter() - t_con_inicio) * 1000.0
            else:
                muestra_rep = max(validas, key=lambda x: x["confianza_ocr"])
                motivo_no_concluyente = "sin_consenso"
        else:
            # Elegir el motivo de fallo más frecuente en la ventana
            motivos = [m["motivo_fallo"] for m in self.muestras if m["motivo_fallo"]]
            motivo_no_concluyente = Counter(motivos).most_common(1)[0][0] if motivos else "sin_consenso"
            muestra_rep = max(self.muestras, key=lambda x: x["confianza_ocr"])

        t_decision_ms = ((time.perf_counter() - t_dec_inicio) * 1000.0) - t_consulta_ms
        t_decision_ms = max(0.0, t_decision_ms)

        # Promedio por etapa en la ventana de evaluación
        n = len(self.muestras)
        t_captura_ms = sum(m["t_captura_ms"] for m in self.muestras) / n
        t_transmision_ms = sum(m["t_transmision_ms"] for m in self.muestras) / n
        t_deteccion_ms = sum(m["t_deteccion_ms"] for m in self.muestras) / n
        t_ocr_ms = sum(m["t_ocr_ms"] for m in self.muestras) / n
        t_total_ms = (
            t_captura_ms + t_transmision_ms + t_deteccion_ms
            + t_ocr_ms + t_consulta_ms + t_decision_ms
        )

        # Confianza promedio de las lecturas ganadoras (o de la ventana si no hubo consenso)
        if decision != "NO CONCLUYENTE":
            confs = [m["confianza_ocr"] for m in validas if m["texto_normalizado"] == placa_ganadora]
            confianza_final = sum(confs) / len(confs)
        else:
            confianza_final = sum(m["confianza_ocr"] for m in self.muestras) / n

        # Reservar id_caso y guardar evidencia visual (original + recorte)
        siguiente_num = contar_pruebas_campo() + 1
        id_caso = f"C{siguiente_num:03d}"

        ruta_orig = f"{EVIDENCIAS_DIR}/{id_caso}_orig.jpg"
        ruta_crop = f"{EVIDENCIAS_DIR}/{id_caso}_crop.jpg"

        if muestra_rep["img_orig"] is not None:
            cv2.imwrite(ruta_orig, muestra_rep["img_orig"])
        else:
            ruta_orig = ""

        if muestra_rep["img_crop"] is not None and muestra_rep["img_crop"].size > 0:
            cv2.imwrite(ruta_crop, muestra_rep["img_crop"])
        else:
            ruta_crop = ""

        registro = {
            "id_caso": id_caso,
            "texto_ocr_crudo": muestra_rep["texto_ocr_crudo"],
            "texto_normalizado": placa_ganadora if placa_ganadora else muestra_rep["texto_normalizado"],
            "confianza_ocr": round(float(confianza_final), 4),
            "decision": decision,
            "motivo_no_concluyente": motivo_no_concluyente,
            "t_captura_ms": round(t_captura_ms, 2),
            "t_transmision_ms": round(t_transmision_ms, 2),
            "t_deteccion_ms": round(t_deteccion_ms, 2),
            "t_ocr_ms": round(t_ocr_ms, 2),
            "t_consulta_ms": round(t_consulta_ms, 2),
            "t_decision_ms": round(t_decision_ms, 2),
            "t_total_ms": round(t_total_ms, 2),
            "img_original": ruta_orig,
            "img_recorte": ruta_crop,
        }

        id_guardado = guardar_prueba_campo(registro)
        registro["id_caso"] = id_guardado
        self.ultimo_caso = {
            "id_caso": id_guardado,
            "placa": registro["texto_normalizado"] or "---",
            "decision": decision,
            "motivo": motivo_no_concluyente,
            "confianza": registro["confianza_ocr"],
            "t_captura_ms": registro["t_captura_ms"],
            "t_transmision_ms": registro["t_transmision_ms"],
            "t_deteccion_ms": registro["t_deteccion_ms"],
            "t_ocr_ms": registro["t_ocr_ms"],
            "t_total_ms": registro["t_total_ms"],
        }

        # Pasar a bloqueo hasta que el vehículo salga del encuadre
        self.estado = "BLOQUEADO"
        self.frames_disparo = 0
        self.muestras = []
        self.sin_placa_desde = None

    def procesar_frame(
        self,
        img_original,
        img_anotada,
        bbox,
        img_crop,
        texto_ocr_crudo: str,
        texto_normalizado: str,
        confianza_ocr: float,
        es_valida: bool,
        motivo_fallo: str,
        t_captura_ms: float,
        t_transmision_ms: float,
        t_deteccion_ms: float,
        t_ocr_ms: float,
    ):
        """Actualiza la máquina de estados (si está activa) y genera la vista /stream_pruebas."""
        alto, ancho = img_anotada.shape[:2]
        ahora = time.time()
        placa_en_roi = self._en_roi_y_tamano(bbox, ancho, alto)

        if self.activo:
            if self.estado == "ESPERANDO":
                if placa_en_roi:
                    self.frames_disparo += 1
                    if self.frames_disparo >= FRAMES_DISPARO:
                        self.estado = "EVALUANDO"
                        self.inicio_evaluacion = ahora
                        self.muestras = []
                        self._agregar_muestra(
                            img_original, img_crop, texto_ocr_crudo, texto_normalizado,
                            confianza_ocr, es_valida, motivo_fallo,
                            t_captura_ms, t_transmision_ms, t_deteccion_ms, t_ocr_ms,
                        )
                else:
                    self.frames_disparo = 0

            elif self.estado == "EVALUANDO":
                if placa_en_roi:
                    self._agregar_muestra(
                        img_original, img_crop, texto_ocr_crudo, texto_normalizado,
                        confianza_ocr, es_valida, motivo_fallo,
                        t_captura_ms, t_transmision_ms, t_deteccion_ms, t_ocr_ms,
                    )

                tiempo_transcurrido = ahora - self.inicio_evaluacion
                if len(self.muestras) >= FRAMES_CONSENSO or tiempo_transcurrido >= TIMEOUT_EVALUACION_SEG:
                    if self.muestras:
                        self._finalizar_caso()
                    else:
                        self.reiniciar_estado()

            elif self.estado == "BLOQUEADO":
                if not placa_en_roi:
                    if self.sin_placa_desde is None:
                        self.sin_placa_desde = ahora
                    elif (ahora - self.sin_placa_desde) >= SEGUNDOS_SALIDA_BLOQUEO:
                        self.estado = "ESPERANDO"
                        self.sin_placa_desde = None
                else:
                    self.sin_placa_desde = None

        # Dibujar ROI y cartel de estado en una copia aparte para /stream_pruebas
        self._guardar_frame_pruebas(img_anotada.copy())

    def _agregar_muestra(
        self, img_original, img_crop, texto_ocr_crudo, texto_normalizado,
        confianza_ocr, es_valida, motivo_fallo,
        t_captura_ms, t_transmision_ms, t_deteccion_ms, t_ocr_ms,
    ):
        self.muestras.append({
            "img_orig": img_original.copy(),
            "img_crop": img_crop.copy() if img_crop is not None else None,
            "texto_ocr_crudo": texto_ocr_crudo,
            "texto_normalizado": texto_normalizado,
            "confianza_ocr": float(confianza_ocr),
            "es_valida": bool(es_valida),
            "motivo_fallo": motivo_fallo,
            "t_captura_ms": float(t_captura_ms),
            "t_transmision_ms": float(t_transmision_ms),
            "t_deteccion_ms": float(t_deteccion_ms),
            "t_ocr_ms": float(t_ocr_ms),
        })

    def _guardar_frame_pruebas(self, frame):
        alto, ancho = frame.shape[:2]
        rx1, ry1 = int(ancho * ROI_X1), int(alto * ROI_Y1)
        rx2, ry2 = int(ancho * ROI_X2), int(alto * ROI_Y2)

        if not self.activo:
            color = (160, 160, 160)
            banner = "MODO PRUEBAS PAUSADO"
        elif self.estado == "ESPERANDO":
            color = (0, 200, 0)
            banner = f"LISTO - APUNTA AL RECUADRO ({self.frames_disparo}/{FRAMES_DISPARO})"
        elif self.estado == "EVALUANDO":
            color = (0, 215, 255)
            banner = f"EVALUANDO CONSENSO ({len(self.muestras)}/{FRAMES_CONSENSO})"
        else:  # BLOQUEADO
            color = (255, 140, 0)
            if self.ultimo_caso:
                banner = f"{self.ultimo_caso['id_caso']} GUARDADO: {self.ultimo_caso['placa']} ({self.ultimo_caso['decision']})"
            else:
                banner = "CASO GUARDADO - RETIRA LA CAMARA"

        # Recuadro ROI + barra superior
        cv2.rectangle(frame, (rx1, ry1), (rx2, ry2), color, 2)
        cv2.rectangle(frame, (0, 0), (ancho, 36), (20, 20, 20), -1)
        cv2.putText(frame, banner, (10, 24), cv2.FONT_HERSHEY_SIMPLEX, 0.55, color, 2)

        # Escritura atómica para evitar fotogramas corruptos en MJPEG
        tmp_path = f"{OUTPUT_DIR}/resultado_pruebas_tmp.jpg"
        final_path = f"{OUTPUT_DIR}/resultado_pruebas.jpg"
        cv2.imwrite(tmp_path, frame)
        os.replace(tmp_path, final_path)

    def obtener_estado_json(self) -> dict:
        return {
            "activo": self.activo,
            "estado": self.estado,
            "total_guardados": contar_pruebas_campo(),
            "ultimo_caso": self.ultimo_caso,
        }