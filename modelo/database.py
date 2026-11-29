import sqlite3
import os
import time
import difflib
from collections import Counter
from typing import Optional

DB_PATH = "alpr_edge.db"
COOLDOWN_SEGUNDOS = 5
FRAMES_PARA_CONSENSO = 4  # Cuántas fotos necesita ver de la misma placa para decidir

# Memoria RAM
cooldown_placas = {}  # { "ABC12G": timestamp }
buffer_activo = {}    # { "ABC12G": {"lecturas": ["ABC126", "ABC12G..."], "ultima_vez": timestamp} }

def inicializar_bd():
    """Crea las tablas e inyecta datos de prueba si no existen."""
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    
    # Tabla de vehículos autorizados
    c.execute('''CREATE TABLE IF NOT EXISTS autorizados (placa TEXT PRIMARY KEY)''')
    
    # Tabla de registros (historial para métricas)
    c.execute('''CREATE TABLE IF NOT EXISTS historial_lecturas 
                 (id INTEGER PRIMARY KEY AUTOINCREMENT, 
                  placa TEXT, 
                  estado TEXT, 
                  latencia_ms REAL,
                  confianza_ocr REAL,
                  timestamp DATETIME DEFAULT CURRENT_TIMESTAMP)''')

    # Migración para instalaciones existentes creadas antes de guardar confianza OCR.
    columnas = {row[1] for row in c.execute("PRAGMA table_info(historial_lecturas)")}
    if "confianza_ocr" not in columnas:
        c.execute("ALTER TABLE historial_lecturas ADD COLUMN confianza_ocr REAL")
    
    c.execute('''CREATE TABLE IF NOT EXISTS pruebas_campo
                 (id INTEGER PRIMARY KEY AUTOINCREMENT,
                  id_caso TEXT UNIQUE,
                  timestamp DATETIME DEFAULT CURRENT_TIMESTAMP,
                  texto_ocr_crudo TEXT,
                  texto_normalizado TEXT,
                  confianza_ocr REAL,
                  decision TEXT,
                  motivo_no_concluyente TEXT,
                  t_captura_ms REAL,
                  t_transmision_ms REAL,
                  t_deteccion_ms REAL,
                  t_ocr_ms REAL,
                  t_consulta_ms REAL,
                  t_decision_ms REAL,
                  t_total_ms REAL,
                  img_original TEXT,
                  img_recorte TEXT)''')

    # Insertar placas de prueba simuladas
    placas_prueba = [('ABC12G',), ('XYZ987',), ('MOT01A',)]
    c.executemany("INSERT OR IGNORE INTO autorizados (placa) VALUES (?)", placas_prueba)
    
    conn.commit()
    conn.close()

def consultar_autorizacion(placa: str):
    """Consulta rápida para la interfaz de video, sin guardar en DB."""
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("SELECT 1 FROM autorizados WHERE placa = ?", (placa,))
    es_autorizada = c.fetchone() is not None
    conn.close()
    return "REGISTRADA" if es_autorizada else "NO REGISTRADA"

def son_similares(str1, str2):
    """Retorna True si los textos son iguales o tienen máximo 1 carácter de diferencia."""
    # ratio() > 0.8 cubre placas de 6 caracteres con 1 error (5/6 = 0.83)
    return difflib.SequenceMatcher(None, str1, str2).ratio() > 0.8

