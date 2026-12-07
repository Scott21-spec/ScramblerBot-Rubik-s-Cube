from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from contextlib import asynccontextmanager
import uvicorn
import json
import asyncio
import aiomqtt
import sys
import os
from typing import Optional

from reconocimiento_coloresv2 import reconocer_cubo_completo, verificar_presencia_cubo
from subir_archivo import abrir_selector_archivos
from generar_movimientos import generar_scramble_aleatorio
from resolver_cubo import resolver_kociemba
from estado_cubo import (
    obtener_estado_resuelto,
    mapear_caras_capturadas,
    actualizar_estado
)
from configuracion_servo import cargar_config_servos, guardar_config_servos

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

# Control global de tareas concurrentes y estados
tarea_proceso_actual = None
cancel_event = None
estado_ajustes = obtener_estado_resuelto()
estado_escaneado_resolver = None


# UTILIDAD DE CORRELATIVO CONTINUO PARA CAPTURAS
def obtener_siguiente_numero_captura() -> int:
    """Busca en la carpeta capturas/ el mayor número existente y retorna el siguiente."""
    os.makedirs("capturas", exist_ok=True)
    existentes = []
    for f in os.listdir("capturas"):
        if f.startswith("captura") and (f.endswith(".png") or f.endswith(".jpg")):
            nombre_sin_ext = os.path.splitext(f)[0]
            num_str = nombre_sin_ext.replace("captura", "")
            if num_str.isdigit():
                existentes.append(int(num_str))
    return max(existentes) + 1 if existentes else 1


### --> CICLO DE VIDA DE FASTAPI (MQTT RUNNER)
async def escuchar_mqtt(client: aiomqtt.Client):
    global ultimo_mensaje_mqtt, evento_ack_mqtt
    try:
        await client.subscribe(TOPICO_ESTADO)
        await client.subscribe(f"{TOPICO_IMAGEN}/#")

        async for message in client.messages:
            if message.topic.matches(TOPICO_ESTADO):
                payload = json.loads(message.payload.decode())
                ultimo_mensaje_mqtt = payload
                evento_ack_mqtt.set()

            elif message.topic.matches(f"{TOPICO_IMAGEN}/#") or message.topic.matches(TOPICO_IMAGEN):
                topic_str = str(message.topic)
                if "/" in topic_str:
                    try:
                        num_captura = int(topic_str.split("/")[-1])
                    except ValueError:
                        num_captura = ultimo_mensaje_mqtt.get("num_captura", 1)
                else:
                    num_captura = ultimo_mensaje_mqtt.get("num_captura", 1)

                with open(f"capturas/captura{num_captura}.jpg", "wb") as f:
                    f.write(message.payload)

                ultimo_mensaje_mqtt = {"tipo": "imagen_guardada", "num_captura": num_captura}
                evento_ack_mqtt.set()
    except Exception as e:
        print(f"Error escuchando MQTT: {e}")


@asynccontextmanager
async def lifespan(app: FastAPI):
    global mqtt_client
    print("Conectando al Broker MQTT...")
    try:
        async with aiomqtt.Client(BROKER_IP, BROKER_PORT) as client:
            mqtt_client = client
            print("Conectado al Broker MQTT exitosamente.")
            tarea_escuchar = asyncio.create_task(escuchar_mqtt(client))
            yield
            tarea_escuchar.cancel()
    except Exception as e:
        print(f"No se pudo conectar al Broker MQTT: {e}")
        yield

app = FastAPI(lifespan=lifespan)


