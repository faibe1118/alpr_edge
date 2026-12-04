# ALPR Edge

Sistema de reconocimiento automático de placas vehiculares usando una ESP32-CAM, procesamiento local y una interfaz web para monitoreo, pruebas de campo e historial.

## Características

- Recepción de imágenes desde una ESP32-CAM.
- Detección de placas mediante un modelo ONNX.
- Lectura OCR con `fast-plate-ocr`.
- Normalización de placas colombianas de carro y motocicleta.
- Consulta de placas autorizadas en SQLite.
- Consenso entre múltiples frames para evitar lecturas duplicadas.
- Registro de latencia de procesamiento.
- Dashboard con estado de cámara, procesador y detecciones recientes.
- Modo de pruebas de campo con ROI, consenso y evidencias.
- Historial unificado de detecciones normales y pruebas de campo.
- Guardado de una sola imagen representativa por detección normal.
- Retención máxima de 25 detecciones normales.
- Evidencias ampliables desde la interfaz web.
- Exportación de resultados de pruebas a CSV.

## Arquitectura

```text
ESP32-CAM
    │
    │  POST /upload con imagen JPEG
    ▼
FastAPI
    │
    ├── Detector de placas ONNX
    ├── OCR de placas
    ├── Normalización y consenso
    ├── Consulta SQLite
    └── Generación de evidencias
         │
         ▼
    Dashboard web
```

## Requisitos

### Ejecución con Docker

- Docker.
- Docker Compose.
- Una ESP32-CAM configurada para enviar imágenes al servidor.

### Ejecución local

- Python 3.10 o superior.
- Dependencias de `requirements.txt`.
- Modelo ONNX disponible en:

```text
models/plate_detector/detector-placas-colombia.onnx
```

## Ejecución con Docker

Construir e iniciar el backend:

```bash
docker compose up -d --build
```

Ver los logs:

```bash
docker compose logs -f alpr-api
```

Detener los servicios:

```bash
docker compose down
```

La aplicación estará disponible en:

```text
http://localhost:8000
```

## Ejecución local

Crear y activar un entorno virtual:

```bash
python3 -m venv .venv
source .venv/bin/activate
```

Instalar las dependencias:

```bash
pip install -r requirements.txt
```

Iniciar el servidor:

```bash
uvicorn main:app --host 0.0.0.0 --port 8000
```

Para una instalación orientada a Raspberry Pi se puede revisar:

```text
requirements-rpi.txt
```

## Interfaz web

### Dashboard

```text
/
```

Incluye:

- Estado de la cámara.
- Estado del procesador.
- Stream de video.
- Resumen de detecciones.
- Última detección.
- Latencia promedio.
- Detecciones recientes.

La cámara se considera conectada cuando el servidor recibe un frame dentro del intervalo configurado. Si no hay comunicación, la interfaz muestra `SIN SEÑAL` y oculta la imagen anterior.

### Pruebas de campo

```text
/pruebas
```

Permite activar o pausar el modo de pruebas, observar la ROI, evaluar el consenso de lecturas y guardar evidencias originales y recortes de placa.

### Historial

```text
/historial
```

Muestra en una sola página:

- Detecciones normales.
- Casos de pruebas de campo.
- Confianza OCR.
- Latencia.
- Fecha y hora.
- Evidencia original.
- Recorte de placa cuando está disponible.

Las imágenes pueden abrirse desde miniaturas dentro de la página.

### Acerca de

```text
/acerca
```

Muestra información general del proyecto, tecnologías y modelos utilizados.

## Endpoints principales

| Método | Ruta | Descripción |
|---|---|---|
| `POST` | `/upload` | Recibe una imagen JPEG desde la ESP32-CAM. |
| `GET` | `/stream` | Stream normal con detecciones. |
| `GET` | `/stream_pruebas` | Stream anotado para pruebas de campo. |
| `GET` | `/api/dashboard` | Datos del dashboard. |
| `GET` | `/api/pruebas` | Estado y casos de pruebas. |
| `POST` | `/pruebas/toggle` | Activa o pausa el modo pruebas. |
| `GET` | `/pruebas/estado` | Estado básico del evaluador. |
| `GET` | `/pruebas/exportar` | Exporta resultados a CSV. |
| `GET` | `/api/historial` | Historial normal y de pruebas. |
| `GET` | `/metricas` | Métricas generales del procesamiento. |

## Comunicación con la ESP32-CAM

El servidor espera una petición `multipart/form-data` con el campo:

```text
file
```

Opcionalmente, la cámara puede enviar el tiempo de captura mediante el header:

```text
X-Capture-Ms: 42.5
```

La URL configurada en el firmware debe apuntar a:

```text
http://IP_DEL_SERVIDOR:8000/upload
```

El firmware se encuentra en:

```text
firmware/esp32_cam_alpr/esp32_cam_alpr.ino
```

## Consenso y duplicados

En modo normal, las lecturas se agrupan por similitud y se confirma una detección cuando se alcanza el número configurado de frames de consenso.

Después de confirmar una placa, se aplica un cooldown para no registrar nuevamente el mismo vehículo mientras continúa visible.

La imagen guardada para el historial normal es la de mayor confianza OCR dentro del grupo confirmado.

## Almacenamiento

### Base de datos

```text
alpr_edge.db
```

Tablas principales:

- `autorizados`: placas permitidas.
- `historial_lecturas`: detecciones normales.
- `pruebas_campo`: resultados de pruebas de campo.

### Evidencias de pruebas

```text
evidencias/
```

Contiene imágenes originales y recortes asociados a los casos de pruebas.

### Evidencias normales

```text
evidencias_normales/
```

Contiene una imagen representativa por detección normal. El sistema conserva como máximo las 25 detecciones normales más recientes.

### Imágenes temporales

```text
output_images/
```

Contiene los frames actuales utilizados por los streams MJPEG. Estos archivos se sobrescriben y no representan un historial permanente.

## Modelos

El detector principal se encuentra en:

```text
models/plate_detector/detector-placas-colombia.onnx
```

También se incluye una versión `.pt` del detector:

```text
models/plate_detector/detector-placas-colombia.pt
```

El OCR utiliza el modelo configurado por `fast-plate-ocr` en `modelo/procesamiento.py`.

## Estructura del proyecto

```text
alpr_edge/
├── main.py
├── alpr_edge.db
├── docker-compose.yml
├── Dockerfile
├── requirements.txt
├── requirements-rpi.txt
├── cargar_csv.py
├── firmware/
│   └── esp32_cam_alpr/
├── modelo/
│   ├── database.py
│   ├── evaluador.py
│   └── procesamiento.py
├── models/
├── templates/
├── static/
├── evidencias/
├── evidencias_normales/
├── output_images/
└── README.md
```

## Cargar placas autorizadas

Las placas autorizadas se almacenan en SQLite. El archivo de referencia es:

```text
placas_autorizadas.csv
```

El script disponible para cargar datos es:

```bash
python cargar_csv.py
```

## Notas de producción

- No exponer el puerto del servidor a Internet sin autenticación o una capa de proxy segura.
- Mantener protegidos los archivos de modelos, la base de datos y las evidencias.
- Revisar el espacio disponible en la Raspberry Pi.
- El sistema conserva automáticamente solo las últimas 25 detecciones normales, pero mantiene los casos de pruebas de campo.
- Para cambios en el código ejecutado con Docker, reconstruir la imagen con `docker compose up -d --build`.
