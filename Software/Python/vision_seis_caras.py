"""Clasificación conjunta de las seis imágenes de un escaneo."""
from pathlib import Path

import cv2
import numpy as np
import torch
from torch import nn

ORDEN_CAPTURA = ["U", "B", "D", "F", "R", "L"]

POSICION_A_COLOR_UI = {
    "U": "Blanco",
    "R": "Rojo",
    "F": "Verde",
    "D": "Amarillo",
    "L": "Naranja",
    "B": "Azul",
}

COLORES = tuple(POSICION_A_COLOR_UI[cara] for cara in ORDEN_CAPTURA)
TAMANO = 96
PESOS = Path(__file__).resolve().parent / "archivos" / "vision_seis_caras.pt"


def leer_fotos(rutas):
    imagenes = []
    for ruta in rutas:
        imagen = cv2.imread(str(ruta))
        if imagen is None:
            raise ValueError(f"No se pudo leer {ruta}")
        imagen = cv2.resize(imagen, (TAMANO, TAMANO), interpolation=cv2.INTER_AREA)
        imagenes.append(cv2.cvtColor(imagen, cv2.COLOR_BGR2RGB))
    return torch.from_numpy(np.stack(imagenes)).permute(0, 3, 1, 2)


class VisionSeisCaras(nn.Module):
    def __init__(self):
        super().__init__()
        self.encoder = nn.Sequential(
            nn.Conv2d(3, 24, 5, stride=2, padding=2),
            nn.BatchNorm2d(24),
            nn.GELU(),
            nn.Conv2d(24, 48, 3, stride=2, padding=1),
            nn.BatchNorm2d(48),
            nn.GELU(),
            nn.Conv2d(48, 64, 3, stride=2, padding=1),
            nn.BatchNorm2d(64),
            nn.GELU(),
            nn.AdaptiveAvgPool2d((3, 3)),
        )
        self.posicion = nn.Parameter(torch.zeros(9, 64))
        self.identidad_centro = nn.Embedding(6, 64)
        self.contexto = nn.TransformerEncoder(
            nn.TransformerEncoderLayer(64, 4, 128, dropout=0.1, batch_first=True),
            num_layers=2,
        )
        self.salida = nn.Linear(64, len(COLORES))

    def forward(self, imagenes, centros):
        cantidad = imagenes.shape[0]
        rasgos = self.encoder(imagenes.flatten(0, 1))
        rasgos = rasgos.flatten(2).transpose(1, 2).reshape(cantidad, 6, 9, 64)
        rasgos = rasgos + self.posicion
        marcas = torch.zeros_like(rasgos)
        marcas[:, :, 4] = self.identidad_centro(centros)
        return self.salida(self.contexto((rasgos + marcas).flatten(1, 2))).reshape(
            cantidad, 6, 9, len(COLORES)
        )
