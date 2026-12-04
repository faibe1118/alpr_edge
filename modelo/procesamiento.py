import os
import re
import cv2
import time
import numpy as np
import onnxruntime as ort
from fast_plate_ocr import LicensePlateRecognizer
from modelo.database import consultar_autorizacion, registrar_metrica_con_consenso

# ================= CONFIGURACIÓN Y MODELOS =================
ONNX_MODEL = os.getenv("ONNX_MODEL_PATH", "models/plate_detector/detector-placas-colombia.onnx")
OCR_MODEL = "cct-s-v1-global-model"
ORT_THREADS = int(os.getenv("ORT_THREADS", "3"))  # 3 hilos en Pi 3B+ deja 1 núcleo libre para FastAPI/Wi-Fi

PLATE_CONF_MIN = 0.25
PLATE_IOU_NMS = 0.45
OCR_CONF_MIN = 0.60  # Umbral mínimo de confianza OCR para considerar una lectura válida

TO_LETTER = {"0": "O", "1": "I", "2": "Z", "5": "S", "8": "B", "6": "G"}
TO_DIGIT = {"O": "0", "Q": "0", "D": "0", "I": "1", "L": "1", "Z": "2", "S": "5", "B": "8", "G": "6"}
PLATE_RE_CARRO = re.compile(r"[A-Z]{3}\d{3}")
PLATE_RE_MOTO = re.compile(r"[A-Z]{3}\d{2}[A-Z]")

OUTPUT_DIR = "./output_images"
os.makedirs(OUTPUT_DIR, exist_ok=True)


# ================= DETECTOR YOLO EN ONNX PURO =================
class DetectorPlacasONNX:
    def __init__(self, model_path: str, num_threads: int = 3):
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = num_threads
        opts.inter_op_num_threads = 1
        opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        opts.enable_cpu_mem_arena = False  # Evita que ONNX Runtime retenga bloques de RAM sin usar

        self.session = ort.InferenceSession(
            model_path,
            sess_options=opts,
            providers=["CPUExecutionProvider"],
        )
        inp = self.session.get_inputs()[0]
        self.input_name = inp.name
        shape = inp.shape

        # Detecta automáticamente si el modelo se exportó en 416x416 o 640x640
        self.input_h = shape[2] if isinstance(shape[2], int) else 416
        self.input_w = shape[3] if isinstance(shape[3], int) else 416

    def _letterbox(self, img):
        h, w = img.shape[:2]
        scale = min(self.input_w / w, self.input_h / h)
        new_w, new_h = int(round(w * scale)), int(round(h * scale))

        resized = cv2.resize(img, (new_w, new_h), interpolation=cv2.INTER_LINEAR)
        pad_x = (self.input_w - new_w) // 2
        pad_y = (self.input_h - new_h) // 2
        pad_r = self.input_w - new_w - pad_x
        pad_b = self.input_h - new_h - pad_y

        padded = cv2.copyMakeBorder(
            resized, pad_y, pad_b, pad_x, pad_r,
            cv2.BORDER_CONSTANT, value=(114, 114, 114),
        )
        rgb = cv2.cvtColor(padded, cv2.COLOR_BGR2RGB)
        tensor = np.transpose(rgb, (2, 0, 1)).astype(np.float32) * (1.0 / 255.0)
        tensor = np.ascontiguousarray(tensor[np.newaxis, ...])
        return tensor, scale, pad_x, pad_y

    def detectar(self, img, conf_thres: float = PLATE_CONF_MIN, iou_thres: float = PLATE_IOU_NMS):
        h_orig, w_orig = img.shape[:2]
        tensor, scale, pad_x, pad_y = self._letterbox(img)

        salida = self.session.run(None, {self.input_name: tensor})[0]
        preds = salida[0]

        # Formato estándar YOLOv8/v11: (4 + clases, N) -> transponer a (N, 4 + clases)
        if preds.ndim == 2 and preds.shape[0] < preds.shape[1]:
            preds = preds.T

        scores_cls = preds[:, 4:]
        confs = scores_cls[:, 0] if scores_cls.shape[1] == 1 else np.max(scores_cls, axis=1)

        mask = confs >= conf_thres
        preds = preds[mask]
        confs = confs[mask]
        if len(preds) == 0:
            return []

        cx, cy, bw, bh = preds[:, 0], preds[:, 1], preds[:, 2], preds[:, 3]
        x1 = np.clip((cx - bw * 0.5 - pad_x) / scale, 0, w_orig)
        y1 = np.clip((cy - bh * 0.5 - pad_y) / scale, 0, h_orig)
        x2 = np.clip((cx + bw * 0.5 - pad_x) / scale, 0, w_orig)
        y2 = np.clip((cy + bh * 0.5 - pad_y) / scale, 0, h_orig)

        nms_boxes = [
            [int(x1[i]), int(y1[i]), int(x2[i] - x1[i]), int(y2[i] - y1[i])]
            for i in range(len(preds))
        ]
        nms_scores = [float(c) for c in confs]

        indices = cv2.dnn.NMSBoxes(nms_boxes, nms_scores, conf_thres, iou_thres)
        if len(indices) == 0:
            return []

        cajas = []
        for idx in np.asarray(indices).flatten():
            cajas.append((int(x1[idx]), int(y1[idx]), int(x2[idx]), int(y2[idx]), float(confs[idx])))
        return cajas