### --> FUNCIÓN DE ESPERA Y SINCRONIZACIÓN MQTT FILTRADA
async def enviar_comando_y_esperar_ack(
    payload: dict,
    cancel_evt: asyncio.Event,
    tipo_esperado: Optional[str] = None,
    timeout: float = 15.0
) -> bool:
    global evento_ack_mqtt, ultimo_mensaje_mqtt, mqtt_client
    if not mqtt_client:
        return False

    evento_ack_mqtt.clear()
    ultimo_mensaje_mqtt = {}

    await mqtt_client.publish(TOPICO_COMANDOS, json.dumps(payload))

    loop = asyncio.get_running_loop()
    tiempo_inicio = loop.time()

    while True:
        tiempo_restante = timeout - (loop.time() - tiempo_inicio)
        if tiempo_restante <= 0:
            print(f"Timeout esperando respuesta tipo: {tipo_esperado}")
            await mqtt_client.publish(TOPICO_COMANDOS, json.dumps({"accion": "detener"}))
            return False

        tarea_ack = asyncio.create_task(evento_ack_mqtt.wait())
        tarea_cancel = asyncio.create_task(cancel_evt.wait())

        done, pending = await asyncio.wait(
            [tarea_ack, tarea_cancel],
            timeout=tiempo_restante,
            return_when=asyncio.FIRST_COMPLETED
        )

        for t in pending:
            t.cancel()

        if cancel_evt.is_set():
            await mqtt_client.publish(TOPICO_COMANDOS, json.dumps({"accion": "detener"}))
            return False

        if tarea_ack in done:
            evento_ack_mqtt.clear()
            # Si se requiere un tipo específico de mensaje, verificar coincidencia
            if tipo_esperado:
                tipo_recibido = ultimo_mensaje_mqtt.get("tipo")
                if tipo_recibido == tipo_esperado:
                    return True
                # Si fue un mensaje secundario (ej. imagen previa o foto_ok), se ignora y sigue esperando
            else:
                return True


# ==============================================================================
# PIPELINE DE ESCANEO DE 6 CARAS
# ==============================================================================
async def capturar_y_reconocer_cubo(websocket: WebSocket, cancel_evt: asyncio.Event) -> Optional[dict]:
    orden = ['U', 'B', 'D', 'F', 'R', 'L']
    rutas_fotos = []

    id_inicio = obtener_siguiente_numero_captura()

    await mqtt_client.publish(TOPICO_COMANDOS, json.dumps({
        "accion": "configurar_servos",
        "config": cargar_config_servos()
    }))

    for i in range(6):
        if cancel_evt.is_set():
            return None

        num_captura = id_inicio + i
        ruta_foto = f"capturas/captura{num_captura}.jpg"

        await websocket.send_text(json.dumps({
            "tipo": "terminal",
            "mensaje": f"Capturando cara {i + 1} de 6 (ID #{num_captura})..."
        }))

        # Espera explícita del mensaje "foto_ok" de la ESP32
        ok = await enviar_comando_y_esperar_ack(
            {"accion": "capturar_foto", "num_captura": num_captura},
            cancel_evt,
            tipo_esperado="foto_ok",
            timeout=15.0
        )
        if not ok:
            await websocket.send_text(json.dumps({
                "tipo": "terminal",
                "mensaje": f"Error o cancelación al tomar captura #{num_captura}."
            }))
            return None

        rutas_fotos.append(ruta_foto)

        if i < 5:
            # Espera explícita de "posicion_ok" que envía la ESP32 al terminar los movimientos de servo
            ok_pos = await enviar_comando_y_esperar_ack(
                {"accion": "siguiente_posicion", "numero_cara": i + 1},
                cancel_evt,
                tipo_esperado="posicion_ok",
                timeout=15.0
            )
            if not ok_pos:
                await websocket.send_text(json.dumps({
                    "tipo": "terminal",
                    "mensaje": "Error en posicionamiento mecánico."
                }))
                return None

    if cancel_evt.is_set():
        return None

    await websocket.send_text(json.dumps({
        "tipo": "terminal",
        "mensaje": "Procesando visión por computadora en los 54 stickers..."
    }))

    caras_colores = await asyncio.to_thread(reconocer_cubo_completo, rutas_fotos)

    await enviar_comando_y_esperar_ack(
        {"accion": "resetear_orientacion"},
        cancel_evt,
        tipo_esperado="reset_orientacion_ok",
        timeout=10.0
    )

    estado_normalizado = mapear_caras_capturadas(caras_colores, orden)
    return estado_normalizado


