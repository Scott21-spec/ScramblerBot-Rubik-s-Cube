from __future__ import annotations

from itertools import combinations
from pathlib import Path
from typing import Dict, List, Any, Tuple

import cv2
import numpy as np
import kociemba
from ultralytics import YOLO

from reconocimiento_colores import (
    _detectar_facelets, ORDEN_CAPTURA, ORIENTACIONES, POSICION_A_COLOR_UI,
    analizar_cara, _costo_bgr_fijo, _costo_hsv_fijo
)

COLORES = ["Blanco", "Amarillo", "Rojo", "Naranja", "Verde", "Azul"]
MODELO_PATH = Path(__file__).resolve().parent / "modelos" / "colores_yolo.pt"
UMBRAL_CONFIANZA = 0.85
TAM_IMAGEN = 160

_modelo = None


def modelo_disponible() -> bool:
    return MODELO_PATH.exists()


def obtener_modelo():
    global _modelo
    if _modelo is None:
        if not MODELO_PATH.exists():
            raise FileNotFoundError(
                f"No se encontró el modelo YOLO: {MODELO_PATH}. "
                "Copiá tu best.pt entrenado como modelos/colores_yolo.pt"
            )
        _modelo = YOLO(str(MODELO_PATH))
    return _modelo


def _recortar_sticker(img: np.ndarray, c: dict) -> np.ndarray:
    h, w = img.shape[:2]
    rx = max(8, int(c["w"] * 0.34))
    ry = max(8, int(c["h"] * 0.34))
    cx = int(round(c["cx"]))
    cy = int(round(c["cy"]))

    x0 = max(0, cx-rx); x1 = min(w, cx+rx+1)
    y0 = max(0, cy-ry); y1 = min(h, cy+ry+1)
    crop = img[y0:y1, x0:x1]
    if crop.size == 0:
        raise ValueError("Recorte vacío de sticker")

    ch, cw = crop.shape[:2]
    lado = max(ch, cw)
    canvas = np.zeros((lado, lado, 3), dtype=np.uint8)
    oy = (lado-ch)//2
    ox = (lado-cw)//2
    canvas[oy:oy+ch, ox:ox+cw] = crop
    return cv2.resize(canvas, (TAM_IMAGEN, TAM_IMAGEN), interpolation=cv2.INTER_CUBIC)


def clasificar_cara_yolo(
    imagen_path: str,
    posicion: str | None = None,
    debug_nombre: str | None = None,
) -> Dict[str, Any]:
    """YOLO puro para una cara.

    Además conserva las probabilidades de las seis clases y las mediciones
    BGR/HSV de la misma imagen. Esos datos se usan DESPUÉS de obtener las
    seis caras para hacer una segunda pasada relativa a los seis centros.
    """
    img = cv2.imread(imagen_path)
    if img is None:
        raise ValueError(f"No se pudo leer {imagen_path}")

    grid, debug, modo = _detectar_facelets(img)
    if len(grid) != 9:
        raise ValueError(f"Se esperaban 9 stickers; se obtuvieron {len(grid)}")

    medicion = analizar_cara(imagen_path, None)
    modelo = obtener_modelo()
    colores: List[str] = []
    confianzas: List[float] = []
    predicciones = []

    for i, c in enumerate(grid):
        recorte = _recortar_sticker(img, c)
        resultado = modelo.predict(source=recorte, imgsz=TAM_IMAGEN, verbose=False)[0]
        indice = int(resultado.probs.top1)
        confianza = float(resultado.probs.top1conf)
        nombre = str(resultado.names[indice])

        probs_data = resultado.probs.data.detach().cpu().numpy().astype(float)
        probs = {
            str(resultado.names[j]): float(probs_data[j])
            for j in range(len(probs_data))
        }

        colores.append(nombre)
        confianzas.append(confianza)
        predicciones.append({
            "indice": i,
            "sticker": i+1,
            "color": nombre,
            "confianza": confianza,
            "probabilidades": probs,
            "centro": i == 4,
        })

        cx = int(round(c["cx"])); cy = int(round(c["cy"]))
        texto = f"{i+1}:{nombre[:3]} {confianza*100:.0f}%"
        cv2.putText(
            debug, texto, (max(2, cx-34), max(14, cy-20)),
            cv2.FONT_HERSHEY_SIMPLEX, 0.38, (0,255,255), 1, cv2.LINE_AA
        )

    if debug_nombre is None:
        pos = posicion or "cara"
        debug_nombre = f"{pos}_yolo.jpg"
    debug_path = Path("cap_recon") / debug_nombre
    debug_path.parent.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(debug_path), debug)

    return {
        "posicion": posicion,
        "imagen_path": imagen_path,
        "colores": colores,
        "confianzas": confianzas,
        "confianza_minima": min(confianzas),
        "confianza_media": float(np.mean(confianzas)),
        "predicciones": predicciones,
        "medicion": medicion,
        "modo": modo,
        "detectados": 9,
        "debug_path": str(debug_path).replace('\\','/'),
    }


