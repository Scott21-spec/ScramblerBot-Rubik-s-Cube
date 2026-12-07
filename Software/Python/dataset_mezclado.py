from __future__ import annotations

from pathlib import Path
from typing import Dict, List, Tuple, Any
import csv
import json
import re
import shutil

import cv2
import numpy as np

from reconocimiento_colores import _detectar_facelets

COLORES = ["Blanco", "Amarillo", "Rojo", "Naranja", "Verde", "Azul"]
TAM_RECORTE = 160

ROOT = Path("dataset_yolo_mezclado")
RAW = ROOT / "raw"
FOTOS = ROOT / "fotos_completas"
DEBUG = ROOT / "debug"
LOTES = ROOT / "lotes"
MANIFIESTO = ROOT / "manifiesto.csv"

# -----------------------------------------------------------------------------
# Geometría física del cubo
# -----------------------------------------------------------------------------
# Ejes físicos: R=+X, U=+Y, F=+Z.
# La cámara observa la cara física U. Su imagen está rotada 180° respecto de
# la orientación canónica de U, tal como ya usa v8.3 (U inversa).

VEC = {
    "R": np.array([1, 0, 0], dtype=int),
    "L": np.array([-1, 0, 0], dtype=int),
    "U": np.array([0, 1, 0], dtype=int),
    "D": np.array([0, -1, 0], dtype=int),
    "F": np.array([0, 0, 1], dtype=int),
    "B": np.array([0, 0, -1], dtype=int),
}

# Base local de cada cara: vector hacia la derecha y hacia abajo al mirar la
# cara desde fuera. Compatible con el orden de 9 stickers de estado_cubo.py.
BASE = {
    "U": (np.array([1, 0, 0]), np.array([0, 0, 1])),
    "D": (np.array([1, 0, 0]), np.array([0, 0, -1])),
    "F": (np.array([1, 0, 0]), np.array([0, -1, 0])),
    "B": (np.array([-1, 0, 0]), np.array([0, -1, 0])),
    "R": (np.array([0, 0, -1]), np.array([0, -1, 0])),
    "L": (np.array([0, 0, 1]), np.array([0, -1, 0])),
}

CAM_DERECHA = np.array([-1, 0, 0], dtype=int)
CAM_ABAJO = np.array([0, 0, -1], dtype=int)


def _rx90() -> np.ndarray:
    return np.array([[1, 0, 0], [0, 0, -1], [0, 1, 0]], dtype=int)


def _ry90() -> np.ndarray:
    # +90° alrededor de Y: F -> R? Usamos esta convención junto con el montaje
    # real validado por la ruta U->B->D->F->L->R de v8.3.
    return np.array([[0, 0, 1], [0, 1, 0], [-1, 0, 0]], dtype=int)


def _ry_m90() -> np.ndarray:
    return np.array([[0, 0, -1], [0, 1, 0], [1, 0, 0]], dtype=int)