# ==============================================================================
# PROCESOS MODO RESOLVER
# ==============================================================================
async def ejecutar_proceso_escaneo_resolver(websocket: WebSocket, cancel_evt: asyncio.Event):
    global estado_escaneado_resolver
    try:
        await websocket.send_text(json.dumps({"tipo": "terminal", "mensaje": "Iniciando escaneo..."}))
        estado = await capturar_y_reconocer_cubo(websocket, cancel_evt)

        if not estado:
            await mqtt_client.publish(TOPICO_COMANDOS, json.dumps({"accion": "detener"}))
            return

        estado_escaneado_resolver = estado

        await websocket.send_text(json.dumps({
            "tipo": "actualizar_estado_cubo",
            "estado": estado_escaneado_resolver,
            "animar": False
        }))

        await websocket.send_text(json.dumps({
            "tipo": "terminal",
            "mensaje": "Escaneo completado exitosamente. Cubo listo en posición inicial."
        }))

    except Exception as e:
        print(f"Error en escaneo resolver: {e}")
        await websocket.send_text(json.dumps({"tipo": "terminal", "mensaje": f"Error en escaneo: {e}"}))
        await mqtt_client.publish(TOPICO_COMANDOS, json.dumps({"accion": "detener"}))


async def ejecutar_proceso_resolver_movimientos(websocket: WebSocket, cancel_evt: asyncio.Event):
    global estado_escaneado_resolver
    try:
        if not estado_escaneado_resolver:
            await websocket.send_text(json.dumps({
                "tipo": "terminal",
                "mensaje": "Error: No existe un escaneo previo cargado."
            }))
            return

        await websocket.send_text(json.dumps({"tipo": "terminal", "mensaje": "Calculando solución con Kociemba..."}))
        solucion = await asyncio.to_thread(resolver_kociemba, estado_escaneado_resolver)

        if not solucion:
            await websocket.send_text(json.dumps({"tipo": "terminal", "mensaje": "ERROR: No fue posible calcular la solución."}))
            await mqtt_client.publish(TOPICO_COMANDOS, json.dumps({"accion": "detener"}))
            return

        await websocket.send_text(json.dumps({"tipo": "movimientos_resolver", "datos": solucion}))
        await websocket.send_text(json.dumps({"tipo": "terminal", "mensaje": "Ejecutando movimientos de resolución..."}))

        estado_actual = estado_escaneado_resolver
        movimientos = solucion.split()

        for idx, mov in enumerate(movimientos):
            if cancel_evt.is_set():
                await websocket.send_text(json.dumps({"tipo": "terminal", "mensaje": "Ejecución cancelada."}))
                await mqtt_client.publish(TOPICO_COMANDOS, json.dumps({"accion": "detener"}))
                return

            ok = await enviar_comando_y_esperar_ack(
                {"accion": "mover_cubo", "mov": mov},
                cancel_evt,
                tipo_esperado="movimiento_ok",
                timeout=15.0
            )
            if not ok:
                await websocket.send_text(json.dumps({"tipo": "terminal", "mensaje": "Error ejecutando movimiento."}))
                await mqtt_client.publish(TOPICO_COMANDOS, json.dumps({"accion": "detener"}))
                return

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

        await mqtt_client.publish(TOPICO_COMANDOS, json.dumps({"accion": "fin_proceso"}))
        await websocket.send_text(json.dumps({"tipo": "terminal", "mensaje": "¡Cubo resuelto con éxito!"}))
        await websocket.send_text(json.dumps({"tipo": "proceso_completado"}))

    except Exception as e:
        print(f"Error en resolución: {e}")
        await websocket.send_text(json.dumps({"tipo": "terminal", "mensaje": f"Error al resolver: {e}"}))
        await mqtt_client.publish(TOPICO_COMANDOS, json.dumps({"accion": "detener"}))


