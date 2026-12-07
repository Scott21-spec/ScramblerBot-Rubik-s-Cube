from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.staticfiles import StaticFiles
from contextlib import asynccontextmanager
import uvicorn
import json
import csv
from datetime import datetime
from time import perf_counter
import asyncio
import aiomqtt
import cv2
import numpy as np
import sys
import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from copy import deepcopy

os.makedirs("capturas", exist_ok=True)
os.makedirs("cap_recon", exist_ok=True)

from reconocimiento_colores import ORDEN_CAPTURA, interpretar_cubo, resumen_prueba_cara
from subir_archivo import abrir_selector_archivos
from generar_movimientos import generar_scramble_aleatorio
from resolver_cubo import resolver_kociemba
from estado_cubo import *
from configuracion_servo import *
from reconocimiento_yolo import modelo_disponible
from dataset_mezclado import (
    OrientacionFisica, cara_y_etiquetas_en_camara, guardar_lote, siguiente_lote
)

### --> CONFIGURACIÓN Y VARIABLES MQTT
BROKER_IP = "127.0.0.1"
BROKER_PORT = 1883
BOT_ID = "bot1"

TOPICO_COMANDOS = f"scramblerbot/{BOT_ID}/comandos"
TOPICO_ESTADO = f"scramblerbot/{BOT_ID}/estado"
TOPICO_IMAGEN = f"scramblerbot/{BOT_ID}/imagen"

mqtt_client = None
evento_ack_mqtt = asyncio.Event()
ultimo_mensaje_mqtt = {}

# Sincronización específica de imágenes.
# No se usa el ACK genérico para decidir que una foto ya está disponible.
eventos_imagen = {}
errores_imagen = {}

# Esperas ACK estrictas usadas SOLO por el recolector de dataset.
# La lógica anterior del proyecto se conserva intacta.
esperas_ack_dataset = []

# Variables globales de control de tareas concurrentes
tarea_proceso_actual = None
cancel_event = None
estado_ajustes = obtener_estado_resuelto()
websocket_interfaz = None

# Estado lógico conocido cuando la propia aplicación ejecutó la mezcla.
# Si es válido, RESOLVER puede trabajar directamente sin volver a usar visión.
estado_seguido = None
solucion_seguida = ""
movimientos_seguidos = []

# Archivos:
HISTORIAL_RESOLVER = Path(__file__).resolve().parent / "archivos" / "historial_resolver.csv"
HISTORIAL_MEZCLAR = HISTORIAL_RESOLVER.with_name("historial_mezclar.csv")

######## ELIMINAR LUEGO CUANDO TENGA EL CUBO MAGNETICO
async def esperar_o_cancelar(segundos: float, cancel_evt: asyncio.Event) -> bool:
    # Pausa corta configurable entre movimientos
    try:
        await asyncio.wait_for(cancel_evt.wait(), timeout=segundos)
        return True   # Se activó la cancelación
    except asyncio.TimeoutError:
        return False  # Se cumplió el tiempo de pausa normal

### --> CICLO DE VIDA DE FASTAPI (MQTT RUNNER)
async def escuchar_mqtt(client: aiomqtt.Client):
    global ultimo_mensaje_mqtt, evento_ack_mqtt, websocket_interfaz
    os.makedirs("capturas", exist_ok=True)
    os.makedirs("cap_recon", exist_ok=True)

    try:
        await client.subscribe(TOPICO_ESTADO)
        # La ESP32 publica cada imagen en:
        # scramblerbot/bot1/imagen/<numero>
        await client.subscribe(f"{TOPICO_IMAGEN}/+")
        async for message in client.messages:
            topic = str(message.topic)
            if message.topic.matches(TOPICO_ESTADO):
                try:
                    payload = json.loads(message.payload.decode())
                except Exception as e:
                    print(f"Estado MQTT inválido: {e}")
                    continue

                ultimo_mensaje_mqtt = payload
                if payload.get("tipo") in (
                    "camara_liberada", "camara_liberar_error",
                    "camara_bloqueada", "camara_bloqueo_error",
                ):
                    print(f"Estado de cámara ESP32: {payload}", flush=True)

                # Si la cámara reporta error, despierta también la espera específica
                if payload.get("tipo") == "foto_error":
                    num = int(payload.get("num_captura", 0) or 0)
                    if num:
                        errores_imagen[num] = payload.get("error", "error_camara")
                        evento = eventos_imagen.get(num)
                        if evento:
                            evento.set()

                # ACK genérico para movimientos/posicionamiento
                evento_ack_mqtt.set()

                # ACK estricto adicional para el recolector de dataset.
                # Evita que, por ejemplo, un foto_ok atrasado sea tomado como
                # movimiento_ok o posicion_ok. No altera las esperas antiguas.
                for espera in list(esperas_ack_dataset):
                    tipo = payload.get("tipo")
                    campos = espera.get("campos", {})
                    if not all(payload.get(k) == v for k, v in campos.items()):
                        continue
                    if tipo in espera.get("tipos_ok", set()):
                        espera["ok"] = True
                        espera["payload"] = payload
                        espera["evento"].set()
                    elif tipo in espera.get("tipos_error", set()):
                        espera["ok"] = False
                        espera["payload"] = payload
                        espera["evento"].set()

            elif topic.startswith(f"{TOPICO_IMAGEN}/"):
                try:
                    num_captura = int(topic.rsplit("/", 1)[1])
                except Exception:
                    print(f"Tópico de imagen inválido: {topic}")
                    continue

                ruta = f"capturas/captura{num_captura}.jpg"

                try:
                    payload_img = bytes(message.payload)
                    with open(ruta, "wb") as f:
                        f.write(payload_img)

                    jpeg_valido = (
                        len(payload_img) >= 4
                        and payload_img[:2] == b"\xff\xd8"
                        and payload_img[-2:] == b"\xff\xd9"
                    )
                    print(
                        f"Imagen {num_captura} guardada: {ruta} "
                        f"({len(payload_img)} bytes) | JPEG válido: {jpeg_valido}"
                    )

                    # FastAPI sirve /capturas por HTTP. El navegador no puede abrir
                    # una ruta local de Python como 'capturas/captura1.jpg'.
                    url_http = f"http://127.0.0.1:8000/capturas/captura{num_captura}.jpg"

                    # Avisar a la interfaz inmediatamente para mostrar la captura
                    if websocket_interfaz is not None:
                        try:
                            await websocket_interfaz.send_text(json.dumps({
                                "tipo": "imagen_capturada",
                                "numero": num_captura,
                                "url": url_http,
                                "bytes": len(payload_img),
                                "jpeg_valido": jpeg_valido
                            }))
                        except Exception as ws_error:
                            print(f"No se pudo actualizar la vista previa: {ws_error}")
                except Exception as e:
                    errores_imagen[num_captura] = f"error_guardando_imagen: {e}"

                evento = eventos_imagen.get(num_captura)
                if evento:
                    evento.set()

    except Exception as e:
        print(f"Error escuchando MQTT: {e}")

@asynccontextmanager
async def lifespan(app: FastAPI):
    global mqtt_client
    print("Conectando al Broker MQTT...")
    try:
        async with aiomqtt.Client(BROKER_IP, BROKER_PORT) as client:
            mqtt_client = client
            print("Conectado al Broker MQTT exitosamente!!!")
            tarea_escuchar = asyncio.create_task(escuchar_mqtt(client))
            yield
            tarea_escuchar.cancel()
    except Exception as e:
        print(f"No se pudo conectar al Broker MQTT: {e}")
        yield

app = FastAPI(lifespan=lifespan)
app.mount("/capturas", StaticFiles(directory="capturas"), name="capturas")
app.mount("/cap_recon", StaticFiles(directory="cap_recon"), name="cap_recon")


