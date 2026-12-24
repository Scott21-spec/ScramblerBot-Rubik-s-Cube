# ScramblerBot - Rubik's Cube for WCA Competitions

Robot capaz de mezclar o resolver un cubo de Rubik 3×3 oficial de *speedcubing* utilizando dos servomotores, una cámara fija, una PCB propia e inteligencia artificial para la detección de colores.

Está pensado para reducir el error humano en competencias de la **WCA** (*World Cube Association*), ya que basta con colocar un cubo estándar dentro del robot sin necesidad de modificarlo ni utilizar cubos especiales para reconocer su estado.

---

## Modos de uso

* **Modo Resolver:** Con el cubo en cualquier estado mezclado (en la pose inicial de centros), el robot escanea las 6 caras, analiza los colores mediante el modelo neuronal entrenado, valida el estado de 54 posiciones, calcula y muestra la solución con el algoritmo de **Kociemba** y ejecuta mecánicamente los movimientos hasta resolverlo.
* **Modo Mezclar:** Partiendo del cubo resuelto (blanco arriba, verde al frente y rojo a la derecha), ejecuta los movimientos de una secuencia cargada desde un archivo `.txt` o generada aleatoriamente. El ESP32 recibe un giro por vez y la interfaz actualiza el progreso con cada confirmación. Al finalizar la mezcla, el robot reorienta el cubo (blanco arriba y verde al frente), escanea las 6 caras y compara los 54 stickers leídos contra el estado esperado, registrando también el tiempo en el historial.
* **Modo Ajustes:** Permite calibrar las posiciones de los servomotores (inferior y superior), probar movimientos independientes del cubo y ejecutar un escaneo de prueba de las 6 caras con su reconocimiento de colores.
* **Modo Cámara:** Permite probar la cámara de forma independiente capturando una imagen para verificar la comunicación y la recepción de la foto.

---

## Visión y entrenamiento

El reconocimiento de colores utiliza un enfoque de **aprendizaje supervisado** basado en un **modelo conjunto (CNN + Transformer)**:

* **Dataset:** **67 escaneos** (**402 fotos** en total), incluyendo **31 escaneos nuevos**.
* **Entrenamiento supervisado:** Se etiquetó por color la cuadrícula 3×3 de cada cara, variando el brillo y la orientación, y dando mayor peso a los casos difíciles de distinguir entre **rojo** y **naranja**.
* **Modelo conjunto (CNN + Transformer):** Una **CNN** analiza una imagen de **96×96** por cara y un **Transformer** combina la información de las seis caras para clasificar los **48 stickers** restantes. La pose inicial del cubo determina el color de los **6 centros**.
* **Validación del estado:** Los 48 stickers clasificados junto con los 6 centros completan el estado de **54 posiciones**, que Python valida antes de habilitar la resolución.
* **Resultado:** Tras el último entrenamiento, el modelo acertó **48 de 48 stickers** en un escaneo de prueba fuera del conjunto de entrenamiento.

> Las capturas de las caras se encuentran dentro de la carpeta `software/python/capturas`.

---

## Algoritmo de resolución (Kociemba)

Para calcular la solución a partir de las 54 posiciones (`U R F D L B`), el sistema emplea el **algoritmo de dos fases de Kociemba**:

1. **Fase 1 (Llegar a G1):** Prueba giros de las seis caras hasta orientar aristas y esquinas y llevar las cuatro aristas de la capa intermedia a esa capa.
2. **Fase 2 (Resolver el cubo):** Desde G1, ordena el cubo utilizando únicamente giros de `U` y `D` y medias vueltas de `R`, `L`, `F` y `B`, uniendo los giros de ambas fases.
3. **Búsqueda con poda:** Utiliza tablas precalculadas que indican el mínimo de giros necesarios para cada fase; si ese mínimo supera los giros restantes dentro del límite actual, descarta ese camino y evalúa otras llegadas a G1 para obtener una solución más corta.

---

## Hardware y PCB

El diseño electrónico está integrado en una PCB propia alimentada por USB-C con un cargador de celular de **5 V · 3 A**:

| Componente | Detalle | Conexión |
| :--- | :--- | :--- |
| **Microcontrolador** | ESP32-S3-WROOM-1 (N8R8, Wi-Fi 2,4 GHz) | Red local 802.11 con la PC |
| **Cámara** | Arducam Mini 5MP Plus (OV5642, JPEG 640×480) | SPI 4 MHz (GPIO 48/47/21/14) · I²C/SCCB (GPIO 13/12) |
| **Pantalla** | LCD 16×2 con adaptador PCF8574 | I²C (GPIO 1 / 2) |
| **Servo superior** | MG996R (brazo de sujeción y volteo) | PWM (GPIO 6) |
| **Servo inferior** | DS3240 de 270° (base giratoria) | PWM (GPIO 7) |

---

## Comunicación MQTT

La PC (Python) y el ESP32 se comunican mediante **MQTT** (publicación y suscripción) usando tres tópicos:

| Tópico | Sentido | Contenido |
| :--- | :--- | :--- |
| `scramblerbot/bot1/comandos` | Python → ESP32 | Órdenes JSON (girar, orientar, capturar foto, siguiente posición, detener) |
| `scramblerbot/bot1/estado` | ESP32 → Python | Confirmación o error JSON (`movimiento_ok`, `orientar_ok`, `foto_ok`, etc.) |
| `scramblerbot/bot1/imagen/<n>` | ESP32 → Python | Imagen JPEG de la captura *n* |

Python mantiene un giro pendiente por vez y espera su confirmación antes de publicar el siguiente; si vence la espera sin respuesta, interrumpe la secuencia por seguridad. Además, durante el escaneo la cámara congela el balance de blancos, la exposición y la ganancia tras capturar la primera cara (`U`) y restaura el modo automático al finalizar.

---

Proyecto de la materia **Proyecto 4** de la carrera **Mecatrónica** — Facultad de Ingeniería, Universidad Nacional de Asunción — San Lorenzo, Paraguay.

Para más info: https://creative-travesseiro-ce62f5.netlify.app/#1