# ==============================================================================
# PROCESO MODO MEZCLAR
# ==============================================================================
async def ejecutar_proceso_mezclar(websocket: WebSocket, secuencia: str, cancel_evt: asyncio.Event):
    try:
        await mqtt_client.publish(TOPICO_COMANDOS, json.dumps({
            "accion": "configurar_servos",
            "config": cargar_config_servos()
        }))

        num_foto_verif = obtener_siguiente_numero_captura()
        await websocket.send_text(json.dumps({
            "tipo": "terminal",
            "mensaje": f"Verificando presencia del cubo antes de mezclar (ID #{num_foto_verif})..."
        }))

        ok_foto = await enviar_comando_y_esperar_ack(
            {"accion": "capturar_foto", "num_captura": num_foto_verif},
            cancel_evt,
            tipo_esperado="foto_ok",
            timeout=15.0
        )
        if not ok_foto or cancel_evt.is_set():
            return

        ruta_verif = f"capturas/captura{num_foto_verif}.jpg"
        cubo_presente = await asyncio.to_thread(verificar_presencia_cubo, ruta_verif)
        if not cubo_presente:
            await websocket.send_text(json.dumps({
                "tipo": "terminal",
                "mensaje": "ERROR: No se detecta un cubo en el soporte para mezclar."
            }))
            await mqtt_client.publish(TOPICO_COMANDOS, json.dumps({"accion": "detener"}))
            return

        await websocket.send_text(json.dumps({"tipo": "terminal", "mensaje": "Cubo verificado. Enviando secuencia de mezcla..."}))
        estado_esperado = obtener_estado_resuelto()
        movimientos = secuencia.split()

        for idx, mov in enumerate(movimientos):
            if cancel_evt.is_set():
                await websocket.send_text(json.dumps({"tipo": "terminal", "mensaje": "Mezcla cancelada."}))
                await mqtt_client.publish(TOPICO_COMANDOS, json.dumps({"accion": "detener"}))
                return

            ok = await enviar_comando_y_esperar_ack(
                {"accion": "mover_cubo", "mov": mov},
                cancel_evt,
                tipo_esperado="movimiento_ok",
                timeout=15.0
            )
            if not ok:
                await websocket.send_text(json.dumps({"tipo": "terminal", "mensaje": "Error en movimiento de mezcla."}))
                await mqtt_client.publish(TOPICO_COMANDOS, json.dumps({"accion": "detener"}))
                return

            estado_esperado = actualizar_estado(estado_esperado, mov)

            await websocket.send_text(json.dumps({
                "tipo": "actualizar_estado_cubo",
                "estado": estado_esperado,
                "movimiento": mov,
                "progreso": idx + 1,
                "total": len(movimientos),
                "modo": "mezclar",
                "animar": True
            }))

        await websocket.send_text(json.dumps({
            "tipo": "terminal",
            "mensaje": "Movimientos completados. Reseteando a posición inicial e iniciando verificación..."
        }))

        await enviar_comando_y_esperar_ack(
            {"accion": "resetear_orientacion"},
            cancel_evt,
            tipo_esperado="reset_orientacion_ok",
            timeout=10.0
        )

        estado_escaneado = await capturar_y_reconocer_cubo(websocket, cancel_evt)
        if not estado_escaneado:
            await mqtt_client.publish(TOPICO_COMANDOS, json.dumps({"accion": "detener"}))
            return

        errores = []
        for cara in ['U', 'L', 'F', 'R', 'B', 'D']:
            for i in range(9):
                color_leido = estado_escaneado[cara][i]
                color_esperado = estado_esperado[cara][i]
                if color_leido != color_esperado:
                    errores.append(f"Cara {cara} - Sticker {i+1}: leído '{color_leido}', esperado '{color_esperado}'")

        await websocket.send_text(json.dumps({
            "tipo": "actualizar_estado_cubo",
            "estado": estado_escaneado,
            "animar": False
        }))

        if not errores:
            msg_resultado = "✅ ¡VERIFICACIÓN EXITOSA! El cubo se mezcló correctamente al 100%."
        else:
            msg_resultado = f"⚠️ SE ENCONTRARON {len(errores)} DISCREPANCIAS:\n" + "\n".join(errores[:5])

        await mqtt_client.publish(TOPICO_COMANDOS, json.dumps({"accion": "fin_proceso"}))
        await websocket.send_text(json.dumps({"tipo": "terminal", "mensaje": msg_resultado}))
        await websocket.send_text(json.dumps({"tipo": "proceso_completado"}))

    except Exception as e:
        print(f"Error en proceso mezcla: {e}")
        await websocket.send_text(json.dumps({"tipo": "terminal", "mensaje": f"Error en mezcla: {e}"}))
        await mqtt_client.publish(TOPICO_COMANDOS, json.dumps({"accion": "detener"}))