# Carga única en RAM al iniciar el servidor
det = DetectorPlacasONNX(ONNX_MODEL, num_threads=ORT_THREADS)
ocr = LicensePlateRecognizer(OCR_MODEL)


# ================= FUNCIONES DE APOYO =================
def normalize(raw):
    s = re.sub(r"[^A-Z0-9]", "", raw.upper())
    for k in range(max(1, len(s) - 5)):
        w = list(s[k:k + 6])
        if len(w) < 6:
            continue

        # Posiciones 1 a 3: en Colombia SIEMPRE son letras (carro y moto)
        for i in range(3):
            w[i] = TO_LETTER.get(w[i], w[i])

        # Posiciones 4 y 5: en Colombia SIEMPRE son dígitos (carro y moto)
        for i in (3, 4):
            w[i] = TO_DIGIT.get(w[i], w[i])

        head = "".join(w[:5])
        last = w[5]

        # Posición 6: respetar lo que leyó el OCR (dígito = carro, letra = moto)
        candidato = head + last
        if PLATE_RE_CARRO.fullmatch(candidato):
            return candidato, "carro"
        if PLATE_RE_MOTO.fullmatch(candidato):
            return candidato, "moto"

    return None, None


def _extraer_confianza_de_pred(pred, raw_len: int):
    """Extrae el promedio de confianza de un objeto de predicción de fast-plate-ocr."""
    for attr in ("char_probs", "probs", "confidences"):
        val = getattr(pred, attr, None)
        if val is not None:
            arr = np.asarray(val, dtype=float).flatten()
            if raw_len > 0 and len(arr) >= raw_len:
                arr = arr[:raw_len]
            if arr.size > 0:
                return float(np.mean(arr))
    for attr in ("confidence", "score", "prob"):
        val = getattr(pred, attr, None)
        if val is not None:
            return float(val)
    return None


def ejecutar_ocr_con_confianza(crop):
    """Ejecuta fast-plate-ocr de forma compatible con distintas versiones de la librería."""
    try:
        salida = ocr.run(crop, return_confidence=True)
    except TypeError:
        salida = ocr.run(crop)

    confianza = None
    if isinstance(salida, tuple) and len(salida) == 2:
        preds, probs = salida
        pred = preds[0]
        raw_full = pred.plate if hasattr(pred, "plate") else str(pred)
        raw = raw_full.rstrip("_")
        arr = np.asarray(probs[0], dtype=float).flatten()
        if len(raw) > 0 and len(arr) >= len(raw):
            arr = arr[:len(raw)]
        confianza = float(np.mean(arr)) if arr.size > 0 else 0.0
    else:
        pred = salida[0]
        raw_full = pred.plate if hasattr(pred, "plate") else str(pred)
        raw = raw_full.rstrip("_")
        confianza = _extraer_confianza_de_pred(pred, len(raw))

    return raw, confianza