def _softmax_neg_cost(costos: np.ndarray, temperatura: float = 5.0) -> np.ndarray:
    z = -temperatura * np.asarray(costos, dtype=np.float64)
    z -= np.max(z)
    e = np.exp(z)
    return e / max(np.sum(e), 1e-12)


def _validar_lectura(caras):
    conteos = {color: sum(cara.count(color) for cara in caras) for color in COLORES}
    if any(total != 9 for total in conteos.values()):
        raise ValueError(f"Conteos inválidos: {conteos}")
    cadena, _ = _cadena_kociemba(caras)
    return cadena, kociemba.solve(cadena)


def _revisar_colores_dudosos(caras, alternativas):
    """Busca una única lectura válida entre alternativas respaldadas por la foto."""
    if not 1 <= len(alternativas) <= 8:
        return []
    lectura_valida = []
    for cantidad in range(1, len(alternativas) + 1):
        for cambios in combinations(alternativas, cantidad):
            if np.prod([proporcion for _, _, _, _, proporcion in cambios]) < 0.25:
                continue
            propuesta = [cara.copy() for cara in caras]
            for cara_idx, sticker_idx, color, _, _ in cambios:
                propuesta[cara_idx][sticker_idx] = color
            try:
                _validar_lectura(propuesta)
            except ValueError:
                continue
            if lectura_valida:
                return []
            lectura_valida = cambios
    return lectura_valida


def _referencia_blanca(imagen_path, facelets):
    """Mide el blanco alrededor del logo usando la separación de la cuadrícula."""
    imagen = cv2.imread(imagen_path)
    if imagen is None:
        return None
    cx, cy = facelets[4]["centro"]
    dx = abs(facelets[5]["centro"][0] - cx)
    dy = abs(facelets[7]["centro"][1] - cy)
    if min(dx, dy) < 1:
        return None
    h, w = imagen.shape[:2]
    y, x = np.ogrid[:h, :w]
    radio = ((x - cx) / dx) ** 2 + ((y - cy) / dy) ** 2
    pixeles = imagen[(radio >= 0.22 ** 2) & (radio <= 0.33 ** 2)]
    if not len(pixeles):
        return None
    return np.median(pixeles, axis=0)


def _contexto_de_casillas(muestras, puntajes):
    """Propaga evidencia entre vecinos solo cuando su color medido es parecido."""
    cromas = muestras - muestras.mean(axis=1, keepdims=True)
    indices = np.arange(54)
    cara, casilla = np.divmod(indices, 9)
    fila, columna = np.divmod(casilla, 3)
    adyacentes = (cara[:, None] == cara) & (
        np.abs(fila[:, None] - fila) + np.abs(columna[:, None] - columna) == 1
    )
    diferencia = np.linalg.norm(cromas[:, None] - cromas[None, :], axis=2)
    pesos = np.exp(-0.5 * (diferencia / 28.0) ** 2) * adyacentes
    vecinos = pesos.sum(axis=1, keepdims=True)
    mezcla = 0.68 * np.minimum(vecinos, 1.0)
    salida = puntajes.copy()
    for _ in range(4):
        salida = (1.0 - mezcla) * puntajes + mezcla * (
            (pesos @ salida) / np.maximum(vecinos, 1e-12)
        )
        salida[casilla == 4] = puntajes[casilla == 4]
    return salida


