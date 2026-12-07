from __future__ import annotations
import math
import os
from typing import Dict, List, Tuple, Any

import cv2
import numpy as np

COLORES_CUBO = ["Blanco", "Amarillo", "Rojo", "Naranja", "Verde", "Azul"]
ORDEN_CAPTURA = ["U", "B", "D", "F", "R", "L"]

POSICION_A_COLOR_UI = {
    "U": "Blanco",
    "R": "Rojo",
    "F": "Verde",
    "D": "Amarillo",
    "L": "Naranja",
    "B": "Azul",
}
ORIENTACIONES = {
    "U": "inversa",
    "B": "normal",
    "D": "inversa",
    "F": "inversa",
    "R": "normal",
    "L": "inversa",
}

def _asegurar_directorios() -> None:
    os.makedirs("cap_recon", exist_ok=True)
    os.makedirs("capturas", exist_ok=True)

def _bgr_a_hsv(bgr: np.ndarray) -> np.ndarray:
    bgr8 = np.clip(np.round(bgr), 0, 255).astype(np.uint8).reshape(1, 1, 3)
    return cv2.cvtColor(bgr8, cv2.COLOR_BGR2HSV)[0, 0].astype(np.float64)

def _bgr_a_lab_cie(bgr: np.ndarray) -> np.ndarray:
    """Devuelve CIE L*a*b* real (L 0..100; a/b aprox -128..127)."""
    bgr01 = np.clip(np.asarray(bgr, dtype=np.float32) / 255.0, 0.0, 1.0).reshape(1, 1, 3)
    lab = cv2.cvtColor(bgr01, cv2.COLOR_BGR2LAB)[0, 0].astype(np.float64)
    return lab

def _delta_e_ciede2000(lab1: np.ndarray, lab2: np.ndarray) -> float:
    """CIEDE2000 para dos colores Lab."""
    L1, a1, b1 = [float(x) for x in lab1]
    L2, a2, b2 = [float(x) for x in lab2]

    C1 = math.hypot(a1, b1)
    C2 = math.hypot(a2, b2)
    Cbar = (C1 + C2) / 2.0
    G = 0.5 * (1.0 - math.sqrt((Cbar ** 7) / (Cbar ** 7 + 25.0 ** 7 + 1e-12)))

    ap1 = (1.0 + G) * a1
    ap2 = (1.0 + G) * a2
    Cp1 = math.hypot(ap1, b1)
    Cp2 = math.hypot(ap2, b2)

    def hp(a: float, b: float) -> float:
        if abs(a) < 1e-12 and abs(b) < 1e-12:
            return 0.0
        h = math.degrees(math.atan2(b, a))
        return h + 360.0 if h < 0 else h

    hp1 = hp(ap1, b1)
    hp2 = hp(ap2, b2)

    dLp = L2 - L1
    dCp = Cp2 - Cp1

    dh = hp2 - hp1
    if Cp1 * Cp2 == 0:
        dhp = 0.0
    elif abs(dh) <= 180:
        dhp = dh
    elif dh > 180:
        dhp = dh - 360
    else:
        dhp = dh + 360

    dHp = 2.0 * math.sqrt(Cp1 * Cp2) * math.sin(math.radians(dhp / 2.0))
    Lbar = (L1 + L2) / 2.0
    Cpbar = (Cp1 + Cp2) / 2.0

    if Cp1 * Cp2 == 0:
        hpbar = hp1 + hp2
    elif abs(hp1 - hp2) <= 180:
        hpbar = (hp1 + hp2) / 2.0
    elif hp1 + hp2 < 360:
        hpbar = (hp1 + hp2 + 360.0) / 2.0
    else:
        hpbar = (hp1 + hp2 - 360.0) / 2.0

    T = (
        1.0
        - 0.17 * math.cos(math.radians(hpbar - 30.0))
        + 0.24 * math.cos(math.radians(2.0 * hpbar))
        + 0.32 * math.cos(math.radians(3.0 * hpbar + 6.0))
        - 0.20 * math.cos(math.radians(4.0 * hpbar - 63.0))
    )

    dtheta = 30.0 * math.exp(-(((hpbar - 275.0) / 25.0) ** 2))
    Rc = 2.0 * math.sqrt((Cpbar ** 7) / (Cpbar ** 7 + 25.0 ** 7 + 1e-12))
    Sl = 1.0 + (0.015 * ((Lbar - 50.0) ** 2)) / math.sqrt(20.0 + ((Lbar - 50.0) ** 2))
    Sc = 1.0 + 0.045 * Cpbar
    Sh = 1.0 + 0.015 * Cpbar * T
    Rt = -math.sin(math.radians(2.0 * dtheta)) * Rc

    return math.sqrt(
        (dLp / Sl) ** 2
        + (dCp / Sc) ** 2
        + (dHp / Sh) ** 2
        + Rt * (dCp / Sc) * (dHp / Sh)
    )