# ================= FUNCIÓN PRINCIPAL DE EJECUCIÓN =================
def ejecutar_modelo(
    img,
    t_captura_ms: float = 0.0,
    t_transmision_ms: float = 0.0,
    evaluador=None,
):
    """Procesa una imagen con ONNX puro, mide tiempos por etapa y alimenta /stream y /pruebas."""
    if img is None:
        return

    tiempo_inicio = time.perf_counter()

    # Copia limpia antes de dibujar cuadros (para recortes OCR y evidencias/C00X_orig.jpg)
    img_original = img.copy()
    alto_img, ancho_img = img.shape[:2]

    # 1. Etapa de Detección (ONNX Runtime sin PyTorch)
    t_det_inicio = time.perf_counter()
    cajas = det.detectar(img, conf_thres=PLATE_CONF_MIN, iou_thres=PLATE_IOU_NMS)
    t_deteccion_ms = (time.perf_counter() - t_det_inicio) * 1000.0

    candidatos_eval = []
    modo_pruebas_activo = bool(evaluador and evaluador.activo)

    # 2. Procesamiento de detecciones
    for x1, y1, x2, y2, _det_conf in cajas:
        pad = 4
        crop = img_original[
            max(0, y1 - pad):min(alto_img, y2 + pad),
            max(0, x1 - pad):min(ancho_img, x2 + pad),
        ]

        if crop.shape[0] == 0 or crop.shape[1] == 0:
            continue

        # 3. Etapa de OCR y Normalización
        t_ocr_inicio = time.perf_counter()
        raw, confianza_ocr = ejecutar_ocr_con_confianza(crop)
        plate, tipo = normalize(raw)
        t_ocr_ms = (time.perf_counter() - t_ocr_inicio) * 1000.0

        conf_valor = confianza_ocr if confianza_ocr is not None else 0.0
        if plate is None:
            es_valida = False
            motivo_fallo = "formato_invalido"
        elif confianza_ocr is not None and confianza_ocr < OCR_CONF_MIN:
            es_valida = False
            motivo_fallo = "confianza_baja"
        else:
            es_valida = True
            motivo_fallo = ""

        latencia_ms = (time.perf_counter() - tiempo_inicio) * 1000.0

        # 4. Lógica de Decisión y dibujo para /stream
        if not es_valida:
            estado = "NO CONCLUYENTE"
            color = (0, 165, 255)
            etiqueta = plate if plate else raw
            texto_final = f"INCIERTO: {etiqueta} ({latencia_ms:.0f}ms)"
            if not modo_pruebas_activo:
                registrar_metrica_con_consenso(raw, latencia_ms, conf_valor, img_original)
        else:
            estado = consultar_autorizacion(plate)
            if not modo_pruebas_activo:
                registrar_metrica_con_consenso(plate, latencia_ms, conf_valor, img_original)
            color = (0, 255, 0) if estado == "REGISTRADA" else (0, 0, 255)
            texto_final = f"{plate} - {estado} ({latencia_ms:.0f}ms)"

        cv2.rectangle(img, (x1, y1), (x2, y2), color, 2)
        cv2.putText(img, texto_final, (x1, max(20, y1 - 8)), cv2.FONT_HERSHEY_SIMPLEX, 0.7, color, 2)

        en_roi = evaluador._en_roi_y_tamano((x1, y1, x2, y2), ancho_img, alto_img) if evaluador else False
        candidatos_eval.append({
            "en_roi": en_roi,
            "area": max(0, x2 - x1) * max(0, y2 - y1),
            "bbox": (x1, y1, x2, y2),
            "crop": crop,
            "raw": raw,
            "plate": plate or "",
            "conf": conf_valor,
            "es_valida": es_valida,
            "motivo_fallo": motivo_fallo,
            "t_ocr_ms": t_ocr_ms,
        })

    # 5. Guardar fotograma limpio para /stream (escritura atómica)
    tmp_path = f"{OUTPUT_DIR}/resultado_actual_tmp.jpg"
    output_path = f"{OUTPUT_DIR}/resultado_actual.jpg"
    cv2.imwrite(tmp_path, img)
    os.replace(tmp_path, output_path)

    # 6. Alimentar el evaluador de /pruebas
    if evaluador is not None:
        if candidatos_eval:
            candidatos_eval.sort(key=lambda c: (c["en_roi"], c["area"]), reverse=True)
            mejor = candidatos_eval[0]
            evaluador.procesar_frame(
                img_original=img_original,
                img_anotada=img,
                bbox=mejor["bbox"],
                img_crop=mejor["crop"],
                texto_ocr_crudo=mejor["raw"],
                texto_normalizado=mejor["plate"],
                confianza_ocr=mejor["conf"],
                es_valida=mejor["es_valida"],
                motivo_fallo=mejor["motivo_fallo"],
                t_captura_ms=t_captura_ms,
                t_transmision_ms=t_transmision_ms,
                t_deteccion_ms=t_deteccion_ms,
                t_ocr_ms=mejor["t_ocr_ms"],
            )
        else:
            evaluador.procesar_frame(
                img_original=img_original,
                img_anotada=img,
                bbox=None,
                img_crop=None,
                texto_ocr_crudo="",
                texto_normalizado="",
                confianza_ocr=0.0,
                es_valida=False,
                motivo_fallo="placa_no_detectada",
                t_captura_ms=t_captura_ms,
                t_transmision_ms=t_transmision_ms,
                t_deteccion_ms=t_deteccion_ms,
                t_ocr_ms=0.0,
            )