class OrientacionFisica:
    """Espejo en PC de la orientación física que conserva el firmware.

    No cambia el estado de stickers. Solo sigue giros del cubo completo que el
    mecanismo realiza mientras orienta caras o normaliza el servo inferior.
    """

    def __init__(self, matriz: np.ndarray | None = None, pos_inferior: str = "CENTRO"):
        self.m = np.eye(3, dtype=int) if matriz is None else np.array(matriz, dtype=int)
        self.pos_inferior = pos_inferior

    def copiar(self) -> "OrientacionFisica":
        return OrientacionFisica(self.m.copy(), self.pos_inferior)

    def a_dict(self) -> dict:
        return {"matriz": self.m.tolist(), "pos_inferior": self.pos_inferior}

    @classmethod
    def desde_dict(cls, data: dict) -> "OrientacionFisica":
        return cls(np.asarray(data["matriz"], dtype=int), data.get("pos_inferior", "CENTRO"))

    def _aplicar(self, rot: np.ndarray) -> None:
        self.m = rot @ self.m

    def volteo_vertical(self) -> None:
        self._aplicar(_rx90())

    def yaw_derecha_desde_centro(self) -> bool:
        if self.pos_inferior != "CENTRO":
            return False
        # Firmware validado: yawDerecha actualiza la orientación lógica con
        # actualizarYawDerecha(), equivalente a -90° alrededor de Y.
        self.pos_inferior = "DERECHA"
        self._aplicar(_ry_m90())
        return True

    def yaw_izquierda_desde_centro(self) -> bool:
        if self.pos_inferior != "CENTRO":
            return False
        # Firmware validado: yawIzquierda + actualizarYawIzquierda()
        # equivale a +90° alrededor de Y.
        self.pos_inferior = "IZQUIERDA"
        self._aplicar(_ry90())
        return True

    def normalizar_inferior_libre(self) -> None:
        if self.pos_inferior == "DERECHA":
            # Código validado: desde INF_DERECHA, normalizar llama
            # actualizarYawIzquierda() -> +90°.
            self._aplicar(_ry90())
            self.pos_inferior = "CENTRO"
        elif self.pos_inferior == "IZQUIERDA":
            # Código validado: desde INF_IZQUIERDA, normalizar llama
            # actualizarYawDerecha() -> -90°.
            self._aplicar(_ry_m90())
            self.pos_inferior = "CENTRO"

    def posicion_fisica_de_cara(self, objetivo: str) -> str:
        v = self.m @ VEC[objetivo]
        for pos, ref in VEC.items():
            if np.array_equal(v, ref):
                return pos
        return "?"

    def orientar_cara_abajo(self, objetivo: str) -> bool:
        self.normalizar_inferior_libre()
        pos = self.posicion_fisica_de_cara(objetivo)

        if pos == "D":
            return True
        if pos == "F":
            self.volteo_vertical()
        elif pos == "U":
            self.volteo_vertical(); self.volteo_vertical()
        elif pos == "B":
            self.volteo_vertical(); self.volteo_vertical(); self.volteo_vertical()
        elif pos == "R":
            if not self.yaw_derecha_desde_centro():
                return False
            self.volteo_vertical()
            self.normalizar_inferior_libre()
        elif pos == "L":
            if not self.yaw_izquierda_desde_centro():
                return False
            self.volteo_vertical()
            self.normalizar_inferior_libre()
        else:
            return False

        return self.posicion_fisica_de_cara(objetivo) == "D" and self.pos_inferior == "CENTRO"

    def girar_cara_abajo_90(self, sentido: int) -> None:
        self.normalizar_inferior_libre()
        # Mientras el brazo superior sujeta el cubo, mover el servo inferior
        # gira solo la capa D. Al liberar y volver a centro, el cubo completo
        # acompaña el retorno; eso sí modifica la orientación global.
        if sentido > 0:
            self.pos_inferior = "IZQUIERDA"
        else:
            self.pos_inferior = "DERECHA"
        self.normalizar_inferior_libre()

    def ejecutar_movimiento(self, mov: str) -> bool:
        mov = (mov or "").strip()
        if not mov:
            return False
        cara = mov[0].upper()
        if cara not in VEC:
            return False
        mod = mov[1:] if len(mov) > 1 else ""
        cantidad = 1
        if mod == "'":
            cantidad = -1
        elif mod == "2":
            cantidad = 2

        if not self.orientar_cara_abajo(cara):
            return False
        if cantidad == 1:
            self.girar_cara_abajo_90(+1)
        elif cantidad == -1:
            self.girar_cara_abajo_90(-1)
        elif cantidad == 2:
            self.girar_cara_abajo_90(+1)
            self.girar_cara_abajo_90(+1)
        return True

    def paso_scan(self, numero_cara: int) -> None:
        """Replica únicamente las reorientaciones de siguiente_posicion."""
        if numero_cara in (1, 2, 3):
            self.volteo_vertical()
        elif numero_cara == 4:
            self.volteo_vertical()
            if self.pos_inferior != "CENTRO":
                self.normalizar_inferior_libre()
            if not self.yaw_izquierda_desde_centro():
                raise RuntimeError("No se pudo simular yaw de scan")
            self.volteo_vertical()
        elif numero_cara == 5:
            self.volteo_vertical()
            self.volteo_vertical()
        elif numero_cara == 6:
            self.volteo_vertical()
            self.normalizar_inferior_libre()