def refinar_yolo_con_centros(caras_por_posicion: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
    """Segunda pasada: YOLO + seis centros del MISMO escaneo.

    - La cámara NO se modifica.
    - YOLO sigue siendo la fuente principal.
    - Los centros actuales sirven para compensar cambios de iluminación/AWB.
    - Se revisa una segunda etiqueta solo si las probabilidades la respaldan.
    """
    faltan = [p for p in ORDEN_CAPTURA if p not in caras_por_posicion]
    if faltan:
        return {"ok": False, "metodo": "YOLO + centros", "error": f"Faltan caras: {faltan}"}

    identidad = POSICION_A_COLOR_UI

    # Referencias BGR/HSV de los seis centros de ESTE escaneo.
    refs = {}
    for pos in ORDEN_CAPTURA:
        f = caras_por_posicion[pos]["medicion"]["facelets"][4]
        refs[identidad[pos]] = {
            "bgr": np.asarray(f.get("bgr_referencia", f["bgr"]), dtype=np.float64),
            "hsv": np.asarray(f.get("hsv_referencia", f["hsv"]), dtype=np.float64),
            "pos": pos,
        }

    blanca = _referencia_blanca(
        caras_por_posicion["U"]["imagen_path"], caras_por_posicion["U"]["medicion"]["facelets"]
    )
    if blanca is not None:
        refs["Blanco"]["bgr"] = blanca
        refs["Blanco"]["hsv"] = cv2.cvtColor(
            blanca.astype(np.uint8).reshape(1, 1, 3), cv2.COLOR_BGR2HSV
        )[0, 0]

    colores_orden = list(COLORES)
    caras_finales = {}
    conf_finales = {}
    detalles = {}
    alternativas = []
    probabilidades = np.zeros((6, 9, len(COLORES)))
    muestras = np.zeros((6, 9, 3))

    for cara_idx, pos in enumerate(ORDEN_CAPTURA):
        cara = caras_por_posicion[pos]
        facelets = cara["medicion"]["facelets"]
        final = []
        confs = []
        detalle_cara = []

        for i in range(9):
            muestras[cara_idx, i] = (
                facelets[i].get("bgr_referencia", facelets[i]["bgr"])
                if i == 4 else facelets[i]["bgr"]
            )
            # El centro tiene el color de la cara en la pose inicial.
            if i == 4:
                color = identidad[pos]
                muestras[cara_idx, i] = refs[color]["bgr"]
                probabilidades[cara_idx, i, colores_orden.index(color)] = 1.0
                final.append(color)
                confs.append(1.0)
                detalle_cara.append({"sticker": i+1, "color": color, "fuente": "posicion", "confianza": 1.0})
                continue

            muestra_bgr = np.asarray(facelets[i]["bgr"], dtype=np.float64)
            muestra_hsv = np.asarray(facelets[i]["hsv"], dtype=np.float64)

            cbgr = np.array([
                _costo_bgr_fijo(muestra_bgr, refs[c]["bgr"])
                for c in colores_orden
            ], dtype=np.float64)
            chsv = np.array([
                _costo_hsv_fijo(muestra_hsv, refs[c]["hsv"], c)
                for c in colores_orden
            ], dtype=np.float64)

            costo_centro = 0.65 * cbgr + 0.35 * chsv
            p_centro = _softmax_neg_cost(costo_centro, temperatura=5.0)

            p_yolo = np.array([
                cara["predicciones"][i]["probabilidades"].get(c, 0.0)
                for c in colores_orden
            ], dtype=np.float64)
            if p_yolo.sum() > 0:
                p_yolo /= p_yolo.sum()
            else:
                p_yolo[:] = 1.0 / len(p_yolo)

            yolo_top = float(np.max(p_yolo))
            # YOLO manda cuando está muy seguro. Cuando la confianza cae por
            # cambios de iluminación, los centros del mismo escaneo pesan más.
            if yolo_top >= 0.95:
                alpha = 0.80
            elif yolo_top >= 0.80:
                alpha = 0.60
            else:
                alpha = 0.35

            combinado = alpha * p_yolo + (1.0 - alpha) * p_centro
            probabilidades[cara_idx, i] = combinado
            idx = int(np.argmax(combinado))
            color = colores_orden[idx]
            conf = float(combinado[idx])

            final.append(color)
            confs.append(conf)
            detalle_cara.append({
                "sticker": i+1,
                "color": color,
                "fuente": "YOLO+centros",
                "confianza": conf,
                "yolo_top": yolo_top,
                "centro_top": float(np.max(p_centro)),
            })

        caras_finales[pos] = final
        conf_finales[pos] = confs
        detalles[pos] = detalle_cara

    # Comparar cada muestra con las demás, sin usar cupos de color.
    muestras = muestras.reshape(54, 3)
    puntajes = probabilidades.reshape(54, len(COLORES))
    distancias = np.linalg.norm(muestras[:, None] - muestras[None, :], axis=2)
    misma_foto = np.repeat(np.arange(6), 9)
    # En una misma foto las muestras comparten exposición y balance de blancos.
    distancias[misma_foto[:, None] == misma_foto[None, :]] *= 0.75
    np.fill_diagonal(distancias, np.inf)
    referencias = np.argmax(puntajes, axis=1)
    fiables = np.max(puntajes, axis=1) >= 0.75

    con_referencias = puntajes.copy()
    for k, base in enumerate(puntajes):
        cara_idx, i = divmod(k, 9)
        if i == 4:
            continue
        costos = np.array([
            np.min(distancias[k, fiables & (referencias == color)])
            for color in range(len(COLORES))
        ])
        vecinos = _softmax_neg_cost(costos, temperatura=12.0)
        con_referencias[k] = 0.65 * base + 0.35 * vecinos

    for k, combinado in enumerate(_contexto_de_casillas(muestras, con_referencias)):
        cara_idx, i = divmod(k, 9)
        if i == 4:
            continue
        pos = ORDEN_CAPTURA[cara_idx]
        segundo, primero = np.argsort(combinado)[-2:]
        color, confianza = colores_orden[primero], float(combinado[primero])
        if color != caras_finales[pos][i]:
            detalles[pos][i]["fuente"] = "YOLO+centros+stickers"
        caras_finales[pos][i] = color
        conf_finales[pos][i] = confianza
        detalles[pos][i].update(color=color, confianza=confianza)
        respaldo = float(combinado[segundo])
        if respaldo >= 0.25 and respaldo >= 0.50 * confianza:
            alternativas.append((cara_idx, i, colores_orden[segundo], respaldo, respaldo / confianza))

    caras = [caras_finales[pos] for pos in ORDEN_CAPTURA]
    cambios = []
    error = None
    try:
        cadena, solucion = _validar_lectura(caras)
    except ValueError as exc:
        cambios = _revisar_colores_dudosos(caras, alternativas)
        if cambios:
            for cara_idx, sticker_idx, color, confianza, _ in cambios:
                pos = ORDEN_CAPTURA[cara_idx]
                caras[cara_idx][sticker_idx] = color
                conf_finales[pos][sticker_idx] = confianza
                detalles[pos][sticker_idx].update(
                    color=color, confianza=confianza, fuente="revisión de seis caras"
                )
            cadena, solucion = _validar_lectura(caras)
        else:
            error = str(exc)

    for pos in ORDEN_CAPTURA:
        final = caras_finales[pos]
        confs = conf_finales[pos]
        # Debug final (azul/cian para diferenciarlo del YOLO puro amarillo).
        img = cv2.imread(caras_por_posicion[pos]["imagen_path"])
        grid, debug, _ = _detectar_facelets(img)
        for i, c in enumerate(grid):
            cx = int(round(c["cx"])); cy = int(round(c["cy"]))
            txt = f"{i+1}:{final[i][:3]} {confs[i]*100:.0f}%"
            cv2.putText(debug, txt, (max(2,cx-34), max(14,cy-20)),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.38, (255,255,0), 1, cv2.LINE_AA)
        out = Path("cap_recon") / f"cara_{pos}_yolo_centros.jpg"
        cv2.imwrite(str(out), debug)

    todas_conf = [x for pos in ORDEN_CAPTURA for x in conf_finales[pos]]
    metodo = "YOLO + centros + contexto de las seis fotos"
    if cambios:
        metodo += " + revisión de colores dudosos"
    resultado = {
        "ok": error is None,
        "metodo": metodo,
        "caras": caras,
        "centros": identidad,
        "conteos": {c: sum(cara.count(c) for cara in caras) for c in COLORES},
        "confianza_minima": min(todas_conf),
        "confianza_media": float(np.mean(todas_conf)),
        "detalles": detalles,
        "intentos": [{"metodo": metodo, "ok": error is None,
                      "detalle": error or "Estado validado."}],
    }
    if error is None:
        resultado.update(cadena=cadena, solucion_validacion=solucion)
    else:
        dudosos = [f"{ORDEN_CAPTURA[i]}{j + 1}" for i, j, _, _, _ in alternativas]
        resultado["error"] = error + ". Repetí el escaneo."
        if dudosos:
            resultado["error"] += " Casillas dudosas: " + ", ".join(dudosos)
    return resultado


def _cadena_kociemba(caras: List[List[str]]) -> Tuple[str, Dict[str, str]]:
    if len(caras) != 6 or any(len(c) != 9 for c in caras):
        raise ValueError("Se necesitan exactamente 6 caras de 9 stickers")

    mapeadas = {ORDEN_CAPTURA[i]: list(caras[i]) for i in range(6)}
    orientadas = {}
    for pos, cara in mapeadas.items():
        orientadas[pos] = cara[::-1] if ORIENTACIONES.get(pos) == "inversa" else cara

    mapa_colores = {}
    for pos in ["U", "R", "F", "D", "L", "B"]:
        centro = orientadas[pos][4]
        if centro not in COLORES:
            raise ValueError(f"Centro inválido en {pos}: {centro}")
        if centro in mapa_colores:
            raise ValueError(f"Centro repetido: {centro}")
        mapa_colores[centro] = pos

    if len(mapa_colores) != 6:
        raise ValueError("Los seis centros no son colores únicos")

    cadena = ""
    for pos in ["U", "R", "F", "D", "L", "B"]:
        for color in orientadas[pos]:
            if color not in mapa_colores:
                raise ValueError(f"Color no reconocido por centros: {color}")
            cadena += mapa_colores[color]

    return cadena, mapa_colores


def interpretar_cubo_yolo(caras_por_posicion: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
    faltan = [p for p in ORDEN_CAPTURA if p not in caras_por_posicion]
    if faltan:
        return {"ok": False, "metodo": "YOLO Classification", "error": f"Faltan caras: {faltan}", "intentos": []}

    caras = [caras_por_posicion[p]["colores"] for p in ORDEN_CAPTURA]
    todas_conf = [c for p in ORDEN_CAPTURA for c in caras_por_posicion[p]["confianzas"]]
    conf_min = min(todas_conf)
    conf_media = float(np.mean(todas_conf))

    centros = {p: caras_por_posicion[p]["colores"][4] for p in ORDEN_CAPTURA}
    conteos = {color: sum(cara.count(color) for cara in caras) for color in COLORES}

    diagnostico = {
        "metodo": "YOLO Classification",
        "ok": False,
        "confianza_minima": conf_min,
        "confianza_media": conf_media,
        "conteos": conteos,
        "centros": centros,
    }

    if conf_min < UMBRAL_CONFIANZA:
        diagnostico["detalle"] = (
            f"Confianza mínima {conf_min*100:.2f}% por debajo del umbral "
            f"{UMBRAL_CONFIANZA*100:.0f}%"
        )
        return {
            "ok": False,
            "metodo": "YOLO Classification",
            "error": diagnostico["detalle"],
            "caras": caras,
            "centros": centros,
            "conteos": conteos,
            "confianza_minima": conf_min,
            "confianza_media": conf_media,
            "intentos": [diagnostico],
        }

    if any(conteos[c] != 9 for c in COLORES):
        diagnostico["detalle"] = f"Conteos inválidos: {conteos}"
        return {
            "ok": False,
            "metodo": "YOLO Classification",
            "error": diagnostico["detalle"],
            "caras": caras,
            "centros": centros,
            "conteos": conteos,
            "confianza_minima": conf_min,
            "confianza_media": conf_media,
            "intentos": [diagnostico],
        }

    try:
        cadena, _ = _cadena_kociemba(caras)
        if len(cadena) != 54 or any(cadena.count(x) != 9 for x in "URFDLB"):
            raise ValueError("Cadena Kociemba inválida")
        solucion_validacion = kociemba.solve(cadena)
    except Exception as e:
        diagnostico["detalle"] = f"Kociemba rechazó el estado: {e}"
        return {
            "ok": False,
            "metodo": "YOLO Classification",
            "error": diagnostico["detalle"],
            "caras": caras,
            "centros": centros,
            "conteos": conteos,
            "confianza_minima": conf_min,
            "confianza_media": conf_media,
            "intentos": [diagnostico],
        }

    diagnostico["ok"] = True
    diagnostico["detalle"] = "54 stickers clasificados y estado validado por Kociemba."
    return {
        "ok": True,
        "metodo": "YOLO Classification",
        "caras": caras,
        "centros": centros,
        "conteos": conteos,
        "cadena": cadena,
        "confianza_minima": conf_min,
        "confianza_media": conf_media,
        "solucion_validacion": solucion_validacion,
        "intentos": [diagnostico],
    }