def _hue_dist(h1: float, h2: float) -> float:
    d = abs(float(h1) - float(h2))
    return min(d, 180.0 - d)

def _ordenar_9_por_centro(candidatos: List[dict]) -> List[dict]:
    """Ordena 9 candidatos como grilla: fila superior a inferior, izquierda a derecha."""
    cand = sorted(candidatos, key=lambda c: c["cy"])
    filas = [cand[0:3], cand[3:6], cand[6:9]]
    resultado = []
    for fila in filas:
        resultado.extend(sorted(fila, key=lambda c: c["cx"]))
    return resultado

def _deduplicar_candidatos(candidatos: List[dict]) -> List[dict]:
    if not candidatos:
        return []
    candidatos = sorted(candidatos, key=lambda c: c["area"], reverse=True)
    salida: List[dict] = []
    for c in candidatos:
        radio = max(8.0, 0.28 * min(c["w"], c["h"]))
        if all(math.hypot(c["cx"] - q["cx"], c["cy"] - q["cy"]) > radio for q in salida):
            salida.append(c)
    return salida

def _seleccionar_grilla(candidatos: List[dict], w: int, h: int) -> List[dict]:
    """Elige 9 cuadrados razonablemente coherentes de una nube de contornos."""
    if len(candidatos) < 9:
        return []

    areas = np.array([c["area"] for c in candidatos], dtype=np.float64)
    med_area = float(np.median(areas))
    if med_area <= 0:
        return []

    filtrados = [c for c in candidatos if 0.45 * med_area <= c["area"] <= 2.0 * med_area]
    if len(filtrados) < 9:
        filtrados = candidatos

    # Priorizamos contornos de tamaño uniforme y cercanos al centro de la imagen.
    cx_img, cy_img = w / 2.0, h / 2.0
    def score(c: dict) -> float:
        area_err = abs(math.log(max(c["area"], 1.0) / med_area))
        center_err = math.hypot((c["cx"] - cx_img) / max(w, 1), (c["cy"] - cy_img) / max(h, 1))
        square_err = abs(c["w"] - c["h"]) / max(c["w"], c["h"], 1)
        return area_err * 1.8 + center_err * 0.7 + square_err

    # Probar subconjuntos razonables: primero los 14 mejores y buscar 9 con grilla más regular.
    pool = sorted(filtrados, key=score)[:14]
    if len(pool) == 9:
        return _ordenar_9_por_centro(pool)

    # Heurística: formar 3 bandas Y y tomar 3 por banda.
    ys = np.float32([[c["cy"]] for c in pool])
    if len(pool) >= 9:
        criteria = (cv2.TERM_CRITERIA_EPS + cv2.TERM_CRITERIA_MAX_ITER, 30, 0.5)
        try:
            _compact, labels, centers = cv2.kmeans(ys, 3, None, criteria, 8, cv2.KMEANS_PP_CENTERS)
            grupos = []
            for k in np.argsort(centers[:, 0]):
                fila = [pool[i] for i in range(len(pool)) if int(labels[i, 0]) == int(k)]
                fila = sorted(fila, key=score)[:3]
                if len(fila) != 3:
                    return []
                grupos.extend(sorted(fila, key=lambda c: c["cx"]))
            if len(grupos) == 9:
                return grupos
        except cv2.error:
            pass
    return []