def cara_y_etiquetas_en_camara(estado: Dict[str, List[str]], orient: OrientacionFisica) -> Tuple[str, List[str], List[int]]:
    """Devuelve la cara lógica visible y las 9 etiquetas en orden de imagen.

    También devuelve, para cada sticker de cámara, el índice canónico 0..8 de
    esa cara. No usa YOLO ni ninguna medición de color.
    """
    cara = None
    for nombre, normal in VEC.items():
        if np.array_equal(orient.m @ normal, VEC["U"]):
            cara = nombre
            break
    if cara is None:
        raise RuntimeError("No se pudo determinar qué cara está frente a la cámara")

    derecha, abajo = BASE[cara]
    etiquetas = [None] * 9
    indices = [None] * 9

    for idx_canonico, color in enumerate(estado[cara]):
        fila, col = divmod(idx_canonico, 3)
        offset = (col - 1) * derecha + (fila - 1) * abajo
        offset_fisico = orient.m @ offset
        col_img = int(np.dot(offset_fisico, CAM_DERECHA)) + 1
        fila_img = int(np.dot(offset_fisico, CAM_ABAJO)) + 1
        if not (0 <= fila_img <= 2 and 0 <= col_img <= 2):
            raise RuntimeError("Proyección de sticker fuera de la grilla 3x3")
        idx_img = fila_img * 3 + col_img
        etiquetas[idx_img] = color
        indices[idx_img] = idx_canonico

    if any(x is None for x in etiquetas):
        raise RuntimeError("Mapeo incompleto de stickers a cámara")
    return cara, etiquetas, indices


def recortar_sticker(img: np.ndarray, c: dict) -> np.ndarray:
    h, w = img.shape[:2]
    rx = max(8, int(c["w"] * 0.34))
    ry = max(8, int(c["h"] * 0.34))
    cx = int(round(c["cx"])); cy = int(round(c["cy"]))
    x0 = max(0, cx-rx); x1 = min(w, cx+rx+1)
    y0 = max(0, cy-ry); y1 = min(h, cy+ry+1)
    crop = img[y0:y1, x0:x1]
    if crop.size == 0:
        raise ValueError("Recorte vacío")
    ch, cw = crop.shape[:2]
    lado = max(ch, cw)
    canvas = np.zeros((lado, lado, 3), dtype=np.uint8)
    oy = (lado-ch)//2; ox = (lado-cw)//2
    canvas[oy:oy+ch, ox:ox+cw] = crop
    return cv2.resize(canvas, (TAM_RECORTE, TAM_RECORTE), interpolation=cv2.INTER_CUBIC)


def siguiente_lote() -> int:
    ROOT.mkdir(parents=True, exist_ok=True)
    max_id = 0
    patron = re.compile(r"lote_(\d+)")
    for p in LOTES.glob("lote_*.json") if LOTES.exists() else []:
        m = patron.search(p.stem)
        if m:
            max_id = max(max_id, int(m.group(1)))
    return max_id + 1


