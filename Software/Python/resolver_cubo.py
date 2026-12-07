import kociemba
from reconocimiento_colores import ORIENTACIONES


def transformar_orientacion(cara, orientacion):
    if orientacion == "inversa":
        return cara[::-1]
    return cara


def resolver_kociemba(caras_colores, orden_captura):
    if not caras_colores or len(caras_colores) != 6:
        print("Error: se necesitan exactamente 6 caras.")
        return None

    caras_mapeadas = {}
    for i, cara in enumerate(caras_colores):
        caras_mapeadas[orden_captura[i]] = list(cara)

    caras_orientadas = {}
    for posicion, stickers in caras_mapeadas.items():
        caras_orientadas[posicion] = transformar_orientacion(
            stickers,
            ORIENTACIONES.get(posicion, 'normal')
        )

    mapa_colores = {}
    for posicion in ['U', 'R', 'F', 'D', 'L', 'B']:
        if posicion not in caras_orientadas or len(caras_orientadas[posicion]) != 9:
            print(f"Error: cara {posicion} inválida.")
            return None
        color_centro = caras_orientadas[posicion][4]
        if color_centro == "Desconocido":
            print(f"Error: centro desconocido en cara {posicion}.")
            return None
        mapa_colores[color_centro] = posicion

    cadena = ""
    for posicion in ['U', 'R', 'F', 'D', 'L', 'B']:
        for color in caras_orientadas[posicion]:
            if color == "Desconocido" or color not in mapa_colores:
                print(f"Error: color no válido '{color}' en cara {posicion}.")
                return None
            cadena += mapa_colores[color]

    if len(cadena) != 54:
        print(f"Error: cadena Kociemba de longitud {len(cadena)}.")
        return None

    for letra in "URFDLB":
        if cadena.count(letra) != 9:
            print(f"Error: {letra} aparece {cadena.count(letra)} veces.")
            return None

    print("Cadena Kociemba:", cadena)
    if cadena == "".join(cara * 9 for cara in "URFDLB"):
        return ""

    try:
        solucion = kociemba.solve(cadena)
        print("Solución Kociemba:", solucion)
        return solucion
    except Exception as e:
        print(f"Error al calcular Kociemba: {e}")
        return None