def _detectar_facelets(img: np.ndarray) -> Tuple[List[dict], np.ndarray, str]:
    h, w = img.shape[:2]
    gris = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    blur = cv2.GaussianBlur(gris, (5, 5), 0)
    bordes = cv2.Canny(blur, 10, 30)
    dil = cv2.dilate(bordes, np.ones((5, 5), np.uint8), iterations=3)
    ero = cv2.erode(dil, np.ones((3, 3), np.uint8), iterations=2)
    contornos, _ = cv2.findContours(ero, cv2.RETR_TREE, cv2.CHAIN_APPROX_SIMPLE)

    area_img = float(w * h)
    candidatos: List[dict] = []
    for cnt in contornos:
        area = float(cv2.contourArea(cnt))
        if area < area_img * 0.004 or area > area_img * 0.13:
            continue
        hull = cv2.convexHull(cnt)
        peri = cv2.arcLength(hull, True)
        if peri <= 0:
            continue
        approx = cv2.approxPolyDP(hull, 0.08 * peri, True)
        if len(approx) != 4:
            continue
        x, y, bw, bh = cv2.boundingRect(approx)
        if bw < 10 or bh < 10:
            continue
        ratio = bw / float(bh)
        if not (0.55 <= ratio <= 1.55):
            continue
        rect_area = float(bw * bh)
        fill = area / max(rect_area, 1.0)
        if fill < 0.42:
            continue
        M = cv2.moments(approx)
        if abs(M["m00"]) > 1e-9:
            cx = M["m10"] / M["m00"]
            cy = M["m01"] / M["m00"]
        else:
            cx, cy = x + bw / 2.0, y + bh / 2.0
        candidatos.append({
            "cnt": approx,
            "area": area,
            "x": x, "y": y, "w": bw, "h": bh,
            "cx": float(cx), "cy": float(cy),
            "estimado": False,
        })

    candidatos = _deduplicar_candidatos(candidatos)
    grid = _seleccionar_grilla(candidatos, w, h)

    debug = img.copy()
    if len(grid) == 9:
        for i, c in enumerate(grid):
            cv2.drawContours(debug, [c["cnt"]], -1, (255, 255, 255), 2)
            cv2.putText(debug, str(i + 1), (int(c["cx"]) - 8, int(c["cy"]) + 5),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 0, 0), 2, cv2.LINE_AA)
            cv2.putText(debug, str(i + 1), (int(c["cx"]) - 8, int(c["cy"]) + 5),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 255, 255), 1, cv2.LINE_AA)
        return grid, debug, "contornos"

    # Respaldo: grilla fija/estimada. Mantiene robustez si el borde se pierde por reflejos.
    # Si hay >=5 candidatos, usamos su extensión para centrar la grilla; si no, usamos casi todo el frame.
    if len(candidatos) >= 5:
        xs = [c["cx"] for c in candidatos]
        ys = [c["cy"] for c in candidatos]
        x_min, x_max = np.percentile(xs, [5, 95])
        y_min, y_max = np.percentile(ys, [5, 95])
        dx = max(20.0, (x_max - x_min) / 2.0)
        dy = max(20.0, (y_max - y_min) / 2.0)
        cx0 = float(np.median(xs))
        cy0 = float(np.median(ys))
        cols = [cx0 - dx, cx0, cx0 + dx]
        rows = [cy0 - dy, cy0, cy0 + dy]
        modo = "grilla_estimada"
    else:
        cols = [w * 0.166, w * 0.500, w * 0.833]
        rows = [h * 0.166, h * 0.500, h * 0.833]
        modo = "grilla_fija"

    tam = int(max(12, min(w, h) * 0.12))
    grid = []
    for cy in rows:
        for cx in cols:
            x = int(max(0, cx - tam / 2))
            y = int(max(0, cy - tam / 2))
            bw = int(min(tam, w - x))
            bh = int(min(tam, h - y))
            pts = np.array([[[x, y]], [[x + bw - 1, y]], [[x + bw - 1, y + bh - 1]], [[x, y + bh - 1]]], dtype=np.int32)
            grid.append({"cnt": pts, "area": bw * bh, "x": x, "y": y, "w": bw, "h": bh,
                         "cx": float(cx), "cy": float(cy), "estimado": True})

    for i, c in enumerate(grid):
        color = (0, 255, 255)
        cv2.rectangle(debug, (c["x"], c["y"]), (c["x"] + c["w"], c["y"] + c["h"]), color, 2)
        cv2.putText(debug, str(i + 1), (int(c["cx"]) - 8, int(c["cy"]) + 5),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.5, color, 1, cv2.LINE_AA)
    return grid, debug, modo

def _muestra_facelet(img: np.ndarray, c: dict) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    h, w = img.shape[:2]
    # Aquí usamos ~35% del ancho/alto del sticker.
    rx = max(4, int(c["w"] * 0.18))
    ry = max(4, int(c["h"] * 0.18))
    cx, cy = int(round(c["cx"])), int(round(c["cy"]))
    x0, x1 = max(0, cx - rx), min(w, cx + rx + 1)
    y0, y1 = max(0, cy - ry), min(h, cy + ry + 1)
    roi = img[y0:y1, x0:x1]
    if roi.size == 0:
        bgr = np.array([0.0, 0.0, 0.0], dtype=np.float64)
        return bgr, _bgr_a_hsv(bgr), bgr.copy()

    pix = roi.reshape(-1, 3).astype(np.float32)
    brillo = pix.mean(axis=1)
    lo, hi = np.percentile(brillo, [10, 90])
    pix2 = pix[(brillo >= lo) & (brillo <= hi)]
    if len(pix2) < 20:
        pix2 = pix
    bgr = np.median(pix2, axis=0).astype(np.float64)

    # Tercer metodo opcional: dominante por k-means.
    dominante = bgr.copy()
    muestra = pix2
    if len(muestra) > 500:
        indices = np.linspace(0, len(muestra) - 1, 500).astype(int)
        muestra = muestra[indices]
    if len(muestra) >= 25:
        try:
            Z = np.float32(muestra)
            criteria = (cv2.TERM_CRITERIA_EPS + cv2.TERM_CRITERIA_MAX_ITER, 15, 1.0)
            _ret, labels, centers = cv2.kmeans(Z, 5, None, criteria, 3, cv2.KMEANS_PP_CENTERS)
            counts = np.bincount(labels.flatten(), minlength=len(centers))
            dominante = centers[int(np.argmax(counts))].astype(np.float64)
        except cv2.error:
            pass

    return bgr, _bgr_a_hsv(bgr), dominante