### --> FUNCION DE ESPERA Y SINCRONIZACION
async def enviar_comando_y_esperar_ack(payload: dict, cancel_evt: asyncio.Event, timeout: float = 10.0) -> bool:
    # Envia MQTT al ESP32 y espera respuesta
    # True: recibio respuesta
    # False: cancelado o timeout
    global evento_ack_mqtt, ultimo_mensaje_mqtt, mqtt_client
    if not mqtt_client:
        return False

    evento_ack_mqtt.clear()
    ultimo_mensaje_mqtt = {}

    # Enviar comando a la ESP32
    await mqtt_client.publish(TOPICO_COMANDOS, json.dumps(payload))

    tarea_ack = asyncio.create_task(evento_ack_mqtt.wait())
    tarea_cancel = asyncio.create_task(cancel_evt.wait())

    done, pending = await asyncio.wait(
        [tarea_ack, tarea_cancel],
        timeout=timeout,
        return_when=asyncio.FIRST_COMPLETED
    )

    for t in pending:
        t.cancel()

    # Si el usuario presiono DETENER
    if cancel_evt.is_set():
        await mqtt_client.publish(TOPICO_COMANDOS, json.dumps({"accion": "detener"}))
        return False

    # Si la ESP32 respondió dentro del tiempo
    if tarea_ack in done:
        return True

    # Timeout
    await mqtt_client.publish(TOPICO_COMANDOS, json.dumps({"accion": "detener"}))
    return False

async def enviar_comando_dataset_y_esperar_ack(
    payload: dict,
    cancel_evt: asyncio.Event,
    tipos_ok,
    tipos_error=(),
    campos=None,
    timeout: float = 20.0,
) -> bool:
    """ACK estricto usado solo por el modo DATASET MEZCLADO."""
    global mqtt_client, esperas_ack_dataset
    if not mqtt_client:
        return False

    espera = {
        "evento": asyncio.Event(),
        "tipos_ok": set(tipos_ok),
        "tipos_error": set(tipos_error),
        "campos": dict(campos or {}),
        "ok": False,
        "payload": None,
    }
    esperas_ack_dataset.append(espera)
    try:
        await mqtt_client.publish(TOPICO_COMANDOS, json.dumps(payload))
        tarea_ack = asyncio.create_task(espera["evento"].wait())
        tarea_cancel = asyncio.create_task(cancel_evt.wait())
        done, pending = await asyncio.wait(
            [tarea_ack, tarea_cancel],
            timeout=timeout,
            return_when=asyncio.FIRST_COMPLETED
        )
        for t in pending:
            t.cancel()

        if cancel_evt.is_set():
            await mqtt_client.publish(TOPICO_COMANDOS, json.dumps({"accion": "detener"}))
            return False
        if tarea_ack in done:
            return bool(espera.get("ok"))
        return False
    finally:
        if espera in esperas_ack_dataset:
            esperas_ack_dataset.remove(espera)


async def solicitar_foto_y_esperar(num_captura: int, cancel_evt: asyncio.Event, timeout: float = 20.0, *, informar_error: bool = False, cara_lcd: int = 0) -> bool:
    """
    Solicita una foto a la ESP32 y espera específicamente a que el archivo JPEG
    haya llegado por MQTT y se haya guardado en disco.
    """
    global mqtt_client

    if not mqtt_client:
        return False

    evento = asyncio.Event()
    eventos_imagen[num_captura] = evento
    errores_imagen.pop(num_captura, None)

    ruta = f"capturas/captura{num_captura}.jpg"
    try:
        if os.path.exists(ruta):
            os.remove(ruta)
    except Exception:
        pass

    await mqtt_client.publish(
        TOPICO_COMANDOS,
        json.dumps({"accion": "capturar_foto", "num_captura": num_captura, "cara_lcd": cara_lcd})
    )

    tarea_imagen = asyncio.create_task(evento.wait())
    tarea_cancel = asyncio.create_task(cancel_evt.wait())

    done, pending = await asyncio.wait(
        [tarea_imagen, tarea_cancel],
        timeout=timeout,
        return_when=asyncio.FIRST_COMPLETED
    )

    for tarea in pending:
        tarea.cancel()

    try:
        if cancel_evt.is_set():
            await mqtt_client.publish(TOPICO_COMANDOS, json.dumps({"accion": "detener"}))
            return False

        if tarea_imagen not in done:
            print(f"Timeout esperando captura {num_captura}")
            return False

        if num_captura in errores_imagen:
            if informar_error:
                raise RuntimeError(f"Captura {num_captura}: {errores_imagen[num_captura]}")
            print(f"Error captura {num_captura}: {errores_imagen[num_captura]}")
            return False

        return os.path.exists(ruta) and os.path.getsize(ruta) > 4

    finally:
        eventos_imagen.pop(num_captura, None)
        errores_imagen.pop(num_captura, None)


# --> FUNCIONES PRINCIPALES
async def analizar_fotos_escaneo(cancel_evt: asyncio.Event, *, conjunto: bool = False):
    # Popen permite terminar el análisis aun con el bucle Selector de Windows.
    script = Path(__file__).with_name("analizar_escaneo.py")
    comando = [sys.executable, str(script)]
    if conjunto:
        comando.append("--conjunto")
    with tempfile.TemporaryFile(dir=script.parent) as salida:
        proceso = subprocess.Popen(
            comando, stdin=subprocess.DEVNULL, stdout=salida
        )
        try:
            limite = asyncio.get_running_loop().time() + 60
            while proceso.poll() is None:
                if cancel_evt.is_set():
                    return None
                if asyncio.get_running_loop().time() >= limite:
                    raise TimeoutError("El análisis superó 60 segundos.")
                await asyncio.sleep(0.1)
            if proceso.returncode != 0:
                raise RuntimeError("El proceso de visión terminó con error. Revisá la terminal de Python.")
            salida.seek(0)
            return json.load(salida)
        finally:
            if proceso.poll() is None:
                proceso.kill()
                proceso.wait()


async def mostrar_estado_lcd(arriba: str, abajo: str = "", *, temporal: bool = False):
    await mqtt_client.publish(TOPICO_COMANDOS, json.dumps({
        "accion": "lcd_estado", "arriba": arriba, "abajo": abajo, "temporal": temporal
    }))


async def detener_con_error_lcd(cancel_evt: asyncio.Event, error: str):
    comando = {"accion": "detener"}
    if not cancel_evt.is_set():
        comando["error_lcd"] = error
    await mqtt_client.publish(TOPICO_COMANDOS, json.dumps(comando))


