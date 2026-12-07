"""Punto de entrada para analizar un escaneo en un proceso aislado."""
import json
import sys
from contextlib import redirect_stdout


def analizar_conjunto(rutas):
    import cv2
    import torch

    from reconocimiento_colores import _detectar_facelets, ORDEN_CAPTURA, POSICION_A_COLOR_UI
    from reconocimiento_yolo import _validar_lectura
    from vision_seis_caras import COLORES, PESOS, VisionSeisCaras, leer_fotos

    modelo = VisionSeisCaras()
    modelo.load_state_dict(torch.load(PESOS, map_location="cpu", weights_only=True))
    modelo.eval()
    with torch.inference_mode():
        probabilidades = modelo(leer_fotos(rutas)[None].float() / 255, torch.arange(6)[None])
        confianzas, clases = probabilidades[0].softmax(-1).max(-1)
        clases[:, 4] = torch.arange(6)
        confianzas[:, 4] = 1.0
    caras = [[COLORES[indice] for indice in fila] for fila in clases.tolist()]
    detalles = {}
    for cara, ruta, colores, confs in zip(ORDEN_CAPTURA, rutas, caras, confianzas.tolist()):
        detalles[cara] = []
        grid, debug, _ = _detectar_facelets(cv2.imread(ruta))
        for i, (sticker, color, confianza) in enumerate(zip(grid, colores, confs), 1):
            detalles[cara].append({"sticker": i, "color": color, "confianza": confianza})
            x, y = int(sticker["cx"]), int(sticker["cy"])
            cv2.putText(debug, f"{i}:{color[:3]} {confianza:.0%}", (max(2, x-34), max(14, y-20)),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.38, (255, 255, 0), 1, cv2.LINE_AA)
        cv2.imwrite(f"cap_recon/cara_{cara}_conjunto.jpg", debug)
    resultado = {
        "ok": False, "metodo": "Modelo conjunto de seis fotos", "caras": caras,
        "centros": POSICION_A_COLOR_UI, "detalles": detalles,
        "conteos": {c: sum(fila.count(c) for fila in caras) for c in COLORES},
    }
    try:
        cadena, solucion = _validar_lectura(caras)
        resultado.update(ok=True, cadena=cadena, solucion_validacion=solucion)
    except ValueError as exc:
        resultado["error"] = str(exc)
    return resultado


if __name__ == "__main__":
    with redirect_stdout(sys.stderr):
        import torch

        from reconocimiento_yolo import clasificar_cara_yolo, refinar_yolo_con_centros
        from reconocimiento_colores import ORDEN_CAPTURA

        torch.set_num_threads(4)
        rutas = [f"capturas/captura{i * 10 + 1}.jpg" for i in range(1, 7)]
        if "--conjunto" in sys.argv[1:]:
            resultado = analizar_conjunto(rutas)
        else:
            lecturas = {}
            for i, (cara, ruta) in enumerate(zip(ORDEN_CAPTURA, rutas), 1):
                print(f"Analizando foto {i}/6 ({cara})", file=sys.stderr, flush=True)
                lecturas[cara] = clasificar_cara_yolo(ruta, cara, f"cara_{cara}_yolo.jpg")
            resultado = refinar_yolo_con_centros(lecturas)
    print(json.dumps(resultado, ensure_ascii=True))
