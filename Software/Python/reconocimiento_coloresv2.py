import json
import math
import os
from pathlib import Path
from typing import Dict, List, Tuple, Optional
import cv2
import numpy as np
from ultralytics import YOLO

# Configuraciones
BASE_DIR = Path(__file__).parent.resolve()
ARCHIVOS_DIR = BASE_DIR / "archivos"

# Asegurar que la carpeta de archivos exista
ARCHIVOS_DIR.mkdir(exist_ok=True)

MODELO_PATH = ARCHIVOS_DIR / "modelo_stickers.pt"
PERFILES_FILE = ARCHIVOS_DIR / "perfiles_colores.json"

COLORES = ["Blanco", "Amarillo", "Rojo", "Naranja", "Verde", "Azul"]

MAPA_COLORES_MENU = {
    1: "Blanco",
    2: "Azul",
    3: "Amarillo",
    4: "Verde",
    5: "Rojo",
    6: "Naranja"
}

CENTROS = {
    0: "Blanco",    # U
    1: "Azul",      # B
    2: "Amarillo",  # D
    3: "Verde",     # F
    4: "Rojo",      # L
    5: "Naranja"    # R
}

UMBRAL_CONFIANZA_YOLO = 0.88    # 88% de confiabilidad (minimo)

yolo_model = None
if MODELO_PATH.exists():
    try:
        yolo_model = YOLO(str(MODELO_PATH))
    except Exception as e:
        print(f"⚠️ Error al cargar el modelo YOLO ({MODELO_PATH.name}): {e}")

# Obtencion de los valores de las metricas cromaticas de cada sticker
def obtener_metricas_sticker(crop: np.ndarray) -> Dict[str, float]:
    mean_bgr = cv2.mean(crop)[:3]
    b, g, r = mean_bgr[0], mean_bgr[1], mean_bgr[2]

    hsv_crop = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
    mean_hsv = cv2.mean(hsv_crop)[:3]
    h, s, v = mean_hsv[0], mean_hsv[1], mean_hsv[2]

    lab_crop = cv2.cvtColor(crop, cv2.COLOR_BGR2LAB)
    mean_lab = cv2.mean(lab_crop)[:3]
    l_star, a_star, b_star = mean_lab[0], mean_lab[1], mean_lab[2]

    a_val = a_star - 128.0
    b_val = b_star - 128.0
    chroma = float(np.sqrt(a_val ** 2 + b_val ** 2))

    ratio_rb = float(r / (b + 1e-5))
    ratio_gr = float(g / (r + 1e-5))

    return {
        "r": float(r), "g": float(g), "b": float(b),
        "h": float(h), "s": float(s), "v": float(v),
        "l_star": float(l_star), "a_star": float(a_val), "b_star": float(b_val),
        "chroma": chroma,
        "ratio_rb": ratio_rb,
        "ratio_gr": ratio_gr
    }

# Base de datos: K-NN y distancia euclidiana
def predecir_por_perfil(crop: np.ndarray, num_sticker: int) -> Tuple[str, float]:
    if not PERFILES_FILE.exists():
        return "Desconocido", 999.0

    try:
        with open(PERFILES_FILE, "r", encoding="utf-8") as f:
            datos = json.load(f)
    except Exception:
        return "Desconocido", 999.0

    pos_key = str(num_sticker)
    if pos_key not in datos:
        return "Desconocido", 999.0

    m_act = obtener_metricas_sticker(crop)
    mejor_color = "Desconocido"
    distancia_minima = float("inf")

    for color, muestras in datos[pos_key].items():
        for m in muestras:
            dL = m_act["l_star"] - m["l_star"]
            da = m_act["a_star"] - m["a_star"]
            db = m_act["b_star"] - m["b_star"]

            # Distancia euclidiana ponderada en CIE L*a*b*
            distancia = math.sqrt(dL ** 2 + (da * 1.5) ** 2 + (db * 1.5) ** 2)

            if distancia < distancia_minima:
                distancia_minima = distancia
                mejor_color = color

    return mejor_color, distancia_minima