def registrar_metrica_con_consenso(placa_leida: str, latencia_ms: float, confianza_ocr: Optional[float] = None):
    """
    Acumula lecturas y guarda en la base de datos solo la más repetida,
    evitando registros basura del primer fotograma.
    """
    tiempo_actual = time.time()
    
    # 1. LIMPIEZA DE MEMORIA (Garbage Collection)
    # Evita que la RAM de la Raspberry Pi se llene con el paso de las horas
    llaves_viejas = [k for k, v in cooldown_placas.items() if (tiempo_actual - v) > COOLDOWN_SEGUNDOS]
    for k in llaves_viejas: del cooldown_placas[k]

    # 2. VERIFICAR COOLDOWN (¿Ya la procesamos hace poco?)
    for placa_guardada in cooldown_placas.keys():
        if son_similares(placa_leida, placa_guardada):
            cooldown_placas[placa_guardada] = tiempo_actual # Renovar cooldown
            return None # Ignorar lectura

    # 3. GESTIÓN DEL BUFFER DE CONSENSO
    llave_buffer = None
    for placa_en_buffer in buffer_activo.keys():
        if son_similares(placa_leida, placa_en_buffer):
            llave_buffer = placa_en_buffer
            break
            
    if llave_buffer:
        # Añadir al expediente existente
        buffer_activo[llave_buffer]["lecturas"].append(placa_leida)
        buffer_activo[llave_buffer]["confianzas"].append(confianza_ocr)
        buffer_activo[llave_buffer]["ultima_vez"] = tiempo_actual
        
        # Si ya reunimos suficientes fotogramas, tomamos la decisión final
        if len(buffer_activo[llave_buffer]["lecturas"]) >= FRAMES_PARA_CONSENSO:
            # Obtener el texto que más se repitió (La Moda)
            conteo = Counter(buffer_activo[llave_buffer]["lecturas"])
            placa_ganadora = conteo.most_common(1)[0][0]
            
            # Consultar y Guardar el ganador oficial en SQLite
            estado_oficial = consultar_autorizacion(placa_ganadora)
            
            conn = sqlite3.connect(DB_PATH)
            c = conn.cursor()
            confianzas = [c for c in buffer_activo[llave_buffer]["confianzas"] if c is not None]
            confianza_final = sum(confianzas) / len(confianzas) if confianzas else None
            c.execute("INSERT INTO historial_lecturas (placa, estado, latencia_ms, confianza_ocr) VALUES (?, ?, ?, ?)",
                      (placa_ganadora, estado_oficial, latencia_ms, confianza_final))
            conn.commit()
            conn.close()
            
            # Pasar al cooldown y destruir el buffer
            cooldown_placas[placa_ganadora] = tiempo_actual
            del buffer_activo[llave_buffer]
            
            return placa_ganadora # Retornamos la placa por si sirve para depurar
            
    else:
        # Es totalmente nueva, crear su primer expediente
        buffer_activo[placa_leida] = {
            "lecturas": [placa_leida],
            "confianzas": [confianza_ocr],
            "ultima_vez": tiempo_actual
        }
    
    return None

# ================= FUNCIONES PARA MODO PRUEBAS =================

def guardar_prueba_campo(datos: dict) -> str:
    """Inserta un caso evaluado en pruebas_campo y retorna el id_caso asignado (ej. C001)."""
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()

    c.execute("SELECT COALESCE(MAX(id), 0) + 1 FROM pruebas_campo")
    siguiente_num = c.fetchone()[0]
    id_caso = datos.get("id_caso") or f"C{siguiente_num:03d}"

    c.execute(
        """INSERT INTO pruebas_campo (
            id_caso, texto_ocr_crudo, texto_normalizado, confianza_ocr,
            decision, motivo_no_concluyente,
            t_captura_ms, t_transmision_ms, t_deteccion_ms,
            t_ocr_ms, t_consulta_ms, t_decision_ms, t_total_ms,
            img_original, img_recorte
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            id_caso,
            datos["texto_ocr_crudo"],
            datos["texto_normalizado"],
            datos["confianza_ocr"],
            datos["decision"],
            datos["motivo_no_concluyente"],
            datos["t_captura_ms"],
            datos["t_transmision_ms"],
            datos["t_deteccion_ms"],
            datos["t_ocr_ms"],
            datos["t_consulta_ms"],
            datos["t_decision_ms"],
            datos["t_total_ms"],
            datos["img_original"],
            datos["img_recorte"],
        ),
    )
    conn.commit()
    conn.close()
    return id_caso


def obtener_pruebas_campo():
    """Retorna columnas y filas de pruebas_campo ordenadas por ID para exportar CSV."""
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute(
        """SELECT id_caso, timestamp, texto_ocr_crudo, texto_normalizado, confianza_ocr,
                  decision, motivo_no_concluyente,
                  t_captura_ms, t_transmision_ms, t_deteccion_ms,
                  t_ocr_ms, t_consulta_ms, t_decision_ms, t_total_ms,
                  img_original, img_recorte
           FROM pruebas_campo
           ORDER BY id ASC"""
    )
    columnas = [desc[0] for desc in c.description]
    filas = c.fetchall()
    conn.close()
    return columnas, filas


def contar_pruebas_campo() -> int:
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("SELECT COUNT(*) FROM pruebas_campo")
    total = c.fetchone()[0]
    conn.close()
    return total