def _muestra_centro_sin_logo(img: np.ndarray, c: dict) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    h, w = img.shape[:2]
    rx = max(6, int(c["w"] * 0.28))
    ry = max(6, int(c["h"] * 0.28))
    cx, cy = int(round(c["cx"])), int(round(c["cy"]))
    x0, x1 = max(0, cx - rx), min(w, cx + rx + 1)
    y0, y1 = max(0, cy - ry), min(h, cy + ry + 1)
    roi = img[y0:y1, x0:x1]

    if roi.size == 0:
        bgr = np.array([0.0, 0.0, 0.0], dtype=np.float64)
        return bgr, _bgr_a_hsv(bgr), bgr.copy()

    hsv_roi = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
    s = hsv_roi[:, :, 1]
    v = hsv_roi[:, :, 2]

    # Firma típica del centro blanco con logo: gran parte de la pieza es
    # casi neutra, pero existe una zona central azul muy saturada.
    mascara_neutra = s <= 45
    fraccion_neutra = float(np.mean(mascara_neutra))

    if fraccion_neutra >= 0.30 and np.any(mascara_neutra):
        pix = roi[mascara_neutra].reshape(-1, 3).astype(np.float32)
        vv = v[mascara_neutra].reshape(-1)

        # Usar la mitad más luminosa de los píxeles neutros. Así evitamos
        # sombras del relieve y del borde del sticker.
        umbral_v = np.percentile(vv, 50)
        pix2 = pix[vv >= umbral_v]
        if len(pix2) < 20:
            pix2 = pix

        bgr = np.median(pix2, axis=0).astype(np.float64)
        return bgr, _bgr_a_hsv(bgr), bgr.copy()

    # Centros normales: corona interior para evitar reflejo/relieve central.
    yy, xx = np.mgrid[0:roi.shape[0], 0:roi.shape[1]]
    mx = (roi.shape[1] - 1) / 2.0
    my = (roi.shape[0] - 1) / 2.0
    nx = np.abs((xx - mx) / max(mx, 1.0))
    ny = np.abs((yy - my) / max(my, 1.0))
    mascara_corona = (nx >= 0.42) | (ny >= 0.42)

    pix = roi[mascara_corona].reshape(-1, 3).astype(np.float32)
    if len(pix) < 20:
        pix = roi.reshape(-1, 3).astype(np.float32)

    brillo = pix.mean(axis=1)
    lo, hi = np.percentile(brillo, [12, 92])
    pix2 = pix[(brillo >= lo) & (brillo <= hi)]
    if len(pix2) < 20:
        pix2 = pix

    bgr = np.median(pix2, axis=0).astype(np.float64)

    dominante = bgr.copy()
    muestra = pix2
    if len(muestra) > 600:
        ids = np.linspace(0, len(muestra) - 1, 600).astype(int)
        muestra = muestra[ids]

    if len(muestra) >= 25:
        try:
            Z = np.float32(muestra)
            criteria = (
                cv2.TERM_CRITERIA_EPS + cv2.TERM_CRITERIA_MAX_ITER,
                15,
                1.0,
            )
            _ret, labels, centers = cv2.kmeans(
                Z, 4, None, criteria, 4, cv2.KMEANS_PP_CENTERS
            )
            counts = np.bincount(labels.flatten(), minlength=len(centers))
            dominante = centers[int(np.argmax(counts))].astype(np.float64)
        except cv2.error:
            pass

    return bgr, _bgr_a_hsv(bgr), dominante