# Base de datos: Guardar las metricas de los 54 stickers en el json
def guardar_lote_en_json(rutas_capturas: List[str], cubo_colores: List[List[str]]):
    datos = {}
    if PERFILES_FILE.exists():
        try:
            with open(PERFILES_FILE, "r", encoding="utf-8") as f:
                datos = json.load(f)
        except Exception:
            datos = {}

    muestras_agregadas = 0
    for idx_cara, ruta in enumerate(rutas_capturas):
        if not os.path.exists(ruta):
            continue
        img = cv2.imread(ruta)
        if img is None:
            continue
        recortes = extraer_stickers_cara(img)
        colores_confirmados = cubo_colores[idx_cara]

        for i, crop in enumerate(recortes):
            num_sticker = i + 1
            color_real = colores_confirmados[i]
            pos_key = str(num_sticker)

            if pos_key not in datos:
                datos[pos_key] = {}
            if color_real not in datos[pos_key]:
                datos[pos_key][color_real] = []

            vec = obtener_metricas_sticker(crop)
            datos[pos_key][color_real].append(vec)
            muestras_agregadas += 1

    with open(PERFILES_FILE, "w", encoding="utf-8") as f:
        json.dump(datos, f, indent=4, ensure_ascii=False)

    print(f"\n¡Éxito! Se guardaron {muestras_agregadas} muestras en '{PERFILES_FILE.name}'.")

# Validacion del color del sticker:
# - Machine Learning (distancia euclidiana a las metricas en el json menor a 22)
# - YOLO (si la confiabilidad es mayor al umbral minimo)
# - HSV
def juez_posicional(crop: np.ndarray, num_sticker: int, color_yolo: str, conf_yolo: float) -> str:
    # Base de datos
    color_perfil, dist = predecir_por_perfil(crop, num_sticker)
    if color_perfil != "Desconocido" and dist < 22.0:
        return color_perfil

    m = obtener_metricas_sticker(crop)

    # Filtro para YOLO
    if m["r"] < 35 and m["g"] > 90 and (35.0 <= m["h"] <= 95.0):
        return "Verde"
    if m["r"] < 40 and m["b"] > 100 and m["b"] > m["g"]:
        return "Azul"

    # Filtros para YOLO (Rojo vs Naranja)
    if color_yolo == "Rojo" and num_sticker in [1, 2, 3]:
        if m["g"] >= 95 and m["ratio_gr"] >= 0.44 and m["r"] >= 210:
            return "Naranja"

    if color_yolo == "Rojo" and (7.0 <= m["h"] <= 45.0) and m["g"] >= 35 and m["g"] > m["b"]:
        return "Naranja"

    if color_yolo == "Naranja":
        if m["h"] >= 150.0 or m["b"] >= (m["g"] + 5) or m["g"] < 25:
            return "Rojo"

    # YOLO
    if conf_yolo >= UMBRAL_CONFIANZA_YOLO:
        return color_yolo

    # Otros casos (HSV)
    if color_yolo in ["Amarillo", "Verde"] and num_sticker in [4, 6, 7, 8, 9]:
        if m["ratio_rb"] > 2.0 and m["b_star"] > 35 and (25.0 <= m["h"] <= 50.0):
            return "Amarillo"
        elif m["ratio_rb"] < 1.3 and m["a_star"] < -20:
            return "Verde"

    if color_yolo in ["Amarillo", "Blanco"] and num_sticker in [1, 2, 3]:
        if m["g"] > (m["b"] + 10) and m["g"] > (m["r"] + 10) and m["ratio_gr"] >= 0.90:
            return "Amarillo"
        elif m["b"] >= m["g"] or (abs(m["r"] - m["g"]) < 20 and abs(m["g"] - m["b"]) < 20 and m["b_star"] <= 8):
            return "Blanco"

    if color_yolo in ["Amarillo", "Naranja"]:
        es_hue_amarillo = (18.0 <= m["h"] <= 48.0)
        diferencia_rg = m["r"] - m["g"]
        if es_hue_amarillo and (m["ratio_gr"] >= 0.82 or diferencia_rg <= 35):
            return "Amarillo"
        elif (7.0 < m["h"] < 150.0) and (m["ratio_gr"] <= 0.78 or diferencia_rg >= 40 or m["h"] < 18.0):
            return "Naranja"

    if color_yolo in ["Azul", "Blanco"] and num_sticker in [1, 2, 3, 4, 6]:
        if m["s"] >= 100 and m["ratio_rb"] <= 0.45 and m["chroma"] > 30:
            return "Azul"
        elif m["s"] <= 75 or m["ratio_rb"] >= 0.60 or m["chroma"] < 22:
            return "Blanco"

    if color_yolo in ["Naranja", "Rojo"]:
        if num_sticker in [1, 2, 3]:
            if m["ratio_gr"] >= 0.40 or m["g"] >= 85:
                return "Naranja"
            elif m["ratio_gr"] <= 0.38 and m["g"] < 80:
                return "Rojo"
        else:
            if m["g"] >= 35 or (m["ratio_gr"] >= 0.22 and m["g"] >= 28):
                return "Naranja"
            elif m["g"] <= 22 or m["ratio_gr"] < 0.18:
                return "Rojo"

    return color_yolo