async def escanear_seis_caras(websocket: WebSocket, cancel_evt: asyncio.Event, *, conjunto: bool = False):
    """Captura U en automático y conserva sus ajustes para las otras caras."""
    inicio_escaneo = perf_counter()
    orden = list(ORDEN_CAPTURA)
    esperados = {
        "U": "BLANCO", "B": "AZUL", "D": "AMARILLO",
        "F": "VERDE", "L": "NARANJA", "R": "ROJO",
    }

    if not conjunto and not modelo_disponible():
        await websocket.send_text(json.dumps({
            "tipo": "terminal",
            "mensaje": "ERROR: falta modelos/colores_yolo.pt. Copiá allí el best.pt entrenado."
        }))
        return None

    await websocket.send_text(json.dumps({
        "tipo": "vision_inicio",
        "mensaje": "Visión con modelo conjunto de seis fotos." if conjunto else "Visión con YOLO y referencias de centro."
    }))
    await mostrar_estado_lcd("Escaneando...", "Cara 1/6")

    # EXACTAMENTE como v8.3: arrancar automáticos.
    ok_auto = await enviar_comando_dataset_y_esperar_ack(
        {"accion": "vision_liberar_camara"}, cancel_evt,
        ("camara_liberada",), ("camara_liberar_error",), timeout=5.0
    )
    if not ok_auto:
        if cancel_evt.is_set():
            return None
        await websocket.send_text(json.dumps({
            "tipo": "terminal",
            "mensaje": "Modo automático no confirmado. Se probará con los ajustes actuales de la cámara."
        }))

    try:
        for cara_idx, posicion in enumerate(orden):
            if cancel_evt.is_set():
                return None

            await asyncio.sleep(1.50 if cara_idx == 0 else 0.30)

            await websocket.send_text(json.dumps({
                "tipo": "terminal",
                "mensaje": (
                    f"Capturando {cara_idx + 1}/6 -> {posicion}"
                )
            }))

            num_captura = (cara_idx + 1) * 10 + 1
            ok = await solicitar_foto_y_esperar(num_captura, cancel_evt, timeout=20.0, cara_lcd=cara_idx + 1)
            if not ok:
                await websocket.send_text(json.dumps({
                    "tipo": "terminal",
                    "mensaje": f"Error al recibir la cara {posicion}."
                }))
                return None

            if cara_idx == 0:
                # Un JPEG válido puede llegar negro mientras se ajusta la exposición.
                for intento in range(3):
                    gris = cv2.imread(f"capturas/captura{num_captura}.jpg", cv2.IMREAD_GRAYSCALE)
                    if gris is not None:
                        alto, ancho = gris.shape
                        interior = gris[alto // 10:9 * alto // 10, ancho // 10:9 * ancho // 10]
                        if interior.size and np.percentile(interior, 90) >= 20:
                            break
                    if intento == 2 or cancel_evt.is_set():
                        await websocket.send_text(json.dumps({
                            "tipo": "terminal",
                            "mensaje": "La primera foto salió demasiado oscura. Revisá la cámara y repetí el escaneo."
                        }))
                        return None
                    await websocket.send_text(json.dumps({
                        "tipo": "terminal",
                        "mensaje": "La primera foto salió oscura. Repitiendo la toma en automático."
                    }))
                    if await esperar_o_cancelar(0.8, cancel_evt):
                        return None
                    if not await solicitar_foto_y_esperar(num_captura, cancel_evt, timeout=20.0, cara_lcd=1):
                        return None
                ok_lock = await enviar_comando_dataset_y_esperar_ack(
                    {"accion": "vision_bloquear_camara"}, cancel_evt,
                    ("camara_bloqueada",), ("camara_bloqueo_error",), timeout=5.0
                )
                if not ok_lock:
                    if cancel_evt.is_set():
                        return None
                    await websocket.send_text(json.dumps({
                        "tipo": "terminal",
                        "mensaje": "Bloqueo de cámara no confirmado. Se continuará con los ajustes disponibles."
                    }))

                else:
                    await websocket.send_text(json.dumps({
                        "tipo": "terminal",
                        "mensaje": "La ESP32 confirmó el bloqueo de balance de blancos, exposición y ganancia."
                    }))

            if cara_idx < 5:
                ok_pos = await enviar_comando_dataset_y_esperar_ack(
                    {"accion": "siguiente_posicion", "numero_cara": cara_idx + 1},
                    cancel_evt, ("posicion_ok",), ("posicion_error",),
                    campos={"numero_cara": cara_idx + 1},
                    timeout=15.0
                )
                if not ok_pos:
                    await websocket.send_text(json.dumps({
                        "tipo": "terminal",
                        "mensaje": "Error al posicionar la siguiente cara."
                    }))
                    return None

        if cancel_evt.is_set():
            return None

        escaneo_centrado = await _cerrar_ruta_escaneo(cancel_evt)
        tiempo_escaneo_s = round(perf_counter() - inicio_escaneo, 2)
        if cancel_evt.is_set():
            return None

        await websocket.send_text(json.dumps({
            "tipo": "terminal",
            "mensaje": "Se guardaron las seis fotos. Analizando colores."
        }))
        try:
            resultado = await analizar_fotos_escaneo(cancel_evt, conjunto=conjunto)
        except (OSError, RuntimeError, ValueError) as exc:
            await websocket.send_text(json.dumps({
                "tipo": "terminal",
                "mensaje": f"Error analizando las seis fotos: {exc}"
            }))
            return None
        if resultado is None or cancel_evt.is_set():
            return None
        resultado["escaneo_centrado"] = escaneo_centrado
        resultado["tiempo_escaneo_s"] = tiempo_escaneo_s

        sufijo_debug = "conjunto" if conjunto else "yolo_centros"
        if resultado.get("caras"):
            for idx, pos in enumerate(ORDEN_CAPTURA):
                confs = [
                    d.get("confianza", 0.0)
                    for d in resultado.get("detalles", {}).get(pos, [])
                ]
                await websocket.send_text(json.dumps({
                    "tipo": "vision_cara_resultado",
                    "cara": pos,
                    "numero": idx + 1,
                    "modo": resultado.get("metodo"),
                    "detectados": 9,
                    "total": 9,
                    "colores": resultado["caras"][idx],
                    "confianza_minima": min(confs) if confs else None,
                    "confianza_media": (sum(confs) / len(confs)) if confs else None,
                    "debug_url": f"http://127.0.0.1:8000/cap_recon/cara_{pos}_{sufijo_debug}.jpg"
                }))

        await websocket.send_text(json.dumps({
            "tipo": "vision_resultado_cubo",
            "ok": resultado.get("ok", False),
            "metodo": resultado.get("metodo"),
            "centros": resultado.get("centros"),
            "conteos": resultado.get("conteos"),
            "confianza_minima": resultado.get("confianza_minima"),
            "confianza_media": resultado.get("confianza_media"),
            "intentos": resultado.get("intentos", []),
            "error": resultado.get("error")
        }))

        return resultado

    finally:
        if mqtt_client:
            try:
                await mqtt_client.publish(
                    TOPICO_COMANDOS,
                    json.dumps({"accion": "vision_liberar_camara"})
                )
            except Exception:
                pass


# =========================================================================
# [CAMBIO 1 - NUEVO] COMPARACIÓN STICKER POR STICKER (54 STICKERS)
# =========================================================================
_MAPA_COLOR_CANONICO = {
    "BLANCO": "W", "W": "W", "U": "W",
    "AMARILLO": "Y", "Y": "Y", "D": "Y",
    "VERDE": "G", "G": "G", "F": "G",
    "AZUL": "B", "B": "B",
    "ROJO": "R", "R": "R",
    "NARANJA": "O", "O": "O", "L": "O",
}


def normalizar_color_sticker(valor) -> str:
    clave = str(valor or "").strip().upper()
    return _MAPA_COLOR_CANONICO.get(clave, clave)


def comparar_estados_cubo(estado_esperado: dict, estado_escaneado: dict) -> tuple[int, float]:
    coincidentes = 0
    for cara in ("U", "R", "F", "D", "L", "B"):
        stickers_esp = estado_esperado.get(cara, [])
        stickers_esc = estado_escaneado.get(cara, [])
        for idx in range(9):
            c_esp = normalizar_color_sticker(stickers_esp[idx]) if idx < len(stickers_esp) else ""
            c_esc = normalizar_color_sticker(stickers_esc[idx]) if idx < len(stickers_esc) else ""
            if c_esp and c_esp == c_esc:
                coincidentes += 1
    porcentaje = round((coincidentes / 54) * 100, 1)
    return coincidentes, porcentaje
# =========================================================================


# =========================================================================
# [CAMBIO 2 - ACTUALIZADO] GUARDADO DE HISTORIAL CON TIEMPO DE ESCANEO EN MEZCLA
# =========================================================================
def guardar_secuencia(historial: Path, movimientos: list[str], *, tiempos: tuple[float, float] | None = None,
                      tiempo_mezcla: float | None = None, tiempo_escaneo: float | None = None):
    historial.parent.mkdir(parents=True, exist_ok=True)
    cabecera = ("fecha", "movimientos")
    fecha = datetime.now().astimezone().isoformat(timespec="seconds")
    fila = (fecha, " ".join(movimientos))

    cabeceras_anteriores = [list(cabecera)]
    if tiempos is not None:
        cabeceras_anteriores.append([*cabecera, "tiempo_resolucion_s"])
        cabecera_tiempo = (*cabecera, "tiempo_total_anterior_s", "tiempo_escaneo_s", "tiempo_resolucion_s")
        fila = (*fila, "", *(f"{segundos:.2f}" for segundos in tiempos))
    elif tiempo_mezcla is not None:
        cabeceras_anteriores.append([*cabecera, "tiempo_mezcla_s"])
        cabecera_tiempo = (*cabecera, "tiempo_mezcla_s", "tiempo_escaneo_s")
        t_esc_str = f"{tiempo_escaneo:.2f}" if tiempo_escaneo is not None else ""
        fila = (*fila, f"{tiempo_mezcla:.2f}", t_esc_str)
    else:
        cabecera_tiempo = cabecera

    if cabecera_tiempo != cabecera:
        if historial.exists():
            with historial.open(encoding="utf-8", newline="") as archivo:
                lector = csv.reader(archivo)
                encabezado = next(lector, None)
                filas_anteriores = (
                    list(lector) if encabezado in cabeceras_anteriores else None
                )
            if filas_anteriores is not None:
                with tempfile.NamedTemporaryFile(
                    mode="w", encoding="utf-8", newline="", dir=historial.parent, delete=False
                ) as temporal:
                    ruta_temporal = Path(temporal.name)
                try:
                    with ruta_temporal.open("w", encoding="utf-8", newline="") as archivo:
                        escritor = csv.writer(archivo)
                        escritor.writerow(cabecera_tiempo)
                        escritor.writerows(
                            (*anterior, *("" for _ in range(len(cabecera_tiempo) - len(anterior))))
                            for anterior in filas_anteriores
                        )
                        escritor.writerow(fila)
                    ruta_temporal.replace(historial)
                finally:
                    ruta_temporal.unlink(missing_ok=True)
                return
        cabecera = cabecera_tiempo

    with historial.open("a", encoding="utf-8", newline="") as archivo:
        escritor = csv.writer(archivo)
        if archivo.tell() == 0:
            escritor.writerow(cabecera)
        escritor.writerow(fila)
# =========================================================================


async def ejecutar_proceso_resolver(websocket: WebSocket, cancel_evt: asyncio.Event):
    global estado_seguido, solucion_seguida, movimientos_seguidos

    try:
        await mqtt_client.publish(TOPICO_COMANDOS, json.dumps({
            "accion": "configurar_servos",
            "config": cargar_config_servos()
        }))

        # El usuario coloca los centros en la pose inicial antes de Resolver.
        # Una resolución anterior puede haber dejado otro mapa en la ESP32.
        await mqtt_client.publish(
            TOPICO_COMANDOS, json.dumps({"accion": "resetear_orientacion"})
        )

        estado_seguido = None
        solucion_seguida = ""
        movimientos_seguidos = []

        await websocket.send_text(json.dumps({
            "tipo": "movimientos_resolver",
            "datos": ""
        }))

        await websocket.send_text(json.dumps({
            "tipo": "terminal",
            "mensaje": "RESOLVER: escaneando físicamente las 6 caras..."
        }))

        resultado = await escanear_seis_caras(websocket, cancel_evt, conjunto=True)

        if not resultado:
            await detener_con_error_lcd(cancel_evt, "Error de escaneo")
            return

        if not resultado.get("ok"):
            await websocket.send_text(json.dumps({
                "tipo": "terminal",
                "mensaje": (
                    "ERROR de visión: el estado reconocido no es válido. "
                    "No se encontró una lectura válida con respaldo suficiente. Repetí el escaneo."
                )
            }))
            await detener_con_error_lcd(cancel_evt, "Lectura invalida")
            return

        caras = resultado["caras"]
        orden = list(ORDEN_CAPTURA)

        estado_actual = mapear_caras_capturadas(caras, orden)

        await websocket.send_text(json.dumps({
            "tipo": "actualizar_estado_cubo",
            "estado": estado_actual,
            "animar": False
        }))

        confirmacion = asyncio.get_running_loop().create_future()
        websocket.state.confirmacion_resolver = confirmacion
        await mostrar_estado_lcd("Revisar cubo", "Pulsa Resolver")
        tiempo_escaneo = resultado["tiempo_escaneo_s"]
        await websocket.send_text(json.dumps({
            "tipo": "resolver_revision",
            "tiempo_escaneo_s": tiempo_escaneo,
            "mensaje": "Revisá el cubo. Pulsá Resolver para calcular y ejecutar la solución."
        }))
        espera_cancelacion = asyncio.create_task(cancel_evt.wait())
        try:
            await asyncio.wait((confirmacion, espera_cancelacion), return_when=asyncio.FIRST_COMPLETED)
            if cancel_evt.is_set():
                return
        finally:
            espera_cancelacion.cancel()
            confirmacion.cancel()
        websocket.state.confirmacion_resolver = None
        await mostrar_estado_lcd("Calculando", "solucion...")
        solucion = await asyncio.to_thread(
            resolver_kociemba,
            caras,
            orden
        )

        if cancel_evt.is_set():
            return

        if solucion is None:
            await websocket.send_text(json.dumps({
                "tipo": "terminal",
                "mensaje": "Kociemba rechazó el estado reconocido."
            }))
            await detener_con_error_lcd(cancel_evt, "Cubo invalido")
            return

        solucion = solucion.strip()

        await websocket.send_text(json.dumps({
            "tipo": "movimientos_resolver",
            "datos": solucion
        }))

        movimientos = [m for m in solucion.split() if m]

        if movimientos and not resultado.get("escaneo_centrado"):
            await mostrar_estado_lcd("Error de pose", "Cubo sin centrar", temporal=True)
            await websocket.send_text(json.dumps({
                "tipo": "terminal",
                "mensaje": "Para ejecutar la secuencia, cargá el firmware de cierre de escaneo."
            }))
            return

        if not movimientos:
            await websocket.send_text(json.dumps({"tipo": "tiempo_resolver", "tiempo_resolucion_s": 0.0}))
            await mostrar_estado_lcd("Cubo ya resuelto", temporal=True)
            await websocket.send_text(json.dumps({
                "tipo": "terminal",
                "mensaje": "El cubo leído por la cámara ya está resuelto."
            }))
            await websocket.send_text(json.dumps({"tipo": "proceso_completado"}))
            return

        await websocket.send_text(json.dumps({
            "tipo": "terminal",
            "mensaje": "Ejecutando la secuencia confirmada."
        }))

        inicio_movimientos = perf_counter()
        for idx, mov in enumerate(movimientos):
            if cancel_evt.is_set():
                await mqtt_client.publish(
                    TOPICO_COMANDOS,
                    json.dumps({"accion": "detener"})
                )
                return

            ok = await enviar_comando_dataset_y_esperar_ack(
                {"accion": "mover_cubo", "mov": mov, "modo_lcd": "Resolviendo",
                 "paso_lcd": idx + 1, "total_lcd": len(movimientos)},
                cancel_evt, ("movimiento_ok",), ("movimiento_error",),
                campos={"mov": mov},
                timeout=15.0
            )

            if not ok:
                if not cancel_evt.is_set():
                    await websocket.send_text(json.dumps({
                        "tipo": "terminal",
                        "mensaje": f"La ESP32 no confirmó el giro {mov}. Revisá el cubo físico."
                    }))
                await detener_con_error_lcd(cancel_evt, "Error de giro")
                return

            fin_movimiento = perf_counter()
            estado_actual = actualizar_estado(estado_actual, mov)

            await websocket.send_text(json.dumps({
                "tipo": "actualizar_estado_cubo",
                "estado": estado_actual,
                "movimiento": mov,
                "progreso": idx + 1,
                "total": len(movimientos),
                "modo": "resolver",
                "animar": True
            }))

            if idx < len(movimientos) - 1:
                if await esperar_o_cancelar(0.05, cancel_evt):
                    await mqtt_client.publish(
                        TOPICO_COMANDOS,
                        json.dumps({"accion": "detener"})
                    )
                    return

        segundos = round(fin_movimiento - inicio_movimientos, 2)
        await websocket.send_text(json.dumps({
            "tipo": "tiempo_resolver",
            "tiempo_resolucion_s": segundos,
        }))
        try:
            guardar_secuencia(HISTORIAL_RESOLVER, movimientos, tiempos=(tiempo_escaneo, segundos))
        except OSError as exc:
            await websocket.send_text(json.dumps({
                "tipo": "terminal",
                "mensaje": f"No se pudo guardar el historial: {exc}"
            }))

        await mqtt_client.publish(
            TOPICO_COMANDOS,
            json.dumps({"accion": "fin_proceso"})
        )

        if not cancel_evt.is_set() and estado_actual == obtener_estado_resuelto():
            await enviar_comando_dataset_y_esperar_ack(
                {"accion": "celebrar_resolucion"}, cancel_evt,
                ("celebracion_ok",), ("celebracion_error",), timeout=10.0
            )
        if cancel_evt.is_set():
            return

        await websocket.send_text(json.dumps({
            "tipo": "terminal",
            "mensaje": "Proceso de resolución finalizado."
        }))
        await websocket.send_text(json.dumps({"tipo": "proceso_completado"}))

    except Exception as e:
        print(f"Error en proceso resolver: {e}")
        await websocket.send_text(json.dumps({
            "tipo": "terminal",
            "mensaje": f"Error en proceso resolver: {e}"
        }))
        if mqtt_client:
            await detener_con_error_lcd(cancel_evt, "Error resolver")
    finally:
        websocket.state.confirmacion_resolver = None
        try:
            await websocket.send_text(json.dumps({"tipo": "resolver_fin"}))
        except (WebSocketDisconnect, RuntimeError, OSError):
            pass



async def ejecutar_proceso_mezclar(websocket: WebSocket, secuencia: str, cancel_evt: asyncio.Event):
    global estado_seguido, solucion_seguida, movimientos_seguidos
    try:
        await mqtt_client.publish(TOPICO_COMANDOS, json.dumps({
            "accion": "configurar_servos",
            "config": cargar_config_servos()
        }))
        if cancel_evt.is_set():
            return
        await mqtt_client.publish(
            TOPICO_COMANDOS, json.dumps({"accion": "resetear_orientacion"})
        )
        await websocket.send_text(json.dumps({
            "tipo": "terminal",
            "mensaje": "Enviando secuencia de mezcla al ESP32..."
        }))

        estado_actual = obtener_estado_resuelto()
        movimientos = [m for m in secuencia.split() if m]
        ejecutados = []

        # La mezcla de la interfaz siempre parte de un cubo resuelto.
        estado_seguido = deepcopy(estado_actual)
        solucion_seguida = ""
        movimientos_seguidos = []

        inicio_mezcla = perf_counter()
        for idx, mov in enumerate(movimientos):
            if cancel_evt.is_set():
                await websocket.send_text(json.dumps({
                    "tipo": "terminal",
                    "mensaje": "Mezcla detenida por el usuario."
                }))
                await mqtt_client.publish(TOPICO_COMANDOS, json.dumps({"accion": "detener"}))
                return

            ok = await enviar_comando_y_esperar_ack(
                {"accion": "mover_cubo", "mov": mov, "modo_lcd": "Mezclando",
                 "paso_lcd": idx + 1, "total_lcd": len(movimientos)},
                cancel_evt,
                timeout=15.0
            )
            if not ok:
                await websocket.send_text(json.dumps({
                    "tipo": "terminal",
                    "mensaje": "Mezcla interrumpida por el usuario o error."
                }))
                await detener_con_error_lcd(cancel_evt, "Error de giro")
                return

            fin_giro = perf_counter()
            estado_actual = actualizar_estado(estado_actual, mov)
            ejecutados.append(mov)

            # Guardar el estado exacto después de CADA ACK real del ESP32.
            estado_seguido = deepcopy(estado_actual)
            movimientos_seguidos = list(ejecutados)
            solucion_seguida = invertir_secuencia(" ".join(ejecutados))

            await websocket.send_text(json.dumps({
                "tipo": "actualizar_estado_cubo",
                "estado": estado_actual,
                "movimiento": mov,
                "progreso": idx + 1,
                "total": len(movimientos),
                "modo": "mezclar",
                "animar": True
            }))

            if idx < len(movimientos) - 1:
                await websocket.send_text(json.dumps({
                    "tipo": "terminal",
                    "mensaje": "Pausa de 0.05 s entre movimientos..."
                }))
                if await esperar_o_cancelar(0.05, cancel_evt):
                    await websocket.send_text(json.dumps({
                        "tipo": "terminal",
                        "mensaje": "Proceso detenido por el usuario durante la pausa."
                    }))
                    await mqtt_client.publish(TOPICO_COMANDOS, json.dumps({"accion": "detener"}))
                    return

        # =====================================================================
        # [CAMBIO 3 - NUEVO] ORIENTAR BLANCO ARRIBA / VERDE FRENTE, ESCANEAR 6
        # CARAS Y COMPARAR STICKER POR STICKER CONTRA EL ESTADO DEL SOFTWARE
        # =====================================================================
        if ejecutados:
            tiempo_mezcla = round(fin_giro - inicio_mezcla, 2)
            await websocket.send_text(json.dumps({
                "tipo": "tiempo_mezclar", "tiempo_mezcla_s": tiempo_mezcla
            }))

            await websocket.send_text(json.dumps({
                "tipo": "terminal",
                "mensaje": "Orientando cubo con blanco arriba y verde al frente..."
            }))
            ok_orientar = await enviar_comando_dataset_y_esperar_ack(
                {"accion": "orientar_inicial"},
                cancel_evt,
                ("orientar_ok",),
                ("orientar_error",),
                timeout=20.0
            )
            if not ok_orientar:
                if not cancel_evt.is_set():
                    await websocket.send_text(json.dumps({
                        "tipo": "terminal",
                        "mensaje": "Mezcla interrumpida o error orientando el cubo para escaneo."
                    }))
                await detener_con_error_lcd(cancel_evt, "Error orientacion")
                return

            await websocket.send_text(json.dumps({
                "tipo": "terminal",
                "mensaje": "Escaneando las 6 caras para verificar la mezcla..."
            }))
            resultado_scan = await escanear_seis_caras(websocket, cancel_evt, conjunto=True)
            if cancel_evt.is_set():
                return

            tiempo_escaneo_mezcla = None
            if resultado_scan and resultado_scan.get("ok"):
                tiempo_escaneo_mezcla = resultado_scan.get("tiempo_escaneo_s")
                estado_escaneado = mapear_caras_capturadas(
                    resultado_scan["caras"], list(ORDEN_CAPTURA)
                )
                coincidentes, porcentaje = comparar_estados_cubo(
                    estado_actual, estado_escaneado
                )
                await websocket.send_text(json.dumps({
                    "tipo": "terminal",
                    "mensaje": f"Coincidencia al {porcentaje:.1f}%. {coincidentes}/54 stickers coincidentes."
                }))
            else:
                if resultado_scan and resultado_scan.get("tiempo_escaneo_s") is not None:
                    tiempo_escaneo_mezcla = resultado_scan.get("tiempo_escaneo_s")
                await websocket.send_text(json.dumps({
                    "tipo": "terminal",
                    "mensaje": "No se pudo validar la lectura completa de las 6 caras tras la mezcla."
                }))

            try:
                guardar_secuencia(
                    HISTORIAL_MEZCLAR,
                    ejecutados,
                    tiempo_mezcla=tiempo_mezcla,
                    tiempo_escaneo=tiempo_escaneo_mezcla
                )
            except OSError as exc:
                await websocket.send_text(json.dumps({
                    "tipo": "terminal",
                    "mensaje": f"No se pudo guardar el historial de mezclas: {exc}"
                }))
        # =====================================================================

        await mqtt_client.publish(TOPICO_COMANDOS, json.dumps({"accion": "fin_proceso"}))
        await websocket.send_text(json.dumps({"tipo": "proceso_completado"}))

    except Exception as e:
        print(f"Error en proceso mezclar: {e}")
        await websocket.send_text(json.dumps({
            "tipo": "terminal",
            "mensaje": f"Error en proceso mezclar: {e}"
        }))
        if mqtt_client:
            await detener_con_error_lcd(cancel_evt, "Error de mezcla")


async def ejecutar_proceso_capturar(websocket: WebSocket, cancel_evt: asyncio.Event):
    global estado_ajustes
    try:
        await mqtt_client.publish(TOPICO_COMANDOS, json.dumps({
            "accion": "configurar_servos",
            "config": cargar_config_servos()
        }))
        await websocket.send_text(json.dumps({
            "tipo": "terminal",
            "mensaje": "Iniciando escaneo de 6 caras con referencias automáticas de centros..."
        }))

        resultado = await escanear_seis_caras(websocket, cancel_evt, conjunto=True)
        if not resultado:
            await detener_con_error_lcd(cancel_evt, "Error de escaneo")
            return
        if not resultado.get("ok"):
            detalles = " | ".join(
                f"{i.get('metodo')}: {i.get('detalle')}" for i in resultado.get("intentos", [])
            )
            await websocket.send_text(json.dumps({
                "tipo": "terminal",
                "mensaje": f"Escaneo terminado, pero el cubo no es coherente. {detalles or resultado.get('error', '')}"
            }))
            await detener_con_error_lcd(cancel_evt, "Lectura invalida")
            return

        caras = resultado["caras"]
        estado_ajustes = mapear_caras_capturadas(caras, list(ORDEN_CAPTURA))
        await websocket.send_text(json.dumps({
            "tipo": "actualizar_estado_cubo",
            "estado": estado_ajustes,
            "animar": False
        }))

        await mqtt_client.publish(TOPICO_COMANDOS, json.dumps({"accion": "fin_proceso"}))
        await websocket.send_text(json.dumps({
            "tipo": "terminal",
            "mensaje": f"Escaneo completado. Método ganador: {resultado['metodo']}"
        }))
        await websocket.send_text(json.dumps({"tipo": "proceso_completado"}))
    except Exception as e:
        print(f"Error en captura: {e}")
        await websocket.send_text(json.dumps({"tipo": "terminal", "mensaje": f"Error en proceso captura: {e}"}))
        if mqtt_client:
            await detener_con_error_lcd(cancel_evt, "Error de escaneo")

async def ejecutar_prueba_camara(websocket: WebSocket, cancel_evt: asyncio.Event):
    """Prueba una cara: valida JPEG + localización de los 9 facelets. No asigna colores definitivos."""
    try:
        await websocket.send_text(json.dumps({
            "tipo": "terminal",
            "mensaje": "Probando visión: captura + detección geométrica de facelets..."
        }))
        ok = await solicitar_foto_y_esperar(1, cancel_evt, timeout=20.0)
        if not ok:
            await websocket.send_text(json.dumps({
                "tipo": "terminal",
                "mensaje": "No llegó la captura. Revisar ESP32/cámara/MQTT."
            }))
            return

        resultado = await asyncio.to_thread(resumen_prueba_cara, "capturas/captura1.jpg")
        await websocket.send_text(json.dumps({
            "tipo": "vision_prueba_resultado",
            **resultado
        }))
        await websocket.send_text(json.dumps({
            "tipo": "terminal",
            "mensaje": f"Visión OK: {resultado['detectados']}/9 facelets por contorno; modo {resultado['modo']}."
        }))
    except Exception as e:
        print(f"Error en prueba de visión: {e}")
        await websocket.send_text(json.dumps({
            "tipo": "terminal",
            "mensaje": f"Error en prueba de visión: {e}"
        }))


async def _mover_secuencia_dataset(
    websocket: WebSocket,
    secuencia: str,
    estado: dict,
    orientacion: OrientacionFisica,
    cancel_evt: asyncio.Event,
    etapa: str,
):
    """
    Ejecuta movimientos del dataset usando EXACTAMENTE la misma espera MQTT
    que la función MEZCLAR normal, que ya fue validada físicamente.
    """
    movimientos = [m for m in secuencia.split() if m]

    for idx, mov in enumerate(movimientos, start=1):
        if cancel_evt.is_set():
            return False

        # Confirmar el movimiento exacto antes de actualizar las etiquetas.
        ok = await enviar_comando_dataset_y_esperar_ack(
            {"accion": "mover_cubo", "mov": mov},
            cancel_evt, ("movimiento_ok",), ("movimiento_error",),
            campos={"mov": mov},
            timeout=30.0
        )

        if not ok:
            await websocket.send_text(json.dumps({
                "tipo": "terminal",
                "mensaje": (
                    f"DATASET: se detuvo en {mov} durante {etapa}. "
                    f"Movimiento {idx}/{len(movimientos)}."
                )
            }))
            return False

        estado = actualizar_estado(estado, mov)

        if not orientacion.ejecutar_movimiento(mov):
            raise RuntimeError(
                f"No se pudo simular orientación para {mov}"
            )

        await websocket.send_text(json.dumps({
            "tipo": "dataset_progreso",
            "etapa": etapa,
            "actual": idx,
            "total": len(movimientos),
            "movimiento": mov,
        }))

        # Igual que MEZCLAR normal
        if idx < len(movimientos):
            if await esperar_o_cancelar(0.05, cancel_evt):
                return False

    return estado


async def _capturar_lote_dataset(
    websocket: WebSocket,
    lote: int,
    secuencia: str,
    estado_final: dict,
    orientacion: OrientacionFisica,
    cancel_evt: asyncio.Event,
):
    capturas = []

    try:
        for cara_idx in range(6):
            if cancel_evt.is_set():
                return None

            await asyncio.sleep(1.50 if cara_idx == 0 else 0.30)

            cara_logica, etiquetas, indices = cara_y_etiquetas_en_camara(
                estado_final, orientacion
            )

            # 101..106 evita confundir estas fotos con las capturas normales 11..61.
            num_captura = 101 + cara_idx
            await websocket.send_text(json.dumps({
                "tipo": "terminal",
                "mensaje": (
                    f"DATASET lote {lote:04d}: foto {cara_idx+1}/6 | "
                    f"cara lógica {cara_logica} | etiquetas conocidas"
                )
            }))

            ok_foto = await solicitar_foto_y_esperar(num_captura, cancel_evt, timeout=25.0, informar_error=True)
            if not ok_foto:
                raise RuntimeError(f"Foto {cara_idx+1}/6: no se recibió un JPEG válido")

            capturas.append({
                "captura": cara_idx + 1,
                "cara_logica": cara_logica,
                "etiquetas": etiquetas,
                "indices_canonicos": indices,
                "ruta": f"capturas/captura{num_captura}.jpg",
                "orientacion": orientacion.a_dict(),
            })

            # Igual que v8.3: congelar después de U física / primera foto.
            if cara_idx == 0:
                ok_lock = await enviar_comando_dataset_y_esperar_ack(
                    {"accion": "vision_bloquear_camara"},
                    cancel_evt, ("camara_bloqueada",), ("camara_bloqueo_error",),
                    campos={},
                    timeout=5.0
                )
                if not ok_lock:
                    await websocket.send_text(json.dumps({
                        "tipo": "terminal",
                        "mensaje": "DATASET: bloqueo de cámara no confirmado. Se mantienen los ajustes actuales."
                    }))

            if cara_idx < 5:
                numero_cara = cara_idx + 1
                ok_pos = await enviar_comando_dataset_y_esperar_ack(
                    {"accion": "siguiente_posicion", "numero_cara": numero_cara},
                    cancel_evt, ("posicion_ok",), ("posicion_error",),
                    campos={"numero_cara": numero_cara},
                    timeout=30.0
                )
                if not ok_pos:
                    raise RuntimeError(f"Error posicionando foto {cara_idx+2}/6")
                orientacion.paso_scan(numero_cara)

        if not await _cerrar_ruta_escaneo(cancel_evt):
            raise RuntimeError("La ESP32 no confirmó el regreso a la pose inicial del escaneo.")
        orientacion.paso_scan(6)
        return capturas

    finally:
        if mqtt_client:
            try:
                await mqtt_client.publish(
                    TOPICO_COMANDOS,
                    json.dumps({"accion": "vision_liberar_camara"})
                )
            except Exception:
                pass


async def _cerrar_ruta_escaneo(cancel_evt: asyncio.Event) -> bool:
    if cancel_evt.is_set():
        return False
    return await enviar_comando_dataset_y_esperar_ack(
        {"accion": "siguiente_posicion", "numero_cara": 6},
        cancel_evt, ("escaneo_centrado",), ("posicion_error",),
        campos={"numero_cara": 6}, timeout=15.0
    )


async def ejecutar_dataset_mezclado(
    websocket: WebSocket,
    cantidad_lotes: int,
    cancel_evt: asyncio.Event,
):
    """Genera lotes mezclados sin usar YOLO para crear ninguna etiqueta."""
    cantidad_lotes = max(1, min(int(cantidad_lotes), 50))

    # Condición inicial exigida al usuario: ESP32 recién reiniciada, cubo resuelto
    # y orientación física U=Blanco, F=Verde, R=Rojo. Desde aquí seguimos todas
    # las reorientaciones en PC, incluso entre lotes.
    orientacion = OrientacionFisica()
    estado = obtener_estado_resuelto()
    lote = siguiente_lote()

    await mqtt_client.publish(TOPICO_COMANDOS, json.dumps({
        "accion": "configurar_servos",
        "config": cargar_config_servos()
    }))

    await websocket.send_text(json.dumps({
        "tipo": "dataset_inicio",
        "cantidad": cantidad_lotes,
        "primer_lote": lote,
    }))

    completados = 0
    try:
        # El cubo ya está en la pose inicial indicada en la interfaz.
        # Alinear también el mapa U/F/R del firmware antes de moverlo.
        await mqtt_client.publish(
            TOPICO_COMANDOS, json.dumps({"accion": "resetear_orientacion"})
        )
        for indice_lote in range(cantidad_lotes):
            if cancel_evt.is_set():
                break

            ok_auto = await enviar_comando_dataset_y_esperar_ack(
                {"accion": "vision_liberar_camara"},
                cancel_evt, ("camara_liberada",), ("camara_liberar_error",),
                campos={},
                timeout=5.0
            )
            if not ok_auto and not cancel_evt.is_set():
                await websocket.send_text(json.dumps({
                    "tipo": "terminal",
                    "mensaje": "DATASET: modo automático no confirmado. Probando captura con los ajustes actuales."
                }))
            if not await solicitar_foto_y_esperar(100, cancel_evt, timeout=25.0, informar_error=True):
                if cancel_evt.is_set():
                    return
                raise RuntimeError("La cámara no entregó un JPEG válido antes de mezclar")
            if cancel_evt.is_set():
                break

            lote_actual = lote + indice_lote
            secuencia = generar_scramble_aleatorio()
            print(f"DATASET lote {lote_actual}: mezcla {secuencia}", flush=True)
            await websocket.send_text(json.dumps({
                "tipo": "dataset_lote_inicio",
                "lote": lote_actual,
                "numero": indice_lote + 1,
                "total": cantidad_lotes,
                "secuencia": secuencia,
            }))

            estado = obtener_estado_resuelto()
            resultado_estado = await _mover_secuencia_dataset(
                websocket, secuencia, estado, orientacion, cancel_evt, "MEZCLANDO"
            )
            if resultado_estado is False:
                raise RuntimeError("Se interrumpió la mezcla del lote")
            estado = resultado_estado

            estado_mezclado = deepcopy(estado)
            capturas = await _capturar_lote_dataset(
                websocket, lote_actual, secuencia, deepcopy(estado), orientacion, cancel_evt
            )
            if capturas is None:
                raise RuntimeError("Se interrumpió la captura del lote")

            # Volver el ESTADO DE STICKERS a resuelto con la secuencia inversa.
            # No reseteamos la orientación: la seguimos matemáticamente y el
            # firmware también la conserva. Así el siguiente lote puede empezar
            # sin intervención manual.
            inversa = invertir_secuencia(secuencia)
            resultado_estado = await _mover_secuencia_dataset(
                websocket, inversa, estado, orientacion, cancel_evt, "DESHACIENDO MEZCLA"
            )
            if resultado_estado is False:
                raise RuntimeError("No se pudo deshacer la mezcla")
            estado = resultado_estado

            if estado != obtener_estado_resuelto():
                raise RuntimeError(
                    "La simulación lógica no volvió al cubo resuelto; se detiene para no etiquetar mal."
                )

            info = await asyncio.to_thread(
                guardar_lote, lote_actual, secuencia, capturas, estado_mezclado
            )
            ultima_debug = info["capturas"][-1]["debug"]
            await websocket.send_text(json.dumps({
                "tipo": "dataset_lote_guardado",
                "lote": lote_actual,
                "numero": indice_lote + 1,
                "total": cantidad_lotes,
                "muestras": info["muestras"],
                "secuencia": secuencia,
                "debug_url": "http://127.0.0.1:8000/" + ultima_debug.replace("\\", "/"),
            }))

            completados += 1
            await websocket.send_text(json.dumps({
                "tipo": "terminal",
                "mensaje": f"DATASET: lote {lote_actual:04d} terminado y cubo resuelto de nuevo."
            }))

        await websocket.send_text(json.dumps({
            "tipo": "dataset_fin",
            "completados": completados,
            "carpeta": "dataset_yolo_mezclado",
        }))

    except Exception as e:
        await websocket.send_text(json.dumps({
            "tipo": "dataset_error",
            "mensaje": str(e),
        }))
        if mqtt_client:
            await mqtt_client.publish(TOPICO_COMANDOS, json.dumps({"accion": "detener"}))


### --> WEBSOCKET ENDPOINT
@app.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket):
    global tarea_proceso_actual, cancel_event, websocket_interfaz, estado_seguido, solucion_seguida
    await websocket.accept()
    websocket.state.confirmacion_resolver = None
    websocket_interfaz = websocket
    print("--> Interfaz conectada")

    # Al conectar, enviamos los angulos guardados en el archivo a la interfaz
    config_actual = cargar_config_servos()
    await websocket.send_text(json.dumps({
        "tipo": "cargar_servos",
        "config": config_actual
    }))

    if estado_seguido is not None:
        await websocket.send_text(json.dumps({
            "tipo": "estado_resolver_actualizado",
            "estado": estado_seguido,
            "solucion": solucion_seguida
        }))

    try:
        while True:
            data = await websocket.receive_text()
            mensaje = json.loads(data)
            comando = mensaje.get("comando")

            if comando in {"mover_servo", "guardar_servo", "ejecutar_movimiento_ajustes", "resetear_orientacion"}:
                if tarea_proceso_actual and not tarea_proceso_actual.done():
                    await websocket.send_text(json.dumps({
                        "tipo": "terminal", "mensaje": "Terminá o detené el proceso antes de mover o calibrar el robot."
                    }))
                    continue

            # ---------------- MODO RESOLVER ----------------
            if comando == "iniciar_resolver":
                if tarea_proceso_actual and not tarea_proceso_actual.done():
                    await websocket.send_text(
                        json.dumps({"tipo": "terminal", "mensaje": "Ya hay un proceso en ejecución."}))
                    await websocket.send_text(json.dumps({"tipo": "resolver_fin"}))
                    continue
                cancel_event = asyncio.Event()
                tarea_proceso_actual = asyncio.create_task(ejecutar_proceso_resolver(websocket, cancel_event))

            elif comando == "confirmar_resolver":
                confirmacion = websocket.state.confirmacion_resolver
                if confirmacion is not None and not confirmacion.done():
                    confirmacion.set_result(True)

            elif comando in {"ver_historial_resolver", "recibir_resumen_resolver"}:
                filas = []
                try:
                    with HISTORIAL_RESOLVER.open(encoding="utf-8", newline="") as archivo:
                        filas = list(csv.DictReader(archivo))
                except FileNotFoundError:
                    pass
                except OSError as exc:
                    await websocket.send_text(json.dumps({
                        "tipo": "terminal", "mensaje": f"No se pudo abrir el historial: {exc}"
                    }))
                    continue
                await websocket.send_text(json.dumps({
                    "tipo": "historial_resolver",
                    "filas": filas[-1:] if comando == "recibir_resumen_resolver" else filas[::-1],
                }))

            # ---------------- MODO MEZCLAR ----------------
            elif comando == "abrir_explorador":
                contenido = abrir_selector_archivos()
                if contenido:
                    await websocket.send_text(json.dumps({"tipo": "secuencia_leida", "datos": contenido}))
                    await websocket.send_text(
                        json.dumps({"tipo": "preparar_mezcla", "estado": obtener_estado_resuelto()}))
                    await websocket.send_text(
                        json.dumps({"tipo": "terminal", "mensaje": "Archivo cargado correctamente."}))
                else:
                    await websocket.send_text(json.dumps({"tipo": "terminal", "mensaje": "Selección cancelada."}))

            elif comando == "generar_movimientos":
                scramble = generar_scramble_aleatorio()
                await websocket.send_text(json.dumps({"tipo": "secuencia_leida", "datos": scramble}))
                await websocket.send_text(json.dumps({"tipo": "preparar_mezcla", "estado": obtener_estado_resuelto()}))
                await websocket.send_text(json.dumps({"tipo": "terminal", "mensaje": "Secuencia WCA generada."}))

            elif comando == "iniciar_mezclar":
                if tarea_proceso_actual and not tarea_proceso_actual.done():
                    await websocket.send_text(
                        json.dumps({"tipo": "terminal", "mensaje": "Ya hay un proceso en ejecución."}))
                    continue
                secuencia = mensaje.get("secuencia", "")
                cancel_event = asyncio.Event()
                tarea_proceso_actual = asyncio.create_task(ejecutar_proceso_mezclar(websocket, secuencia, cancel_event))

            elif comando in {"ver_historial_mezclar", "recibir_resumen_mezclar"}:
                resumen = comando == "recibir_resumen_mezclar"
                filas = []
                error = ""
                try:
                    with HISTORIAL_MEZCLAR.open(encoding="utf-8", newline="") as archivo:
                        filas = list(csv.DictReader(archivo))
                except FileNotFoundError:
                    pass
                except (OSError, UnicodeError, csv.Error):
                    error = "No se pudo abrir el historial de mezclas."
                await websocket.send_text(json.dumps({
                    "tipo": "historial_mezclar",
                    "resumen": resumen,
                    "filas": filas[-1:] if resumen else filas[::-1],
                    "error": error,
                }))

            # ---------------- MODO AJUSTES ----------------
            elif comando == "mover_servo":
                servo = mensaje.get("servo")
                angulo = mensaje.get("angulo")
                clave = mensaje.get("clave")

                if clave and angulo is not None:
                    config = cargar_config_servos()
                    config[clave] = angulo
                    guardar_config_servos(config)

                # Publicar posicion de calibración por MQTT
                if mqtt_client:
                    await mqtt_client.publish(TOPICO_COMANDOS, json.dumps({
                        "accion": "mover_servo",
                        "servo": servo,
                        "clave": clave,
                        "angulo": angulo
                    }))

                await websocket.send_text(
                    json.dumps({"tipo": "terminal", "mensaje": f"{servo} posicionado a {angulo}°"}))

            elif comando == "guardar_servo":
                clave = mensaje.get("clave")
                angulo = mensaje.get("angulo")

                if clave and angulo is not None:
                    config = cargar_config_servos()
                    config[clave] = angulo
                    guardar_config_servos(config)

                    # Aplicar la nueva calibración en la ESP32 sin reiniciar.
                    if mqtt_client:
                        await mqtt_client.publish(TOPICO_COMANDOS, json.dumps({
                            "accion": "configurar_servos",
                            "config": config
                        }))

            elif comando == "ejecutar_movimiento_ajustes":
                mov = mensaje.get("movimiento")
                scan = mensaje.get("scan")
                if mov:
                    cancel_event = asyncio.Event()
                    await websocket.send_text(json.dumps({
                        "tipo": "terminal",
                        "mensaje": f"Ejecutando movimiento {mov} en ESP32..."
                    }))
                    ok = await enviar_comando_y_esperar_ack({"accion": "mover_cubo", "mov": mov, "ajuste_lcd": True}, cancel_event,
                                                            timeout=15.0)
                    if ok:
                        if scan:
                            global estado_ajustes
                            estado_ajustes = actualizar_estado(estado_ajustes, mov)
                            await websocket.send_text(json.dumps({
                                "tipo": "actualizar_estado_cubo",
                                "estado": estado_ajustes,
                                "movimiento": mov,
                                "modo": "ajustes",
                                "animar": True
                            }))
                        await websocket.send_text(
                            json.dumps({"tipo": "terminal", "mensaje": f"Movimiento {mov} realizado con éxito."}))
            elif comando == "probar_camara":
                if tarea_proceso_actual and not tarea_proceso_actual.done():
                    await websocket.send_text(
                        json.dumps({"tipo": "terminal", "mensaje": "Ya hay un proceso en ejecución."}))
                    continue
                cancel_event = asyncio.Event()
                tarea_proceso_actual = asyncio.create_task(ejecutar_prueba_camara(websocket, cancel_event))

            elif comando == "capturar_cubo":
                if tarea_proceso_actual and not tarea_proceso_actual.done():
                    await websocket.send_text(
                        json.dumps({"tipo": "terminal", "mensaje": "Ya hay un proceso en ejecución."}))
                    continue
                cancel_event = asyncio.Event()
                tarea_proceso_actual = asyncio.create_task(ejecutar_proceso_capturar(websocket, cancel_event))

            elif comando == "iniciar_dataset_mezclado":
                if tarea_proceso_actual and not tarea_proceso_actual.done():
                    await websocket.send_text(json.dumps({
                        "tipo": "terminal", "mensaje": "Ya hay un proceso en ejecución."
                    }))
                    continue
                cantidad = int(mensaje.get("cantidad_lotes", 1) or 1)
                cantidad = max(1, min(cantidad, 50))
                cancel_event = asyncio.Event()
                tarea_proceso_actual = asyncio.create_task(
                    ejecutar_dataset_mezclado(websocket, cantidad, cancel_event)
                )

            # ---------------- COMANDOS GLOBALES ----------------
            elif comando == "detener_proceso":
                if cancel_event:
                    cancel_event.set()
                if mqtt_client:
                    await mqtt_client.publish(TOPICO_COMANDOS, json.dumps({"accion": "detener"}))
                await websocket.send_text(
                    json.dumps({"tipo": "terminal", "mensaje": "STOP. Servos a posición natural."}))

            elif comando == "resetear_orientacion":
                await mqtt_client.publish(TOPICO_COMANDOS, json.dumps({"accion": "resetear_orientacion"}))

    except WebSocketDisconnect:
        print("X-> Interfaz desconectada")
        if websocket_interfaz is websocket:
            websocket_interfaz = None
        if cancel_event:
            cancel_event.set()


if __name__ == "__main__":
    # Configuración del servidor Uvicorn
    config = uvicorn.Config(app=app, host="127.0.0.1", port=8000, loop="asyncio")
    server = uvicorn.Server(config)

    # Forzar el SelectorEventLoop en Windows antes de iniciar Uvicorn
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
        loop = asyncio.WindowsSelectorEventLoopPolicy().new_event_loop()
        asyncio.set_event_loop(loop)
        loop.run_until_complete(server.serve())
    else:
        server.run()