# ==============================================================================
# PROCESO MODO AJUSTES
# ==============================================================================
async def ejecutar_proceso_capturar(websocket: WebSocket, cancel_evt: asyncio.Event):
    global estado_ajustes
    try:
        estado = await capturar_y_reconocer_cubo(websocket, cancel_evt)
        if not estado:
            await mqtt_client.publish(TOPICO_COMANDOS, json.dumps({"accion": "detener"}))
            return

        estado_ajustes = estado
        await websocket.send_text(json.dumps({
            "tipo": "actualizar_estado_cubo",
            "estado": estado_ajustes,
            "animar": False
        }))

        await mqtt_client.publish(TOPICO_COMANDOS, json.dumps({"accion": "fin_proceso"}))
        await websocket.send_text(json.dumps({"tipo": "terminal", "mensaje": "Escaneo completado en Ajustes."}))
        await websocket.send_text(json.dumps({"tipo": "proceso_completado"}))

    except Exception as e:
        print(f"Error en proceso captura ajustes: {e}")
        await websocket.send_text(json.dumps({"tipo": "terminal", "mensaje": f"Error en captura: {e}"}))
        await mqtt_client.publish(TOPICO_COMANDOS, json.dumps({"accion": "detener"}))


# ==============================================================================
# ENDPOINT WEBSOCKET PRINCIPAL
# ==============================================================================
@app.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket):
    global tarea_proceso_actual, cancel_event
    await websocket.accept()
    print("--> Interfaz conectada")

    config_actual = cargar_config_servos()
    await websocket.send_text(json.dumps({
        "tipo": "cargar_servos",
        "config": config_actual
    }))

    try:
        while True:
            data = await websocket.receive_text()
            mensaje = json.loads(data)
            comando = mensaje.get("comando")

            if comando == "iniciar_escaneo":
                if tarea_proceso_actual and not tarea_proceso_actual.done():
                    await websocket.send_text(json.dumps({"tipo": "terminal", "mensaje": "Ya hay un proceso en ejecución."}))
                    continue
                cancel_event = asyncio.Event()
                tarea_proceso_actual = asyncio.create_task(ejecutar_proceso_escaneo_resolver(websocket, cancel_event))

            elif comando == "iniciar_resolver":
                if tarea_proceso_actual and not tarea_proceso_actual.done():
                    await websocket.send_text(json.dumps({"tipo": "terminal", "mensaje": "Ya hay un proceso en ejecución."}))
                    continue
                cancel_event = asyncio.Event()
                tarea_proceso_actual = asyncio.create_task(ejecutar_proceso_resolver_movimientos(websocket, cancel_event))

            elif comando == "ver_historial_resolver":
                await websocket.send_text(json.dumps({"tipo": "terminal", "mensaje": "Abriendo historial de resoluciones..."}))

            elif comando == "recibir_resumen_resolver":
                await websocket.send_text(json.dumps({"tipo": "terminal", "mensaje": "Abriendo resumen..."}))

            elif comando == "abrir_explorador":
                contenido = abrir_selector_archivos()
                if contenido:
                    await websocket.send_text(json.dumps({"tipo": "secuencia_leida", "datos": contenido}))
                    await websocket.send_text(json.dumps({"tipo": "preparar_mezcla", "estado": obtener_estado_resuelto()}))
                    await websocket.send_text(json.dumps({"tipo": "terminal", "mensaje": "Archivo cargado correctamente."}))
                else:
                    await websocket.send_text(json.dumps({"tipo": "terminal", "mensaje": "Selección cancelada."}))

            elif comando == "generar_movimientos":
                scramble = generar_scramble_aleatorio()
                await websocket.send_text(json.dumps({"tipo": "secuencia_leida", "datos": scramble}))
                await websocket.send_text(json.dumps({"tipo": "preparar_mezcla", "estado": obtener_estado_resuelto()}))
                await websocket.send_text(json.dumps({"tipo": "terminal", "mensaje": "Secuencia WCA generada."}))

            elif comando == "iniciar_mezclar":
                if tarea_proceso_actual and not tarea_proceso_actual.done():
                    await websocket.send_text(json.dumps({"tipo": "terminal", "mensaje": "Ya hay un proceso en ejecución."}))
                    continue
                secuencia = mensaje.get("secuencia", "")
                cancel_event = asyncio.Event()
                tarea_proceso_actual = asyncio.create_task(ejecutar_proceso_mezclar(websocket, secuencia, cancel_event))

            elif comando == "ver_historial_mezclar":
                await websocket.send_text(json.dumps({"tipo": "terminal", "mensaje": "Abriendo historial de mezclas..."}))

            elif comando == "recibir_resumen_mezclar":
                await websocket.send_text(json.dumps({"tipo": "terminal", "mensaje": "Abriendo resumen..."}))

            elif comando == "mover_servo":
                servo = mensaje.get("servo")
                angulo = mensaje.get("angulo")
                clave = mensaje.get("clave")

                if clave and angulo is not None:
                    config = cargar_config_servos()
                    config[clave] = angulo
                    guardar_config_servos(config)

                if mqtt_client:
                    await mqtt_client.publish(TOPICO_COMANDOS, json.dumps({
                        "accion": "mover_servo",
                        "servo": servo,
                        "clave": clave,
                        "angulo": angulo
                    }))

                await websocket.send_text(json.dumps({"tipo": "terminal", "mensaje": f"{servo} posicionado a {angulo}°"}))

            elif comando == "guardar_servo":
                clave = mensaje.get("clave")
                angulo = mensaje.get("angulo")

                if clave and angulo is not None:
                    config = cargar_config_servos()
                    config[clave] = angulo
                    guardar_config_servos(config)

            elif comando == "ejecutar_movimiento_ajustes":
                mov = mensaje.get("movimiento")
                scan = mensaje.get("scan")
                if mov:
                    cancel_event = asyncio.Event()
                    await websocket.send_text(json.dumps({
                        "tipo": "terminal",
                        "mensaje": f"Ejecutando movimiento {mov} en ESP32..."
                    }))
                    ok = await enviar_comando_y_esperar_ack(
                        {"accion": "mover_cubo", "mov": mov},
                        cancel_event,
                        tipo_esperado="movimiento_ok",
                        timeout=15.0
                    )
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
                        await websocket.send_text(json.dumps({"tipo": "terminal", "mensaje": f"Movimiento {mov} realizado con éxito."}))

            elif comando == "capturar_cubo":
                if tarea_proceso_actual and not tarea_proceso_actual.done():
                    await websocket.send_text(json.dumps({"tipo": "terminal", "mensaje": "Ya hay un proceso en ejecución."}))
                    continue
                cancel_event = asyncio.Event()
                tarea_proceso_actual = asyncio.create_task(ejecutar_proceso_capturar(websocket, cancel_event))

            elif comando == "detener_proceso":
                if cancel_event:
                    cancel_event.set()
                if mqtt_client:
                    await mqtt_client.publish(TOPICO_COMANDOS, json.dumps({"accion": "detener"}))
                await websocket.send_text(json.dumps({"tipo": "terminal", "mensaje": "STOP. Servos a posición natural."}))

            elif comando == "resetear_orientacion":
                await mqtt_client.publish(TOPICO_COMANDOS, json.dumps({"accion": "resetear_orientacion"}))

    except WebSocketDisconnect:
        print("X-> Interfaz desconectada")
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