def analizar_cara(imagen_path: str, debug_nombre: str | None = None) -> Dict[str, Any]:
    _asegurar_directorios()
    img = cv2.imread(imagen_path)
    if img is None:
        raise ValueError(f"No se pudo leer la imagen: {imagen_path}")

    grid, debug, modo = _detectar_facelets(img)
    facelets = []
    for i, c in enumerate(grid):
        bgr, hsv, dom = _muestra_facelet(img, c)
        if i == 4:
            bgr_ref, hsv_ref, dom_ref = _muestra_centro_sin_logo(img, c)
        else:
            bgr_ref, hsv_ref, dom_ref = bgr, hsv, dom
        facelets.append({
            "indice": i,
            "bgr": [float(x) for x in bgr],
            "hsv": [float(x) for x in hsv],
            "dominante_bgr": [float(x) for x in dom],
            "bgr_referencia": [float(x) for x in bgr_ref],
            "hsv_referencia": [float(x) for x in hsv_ref],
            "dominante_bgr_referencia": [float(x) for x in dom_ref],
            "centro": [float(c["cx"]), float(c["cy"])],
            "estimado": bool(c.get("estimado", False)),
        })

        # Región usada para color, en verde.
        rx = max(4, int(c["w"] * 0.18)); ry = max(4, int(c["h"] * 0.18))
        cx, cy = int(round(c["cx"])), int(round(c["cy"]))
        cv2.rectangle(debug, (cx - rx, cy - ry), (cx + rx, cy + ry), (0, 255, 0), 1)

    if debug_nombre is None:
        base = os.path.splitext(os.path.basename(imagen_path))[0]
        debug_nombre = f"{base}_vision.jpg"
    debug_path = os.path.join("cap_recon", debug_nombre)
    cv2.imwrite(debug_path, debug)

    return {
        "facelets": facelets,
        "modo": modo,
        "detectados": sum(0 if f["estimado"] else 1 for f in facelets),
        "total": 9,
        "debug_path": debug_path.replace("\\", "/"),
        "shape": list(img.shape[:2]),
    }

def _referencias_por_posicion() -> Dict[str, str]:
    return {pos: POSICION_A_COLOR_UI[pos] for pos in ORDEN_CAPTURA}

def _todos_facelets(mediciones: Dict[str, Dict[str, Any]]) -> List[Tuple[str, int, dict]]:
    return [(pos, i, mediciones[pos]["facelets"][i]) for pos in ORDEN_CAPTURA for i in range(9)]

def _hungarian_min(costos: np.ndarray) -> List[int]:
    """
    Devuelve para cada fila el índice de columna asignado. Se usa con una matriz
    54x54 donde cada color dispone de exactamente 9 "cupos".
    """
    a = np.asarray(costos, dtype=np.float64)
    n, m = a.shape
    if n > m:
        raise ValueError("Hungarian requiere n <= m.")

    u = np.zeros(n + 1, dtype=np.float64)
    v = np.zeros(m + 1, dtype=np.float64)
    p = np.zeros(m + 1, dtype=np.int32)
    way = np.zeros(m + 1, dtype=np.int32)

    for i in range(1, n + 1):
        p[0] = i
        j0 = 0
        minv = np.full(m + 1, np.inf, dtype=np.float64)
        used = np.zeros(m + 1, dtype=bool)
        while True:
            used[j0] = True
            i0 = p[j0]
            delta = np.inf
            j1 = 0
            for j in range(1, m + 1):
                if used[j]:
                    continue
                cur = a[i0 - 1, j - 1] - u[i0] - v[j]
                if cur < minv[j]:
                    minv[j] = cur
                    way[j] = j0
                if minv[j] < delta:
                    delta = minv[j]
                    j1 = j
            for j in range(0, m + 1):
                if used[j]:
                    u[p[j]] += delta
                    v[j] -= delta
                else:
                    minv[j] -= delta
            j0 = j1
            if p[j0] == 0:
                break
        while True:
            j1 = way[j0]
            p[j0] = p[j1]
            j0 = j1
            if j0 == 0:
                break

    asignacion = [-1] * n
    for j in range(1, m + 1):
        if p[j] != 0:
            asignacion[p[j] - 1] = j - 1
    return asignacion

def _costo_bgr_fijo(muestra: np.ndarray, referencia: np.ndarray) -> float:
    """Distancia BGR fija hacia un centro.

    Se combina una distancia RGB/BGR absoluta con cromaticidad normalizada para
    reducir el efecto de diferencias moderadas de brillo entre caras.
    """
    x = np.asarray(muestra, dtype=np.float64)
    r = np.asarray(referencia, dtype=np.float64)
    d_abs = float(np.linalg.norm(x - r) / 4.0)

    sx = max(float(x.sum()), 1.0)
    sr = max(float(r.sum()), 1.0)
    cx = x / sx
    cr = r / sr
    d_chr = float(np.linalg.norm(cx - cr) * 180.0)

    # Lab ayuda especialmente con blanco/amarillo y rojo/naranja.
    d_lab = _delta_e_ciede2000(_bgr_a_lab_cie(x), _bgr_a_lab_cie(r))
    return 0.45 * d_abs + 0.20 * d_chr + 0.35 * d_lab