def guardar_lote(
    lote: int,
    secuencia: str,
    capturas: List[Dict[str, Any]],
    estado_final: Dict[str, List[str]],
) -> Dict[str, Any]:
    """Guarda un lote completo con validación previa de las seis caras.

    No usa YOLO para las etiquetas. Si una sola foto no permite ubicar 9
    facelets, se aborta ANTES de copiar recortes a raw/.
    """
    if len(capturas) != 6:
        raise ValueError(f"Lote incompleto: llegaron {len(capturas)}/6 capturas")
    if {cap["cara_logica"] for cap in capturas} != set(VEC):
        raise ValueError("El lote debe contener las seis caras distintas del cubo")

    preparadas = []
    for cap in capturas:
        n = int(cap["captura"])
        etiquetas = list(cap["etiquetas"])
        indices_canonicos = list(cap["indices_canonicos"])
        if len(etiquetas) != 9 or len(indices_canonicos) != 9:
            raise ValueError(f"Captura {n}: metadatos incompletos")
        if any(c not in COLORES for c in etiquetas):
            raise ValueError(f"Captura {n}: etiqueta de color desconocida")

        origen = Path(cap["ruta"])
        img = cv2.imread(str(origen))
        if img is None:
            raise ValueError(f"No se pudo leer {origen}")
        grid, debug_img, modo = _detectar_facelets(img)
        if len(grid) != 9:
            raise ValueError(
                f"Captura {n}: se esperaban 9 stickers y se detectaron {len(grid)}. "
                "El lote NO fue agregado al dataset."
            )
        preparadas.append((cap, img, grid, debug_img, modo))

    # Solo después de validar las 6 caras se crean/escriben muestras finales.
    for color in COLORES:
        (RAW / color).mkdir(parents=True, exist_ok=True)
    (FOTOS / f"lote_{lote:04d}").mkdir(parents=True, exist_ok=True)
    (DEBUG / f"lote_{lote:04d}").mkdir(parents=True, exist_ok=True)
    LOTES.mkdir(parents=True, exist_ok=True)

    filas = []
    resumen_capturas = []

    for cap, img, grid, debug_img, modo in preparadas:
        n = int(cap["captura"])
        cara = cap["cara_logica"]
        etiquetas = list(cap["etiquetas"])
        indices_canonicos = list(cap["indices_canonicos"])
        origen = Path(cap["ruta"])

        nombre_full = f"c{n:02d}_{cara}.jpg"
        ruta_full = FOTOS / f"lote_{lote:04d}" / nombre_full
        shutil.copy2(origen, ruta_full)

        for i, (c, color) in enumerate(zip(grid, etiquetas), start=1):
            crop = recortar_sticker(img, c)
            nombre = f"mix_b{lote:04d}_c{n:02d}_{cara}_s{i:02d}.jpg"
            ruta_crop = RAW / color / nombre
            if not cv2.imwrite(str(ruta_crop), crop):
                raise IOError(f"No se pudo guardar {ruta_crop}")

            cx = int(round(c["cx"])); cy = int(round(c["cy"]))
            cv2.putText(
                debug_img, f"{i}:{color[:3]}",
                (max(2, cx-28), max(15, cy-20)),
                cv2.FONT_HERSHEY_SIMPLEX, 0.42, (0, 255, 255), 1, cv2.LINE_AA
            )

            filas.append({
                "lote": lote,
                "secuencia": secuencia,
                "captura": n,
                "cara_logica": cara,
                "sticker_camara": i,
                "indice_canonico": indices_canonicos[i-1] + 1,
                "centro": 1 if indices_canonicos[i-1] == 4 else 0,
                "color": color,
                "archivo_recorte": str(ruta_crop).replace("\\", "/"),
                "archivo_completo": str(ruta_full).replace("\\", "/"),
            })

        ruta_debug = DEBUG / f"lote_{lote:04d}" / f"c{n:02d}_{cara}_etiquetas.jpg"
        if not cv2.imwrite(str(ruta_debug), debug_img):
            raise IOError(f"No se pudo guardar {ruta_debug}")
        resumen_capturas.append({
            "captura": n,
            "cara_logica": cara,
            "etiquetas": etiquetas,
            "indices_canonicos": indices_canonicos,
            "foto": str(ruta_full).replace("\\", "/"),
            "debug": str(ruta_debug).replace("\\", "/"),
            "modo_geometria": modo,
        })

    encabezados = [
        "lote", "secuencia", "captura", "cara_logica", "sticker_camara",
        "indice_canonico", "centro", "color", "archivo_recorte", "archivo_completo"
    ]
    nuevo = not MANIFIESTO.exists()
    with MANIFIESTO.open("a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=encabezados)
        if nuevo:
            w.writeheader()
        w.writerows(filas)

    info = {
        "lote": lote,
        "secuencia": secuencia,
        "muestras": len(filas),
        "estado_final": estado_final,
        "capturas": resumen_capturas,
    }
    with (LOTES / f"lote_{lote:04d}.json").open("w", encoding="utf-8") as f:
        json.dump(info, f, ensure_ascii=False, indent=2)

    return info




def _autotest() -> None:
    """Comprueba que nuestra geometría reproduce la ruta v8.3 conocida."""
    estado = {
        cara: [f"{cara}{i}" for i in range(9)]
        for cara in "ULFRBD"
    }
    o = OrientacionFisica()
    # Con el firmware ACTUAL validado por el usuario (yawDerecha->inferiorDerecha
    # y yawIzquierda->inferiorIzquierda), la quinta y sexta posición quedan R,L.
    # Este autotest sigue exactamente esa lógica, no los comentarios viejos.
    esperado_caras = ["U", "B", "D", "F", "R", "L"]
    tipos = ["inversa", "normal", "inversa", "inversa", "normal", "inversa"]

    for n, (cara_esp, tipo) in enumerate(zip(esperado_caras, tipos), start=1):
        cara, etiquetas, _ = cara_y_etiquetas_en_camara(estado, o)
        if cara != cara_esp:
            raise RuntimeError(f"Autotest dataset: captura {n}, esperaba {cara_esp} y obtuvo {cara}")
        esperado = estado[cara_esp][::-1] if tipo == "inversa" else estado[cara_esp]
        if etiquetas != esperado:
            raise RuntimeError(f"Autotest dataset: orientación 2D incorrecta en {cara_esp}")
        if n < 6:
            o.paso_scan(n)


_autotest()