# Verificacion de existencia de cubo en la primera captura
def verificar_presencia_cubo(imagen_path: str) -> bool:
    if not os.path.exists(imagen_path):
        return False

    img = cv2.imread(imagen_path)
    if img is None:
        return False

    h, w, _ = img.shape
    roi = img[int(h * 0.2):int(h * 0.8), int(w * 0.2):int(w * 0.8)]
    hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
    std_s = float(np.std(hsv[:, :, 1]))
    std_v = float(np.std(hsv[:, :, 2]))
    mean_v = float(np.mean(hsv[:, :, 2]))

    if mean_v < 25 or (std_s < 10 and std_v < 12):
        return False

    return True

# Recorte de cada sticker de una cara
def extraer_stickers_cara(img: np.ndarray) -> List[np.ndarray]:
    h, w, _ = img.shape
    cols = [int(w * 0.166), int(w * 0.500), int(w * 0.833)]
    rows = [int(h * 0.166), int(h * 0.500), int(h * 0.833)]

    crop_size = int(min(w, h) * 0.25)
    recortes = []

    for y in rows:
        for x in cols:
            y1 = max(0, y - crop_size // 2)
            y2 = min(h, y + crop_size // 2)
            x1 = max(0, x - crop_size // 2)
            x2 = min(w, x + crop_size // 2)

            crop = img[y1:y2, x1:x2]
            crop_resized = cv2.resize(crop, (160, 160))
            recortes.append(crop_resized)

    return recortes

# Modelo de YOLO entrenado
def _predecir_yolo_raw(crop: np.ndarray) -> Tuple[str, float]:
    if yolo_model is None:
        return "Desconocido", 0.0

    results = yolo_model.predict(crop, verbose=False)
    if not results or len(results) == 0:
        return "Desconocido", 0.0

    probs = results[0].probs
    top1_idx = int(probs.top1)
    top1_conf = float(probs.top1conf)
    clase_raw = results[0].names[top1_idx].capitalize()

    color = clase_raw if clase_raw in COLORES else "Desconocido"
    return color, top1_conf

# Reconocimiento de los 9 stickers de una cara
def reconocer_cara(imagen_path: str) -> List[str]:
    if not os.path.exists(imagen_path):
        return ["Desconocido"] * 9

    img = cv2.imread(imagen_path)
    if img is None:
        return ["Desconocido"] * 9

    recortes = extraer_stickers_cara(img)
    colores_cara = []

    for idx, crop in enumerate(recortes):
        num_sticker = idx + 1
        color_raw, conf = _predecir_yolo_raw(crop)
        color_final = juez_posicional(crop, num_sticker, color_raw, conf)
        colores_cara.append(color_final)

    return colores_cara

# Reconocimiento de las 6 caras del cubo
def reconocer_cubo_completo(rutas_capturas: List[str]) -> List[List[str]]:
    cubo_colores: List[List[str]] = []

    for i, ruta in enumerate(rutas_capturas):
        colores_cara = reconocer_cara(ruta)

        if i in CENTROS:
            colores_cara[4] = CENTROS[i]

        cubo_colores.append(colores_cara)

    conteo = {c: 0 for c in COLORES}
    for cara in cubo_colores:
        for col in cara:
            if col in conteo:
                conteo[col] += 1

    print(f"\nConteo global: {conteo}")
    return cubo_colores

# Menu interactivo para guardar o cambia los valores para el Machine Learning
def menu_interactivo_y_guardado(rutas_capturas: List[str], cubo_colores: List[List[str]]) -> List[List[str]]:
    while True:
        print("\n" + "=" * 60)
        print("RESULTADO ACTUAL DEL RECONOCIMIENTO:")
        for idx, cara in enumerate(cubo_colores, 1):
            print(f"  Cara {idx}: {cara}")
        print("=" * 60)

        opcion = input("\n¿Quieres subir este lote verificado al JSON? (S/N): ").strip().upper()

        if opcion == 'S':
            guardar_lote_en_json(rutas_capturas, cubo_colores)
            break
        elif opcion == 'N':
            print("\n--- CORRECCIÓN MANUAL DE STICKERS ---")
            try:
                num_cara = int(input("Selecciona la Cara a corregir (1 al 6): ").strip())
                if not (1 <= num_cara <= 6):
                    print("Cara inválida. Debe ser entre 1 y 6.")
                    continue

                num_sticker = int(input("Selecciona el Sticker a corregir (1 al 9): ").strip())
                if not (1 <= num_sticker <= 9):
                    print("Sticker inválido. Debe ser entre 1 y 9.")
                    continue

                if num_sticker == 5:
                    print(f"Nota: El sticker 5 es el centro fijo ({cubo_colores[num_cara - 1][4]}).")

                print("\nSelecciona el color correcto:")
                for k, v in MAPA_COLORES_MENU.items():
                    print(f"  {k}: {v}")

                cod_color = int(input("Opción de color (1 al 6): ").strip())
                if cod_color in MAPA_COLORES_MENU:
                    color_elegido = MAPA_COLORES_MENU[cod_color]
                    color_anterior = cubo_colores[num_cara - 1][num_sticker - 1]
                    cubo_colores[num_cara - 1][num_sticker - 1] = color_elegido
                    print(
                        f"\nCambiado: Cara {num_cara}, Sticker {num_sticker}: '{color_anterior}' ➔ '{color_elegido}'")
                else:
                    print("Opción de color no válida.")
            except ValueError:
                print("Entrada no válida. Ingresa solo números enteros.")
        else:
            print("Opción no válida. Escribe 'S' para Sí o 'N' para No.")

    return cubo_colores

# main
if __name__ == "__main__":
    rutas_prueba = [f"capturas/captura{i}.jpeg" for i in range(44, 50)]
    #rutas_prueba = [f"capturas/captura{i}.jpg" for i in [9349, 9350, 9351, 9353, 9354, 9355]]

    # Ejecutar predicción inicial del cubo
    resultado = reconocer_cubo_completo(rutas_prueba)

    # Desplegar menú de verificación/corrección y guardado en JSON
    resultado_final = menu_interactivo_y_guardado(rutas_prueba, resultado)