def _costo_hsv_fijo(muestra_hsv: np.ndarray, referencia_hsv: np.ndarray, color: str) -> float:
    h, s, v = [float(x) for x in muestra_hsv]
    hr, sr, vr = [float(x) for x in referencia_hsv]

    if color == "Blanco":
        # Blanco: importa mucho más V-S y baja saturación que el Hue.
        ws = abs((v - s) - (vr - sr))
        ds = abs(s - sr)
        dv = abs(v - vr)
        return 1.8 * ws + 0.8 * ds + 0.35 * dv

    dh = _hue_dist(h, hr)
    ds = abs(s - sr)
    dv = abs(v - vr)
    return 3.0 * dh + 0.18 * ds + 0.08 * dv

# Clasifica los 54 facelets con referencias de centro FIJAS y asignación global.
def _asignar_global(
    mediciones: Dict[str, Dict[str, Any]],
    centros_color: Dict[str, str],
    modo: str = "bgr") -> Dict[Tuple[str, int], str]:

    color_a_pos = {color: pos for pos, color in centros_color.items()}
    if set(color_a_pos) != set(COLORES_CUBO):
        raise ValueError(f"Centros incompletos: {centros_color}")

    # Referencias fijas tomadas SOLO de los centros de esta sesión.
    refs_bgr: Dict[str, np.ndarray] = {}
    refs_hsv: Dict[str, np.ndarray] = {}
    for color in COLORES_CUBO:
        pos = color_a_pos[color]
        centro = mediciones[pos]["facelets"][4]
        if modo == "dominante":
            refs_bgr[color] = np.array(
                centro.get("dominante_bgr_referencia", centro["dominante_bgr"]),
                dtype=np.float64,
            )
        else:
            refs_bgr[color] = np.array(
                centro.get("bgr_referencia", centro["bgr"]),
                dtype=np.float64,
            )
        refs_hsv[color] = np.array(
            centro.get("hsv_referencia", centro["hsv"]), dtype=np.float64
        )

    items = _todos_facelets(mediciones)  # 54 filas
    slots: List[str] = []
    for color in COLORES_CUBO:
        slots.extend([color] * 9)  # 54 columnas/cupos

    costos = np.zeros((54, 54), dtype=np.float64)
    GRANDE = 1e6

    for fila, (pos, indice, facelet) in enumerate(items):
        for col, color in enumerate(slots):
            # Los centros son anclas: no pueden cambiar de color.
            if indice == 4:
                costos[fila, col] = 0.0 if centros_color[pos] == color else GRANDE
                continue

            if modo == "hsv":
                muestra_hsv = np.array(facelet["hsv"], dtype=np.float64)
                costos[fila, col] = _costo_hsv_fijo(muestra_hsv, refs_hsv[color], color)
            else:
                campo = "dominante_bgr" if modo == "dominante" else "bgr"
                muestra = np.array(facelet[campo], dtype=np.float64)
                costos[fila, col] = _costo_bgr_fijo(muestra, refs_bgr[color])

    cols = _hungarian_min(costos)
    if any(c < 0 for c in cols):
        raise ValueError("No se pudo completar la asignación global de colores.")

    salida: Dict[Tuple[str, int], str] = {}
    for fila, col in enumerate(cols):
        pos, indice, _ = items[fila]
        salida[(pos, indice)] = slots[col]
    return salida

def _asignar_progresivo(
    mediciones: Dict[str, Dict[str, Any]],
    centros_color: Dict[str, str],
) -> Dict[Tuple[str, int], str]:
    """Clasificación progresiva inspirada en CUBOTino.

    1) Los seis centros son las referencias iniciales y quedan anclados.
    2) Entre los stickers todavía no asignados, se elige primero el que tiene
       mayor separación entre su mejor y segunda mejor referencia (más confianza).
    3) Ese sticker actualiza la referencia de su clase mediante mediana robusta.
    4) Cada clase admite como máximo 9 stickers.

    No usa reglas físicas para cambiar colores. Si el resultado no forma un
    cubo válido, Kociemba lo rechaza y se prueba otro método visual.
    """
    color_a_pos = {color: pos for pos, color in centros_color.items()}
    if set(color_a_pos) != set(COLORES_CUBO):
        raise ValueError(f"Centros incompletos: {centros_color}")

    muestras = {}
    capacidad = {}
    salida: Dict[Tuple[str, int], str] = {}

    # Centros anclados: 1 muestra inicial + 8 cupos restantes.
    for color in COLORES_CUBO:
        pos = color_a_pos[color]
        centro = mediciones[pos]["facelets"][4]
        ref = np.array(centro.get("bgr_referencia", centro["bgr"]), dtype=np.float64)
        muestras[color] = [ref]
        capacidad[color] = 8
        salida[(pos, 4)] = color

    pendientes = [
        (pos, i, f)
        for pos in ORDEN_CAPTURA
        for i, f in enumerate(mediciones[pos]["facelets"])
        if i != 4
    ]

    while pendientes:
        mejor_eleccion = None

        for k, (pos, indice, facelet) in enumerate(pendientes):
            muestra = np.array(facelet["bgr"], dtype=np.float64)
            costos = []
            for color in COLORES_CUBO:
                if capacidad[color] <= 0:
                    continue
                ref = np.median(np.vstack(muestras[color]), axis=0)
                costo = _costo_bgr_fijo(muestra, ref)
                costos.append((float(costo), color))

            if not costos:
                continue
            costos.sort(key=lambda x: x[0])
            c1, color1 = costos[0]
            c2 = costos[1][0] if len(costos) > 1 else c1 + 100.0

            # Cuanto mayor es el margen relativo, más confiable es la asignación.
            confianza = (c2 - c1) / max(c1 + 3.0, 3.0)
            candidato = (confianza, -c1, k, color1, muestra)
            if mejor_eleccion is None or candidato[:2] > mejor_eleccion[:2]:
                mejor_eleccion = candidato

        if mejor_eleccion is None:
            raise ValueError("No quedan clases disponibles para completar la asignación progresiva.")

        _conf, _negc, k, color, muestra = mejor_eleccion
        pos, indice, _facelet = pendientes.pop(k)
        salida[(pos, indice)] = color
        muestras[color].append(muestra)
        capacidad[color] -= 1

    return salida

def _asignar_por_ciede(
    mediciones: Dict[str, Dict[str, Any]],
    centros_color: Dict[str, str],
    usar_dominante: bool = False,
) -> Dict[Tuple[str, int], str]:
    return _asignar_global(
        mediciones,
        centros_color,
        modo="dominante" if usar_dominante else "bgr",
    )

def _asignar_por_hsv(
    mediciones: Dict[str, Dict[str, Any]],
    centros_color: Dict[str, str],
) -> Dict[Tuple[str, int], str]:
    return _asignar_global(mediciones, centros_color, modo="hsv")

def _a_caras(asignaciones: Dict[Tuple[str, int], str]) -> List[List[str]]:
    return [[asignaciones[(pos, i)] for i in range(9)] for pos in ORDEN_CAPTURA]

def _cadena_kociemba(caras: List[List[str]]) -> str:
    caras_mapeadas = {ORDEN_CAPTURA[i]: list(caras[i]) for i in range(6)}
    caras_orientadas = {}
    for pos, cara in caras_mapeadas.items():
        caras_orientadas[pos] = cara[::-1] if ORIENTACIONES.get(pos) == "inversa" else cara

    mapa_colores = {caras_orientadas[pos][4]: pos for pos in ["U", "R", "F", "D", "L", "B"]}
    cadena = ""
    for pos in ["U", "R", "F", "D", "L", "B"]:
        for color in caras_orientadas[pos]:
            if color not in mapa_colores:
                return ""
            cadena += mapa_colores[color]
    return cadena

def _validar_cubo(caras: List[List[str]]) -> Tuple[bool, str, str | None]:
    conteos = {c: sum(cara.count(c) for cara in caras) for c in COLORES_CUBO}
    if any(conteos[c] != 9 for c in COLORES_CUBO):
        return False, f"Conteos inválidos: {conteos}", None
    cadena = _cadena_kociemba(caras)
    if len(cadena) != 54 or any(cadena.count(x) != 9 for x in "URFDLB"):
        return False, "Cadena Kociemba inválida.", cadena or None
    try:
        import kociemba
        kociemba.solve(cadena)
        return True, "Cubo coherente.", cadena
    except Exception as e:
        return False, f"Kociemba rechazó el estado: {e}", cadena

# Detecta el caso especialmente confiable de un cubo completamente resuelto
def _detectar_cubo_resuelto_por_uniformidad(
    mediciones: Dict[str, Dict[str, Any]]
) -> Tuple[bool, List[List[str]], Dict[str, Any]]:

    diagnostico = {}
    caras = []

    for pos in ORDEN_CAPTURA:
        centro = np.asarray(
            mediciones[pos]["facelets"][4].get(
                "bgr_referencia",
                mediciones[pos]["facelets"][4]["bgr"]
            ),
            dtype=np.float64,
        )

        distancias = []
        for i, f in enumerate(mediciones[pos]["facelets"]):
            if i == 4:
                continue
            muestra = np.asarray(f["bgr"], dtype=np.float64)
            distancias.append(_costo_bgr_fijo(muestra, centro))

        mediana = float(np.median(distancias))
        maximo = float(np.max(distancias))
        diagnostico[pos] = {
            "mediana": round(mediana, 2),
            "maximo": round(maximo, 2),
        }

        # Umbrales deliberadamente conservadores, ajustados a las capturas
        # reales del prototipo. Las seis caras deben cumplir a la vez.
        if mediana > 22.0 or maximo > 45.0:
            return False, [], diagnostico

        color = POSICION_A_COLOR_UI[pos]
        caras.append([color] * 9)

    return True, caras, diagnostico

def interpretar_cubo(mediciones: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
    faltantes = [p for p in ORDEN_CAPTURA if p not in mediciones]
    if faltantes:
        return {"ok": False, "error": f"Faltan caras: {faltantes}", "intentos": []}

    centros_color = _referencias_por_posicion()
    intentos = []

    # 0) Atajo robusto para el caso de cubo completamente resuelto.
    # Se evalúa cada cara contra su propio centro, evitando comparar colores
    # tomados con AWB distinto entre una cara y otra.
    es_resuelto, caras_resueltas, diag_uniforme = _detectar_cubo_resuelto_por_uniformidad(mediciones)
    if es_resuelto:
        valido, detalle, cadena = _validar_cubo(caras_resueltas)
        intentos.append({
            "metodo": "Uniformidad por centro (cubo resuelto)",
            "ok": valido,
            "detalle": detalle,
            "diagnostico": diag_uniforme,
            "cadena": cadena,
        })
        if valido:
            return {
                "ok": True,
                "metodo": "Uniformidad por centro (cubo resuelto)",
                "caras": caras_resueltas,
                "centros": centros_color,
                "cadena": cadena,
                "intentos": intentos,
                "conteos": {c: sum(cara.count(c) for cara in caras_resueltas) for c in COLORES_CUBO},
            }
    ultimo_caras = None
    ultimo_cadena = None

    metodos = [
        ("BGR/Lab progresivo (alta confianza primero)", lambda: _asignar_progresivo(mediciones, centros_color)),
        ("BGR/Lab a 6 centros fijos + asignación global", lambda: _asignar_por_ciede(mediciones, centros_color, False)),
        ("HSV a 6 centros fijos + asignación global", lambda: _asignar_por_hsv(mediciones, centros_color)),
        ("BGR dominante a 6 centros fijos + asignación global", lambda: _asignar_por_ciede(mediciones, centros_color, True)),
    ]

    for nombre, funcion in metodos:
        try:
            asign = funcion()
            caras = _a_caras(asign)
            valido, detalle, cadena = _validar_cubo(caras)
            ultimo_caras = caras
            ultimo_cadena = cadena
            resumen_caras = {ORDEN_CAPTURA[i]: caras[i] for i in range(6)}
            intentos.append({"metodo": nombre, "ok": valido, "detalle": detalle, "caras": resumen_caras, "cadena": cadena})
            if valido:
                return {
                    "ok": True,
                    "metodo": nombre,
                    "caras": caras,
                    "centros": centros_color,
                    "cadena": cadena,
                    "intentos": intentos,
                    "conteos": {c: sum(cara.count(c) for cara in caras) for c in COLORES_CUBO},
                }
        except Exception as e:
            intentos.append({"metodo": nombre, "ok": False, "detalle": str(e)})

    return {
        "ok": False,
        "error": "La visión no produjo un estado coherente. No se modificaron colores para forzar un cubo válido.",
        "centros": centros_color,
        "intentos": intentos,
        "caras_diagnostico": ultimo_caras,
        "cadena_diagnostico": ultimo_cadena,
    }

def resumen_prueba_cara(imagen_path: str) -> Dict[str, Any]:
    med = analizar_cara(imagen_path, "vision_prueba.jpg")
    centro = med["facelets"][4]
    return {
        "modo": med["modo"],
        "detectados": med["detectados"],
        "total": med["total"],
        "centro_bgr": [round(x, 1) for x in centro["bgr"]],
        "centro_hsv": [round(x, 1) for x in centro["hsv"]],
        "centro_bgr_referencia": [round(x, 1) for x in centro.get("bgr_referencia", centro["bgr"])],
        "centro_hsv_referencia": [round(x, 1) for x in centro.get("hsv_referencia", centro["hsv"])],
        "debug_url": "http://127.0.0.1:8000/cap_recon/vision_prueba.jpg",
        "mensaje": "La clasificación final se realiza al escanear las 6 caras usando sus centros como referencia.",
    }
