const modes = {
    resolver: { color: 'var(--neon-resolver, #00FF66)', text: 'RESOLVER' },
    mezclar:  { color: 'var(--neon-mezclar, #FF7700)',  text: 'MEZCLAR' },
    camara:   { color: 'var(--neon-camara, #0088FF)',   text: 'CÁMARA' },
    ajustes:  { color: 'var(--neon-ajustes, #FFE600)',  text: 'AJUSTES' }
};

const COLOR_MAP = {
    'BLANCO': '#FFFFFF', 'Blanco': '#FFFFFF', 'w': '#FFFFFF', 'W': '#FFFFFF', 'U': '#FFFFFF',
    'NARANJA': '#FF7700', 'Naranja': '#FF7700', 'o': '#FF7700', 'O': '#FF7700', 'L': '#FF7700',
    'VERDE': '#00FF66', 'Verde': '#00FF66', 'g': '#00FF66', 'G': '#00FF66', 'F': '#00FF66',
    'ROJO': '#FF2244', 'Rojo': '#FF2244', 'r': '#FF2244', 'R': '#FF2244',
    'AZUL': '#0088FF', 'Azul': '#0088FF', 'b': '#0088FF', 'B': '#0088FF',
    'AMARILLO': '#FFE600', 'Amarillo': '#FFE600', 'y': '#FFE600', 'Y': '#FFE600', 'D': '#FFE600'
};

const ESTADO_RESUELTO = {
    'U': Array(9).fill('w'),
    'L': Array(9).fill('o'),
    'F': Array(9).fill('g'),
    'R': Array(9).fill('r'),
    'B': Array(9).fill('b'),
    'D': Array(9).fill('y')
};

// Mapeo matemático de los 54 stickers a las 27 piezas 3D reales del motor
const faceMapping = {
    'U': [ [-1,-1,-1], [0,-1,-1], [1,-1,-1], [-1,-1,0], [0,-1,0], [1,-1,0], [-1,-1,1], [0,-1,1], [1,-1,1] ],
    'F': [ [-1,-1,1],  [0,-1,1],  [1,-1,1],  [-1,0,1],  [0,0,1],  [1,0,1],  [-1,1,1],  [0,1,1],  [1,1,1] ],
    'R': [ [1,-1,1],   [1,-1,0],  [1,-1,-1], [1,0,1],   [1,0,0],  [1,0,-1], [1,1,1],   [1,1,0],  [1,1,-1] ],
    'B': [ [1,-1,-1],  [0,-1,-1], [-1,-1,-1],[1,0,-1],  [0,0,-1], [-1,0,-1],[1,1,-1],  [0,1,-1], [-1,1,-1] ],
    'L': [ [-1,-1,-1], [-1,-1,0], [-1,-1,1], [-1,0,-1], [-1,0,0], [-1,0,1], [-1,1,-1], [-1,1,0], [-1,1,1] ],
    'D': [ [-1,1,1],   [0,1,1],   [1,1,1],   [-1,1,0],  [0,1,0],  [1,1,0],  [-1,1,-1], [0,1,-1], [1,1,-1] ]
};

let isDragging = false;
let isConnected = false;
let isEnded = false;
let isMoving = false;
let isUnfolded = false;
let isHistorialOpen = false;
let isResumenOpen = false;
let pendienteTipoConsulta = null; // 'historial' | 'resumen' | null
let currentMode = 'resolver';

// Estados de cubo guardados para los resúmenes
let estadoInicialResolver = null;
let estadoFinalMezclar = null;

// Banderas para habilitar el botón VER resumen solo al finalizar cada proceso
let resolverCompletado = false;
let mezclarCompletado = false;

// Estados de flujo compatibles con mainv2.py
// RESOLVER: 'INICIAR' | 'ESCANEANDO' | 'RESOLVER' | 'EJECUTANDO'
let resolverStep = 'INICIAR';
// MEZCLAR: 'INICIAR' | 'EJECUTANDO'
let mezclarStep = 'INICIAR';
// CÁMARA / ESCANEO: 'INACTIVO' | 'PROBANDO' | 'ESCANEANDO' | 'DATASET'
let camaraStep = 'INACTIVO';

let previousMousePosition = { x: 0, y: 0 };
let cubeRotations = { x: -20, y: -45 };
let ws = null;
let currentMezcla = "";
let movimientoAjustesSeleccionado = "";

// ---------------- GENERADOR MOTOR 3D ----------------
function initCube(containerId) {
    const cube = document.getElementById(containerId);
    if (!cube) return;
    cube.innerHTML = '';

    for (let x = -1; x <= 1; x++) {
        for (let y = -1; y <= 1; y++) {
            for (let z = -1; z <= 1; z++) {
                const cubie = document.createElement('div');
                cubie.className = `cubie cubie-${x}-${y}-${z}`;
                cubie.dataset.x = x;
                cubie.dataset.y = y;
                cubie.dataset.z = z;
                cubie.style.transform = `translate3d(${x * 56}px, ${y * 56}px, ${z * 56}px)`;

                const faces = [
                    { dir: 'U', rx: 90,  ry: 0,   rz: 0, tz: 28 },
                    { dir: 'D', rx: -90, ry: 0,   rz: 0, tz: 28 },
                    { dir: 'F', rx: 0,   ry: 0,   rz: 0, tz: 28 },
                    { dir: 'B', rx: 180, ry: 0,   rz: 0, tz: 28 },
                    { dir: 'R', rx: 0,   ry: 90,  rz: 0, tz: 28 },
                    { dir: 'L', rx: 0,   ry: -90, rz: 0, tz: 28 }
                ];

                faces.forEach(f => {
                    const face = document.createElement('div');
                    face.className = `cubie-face face-${f.dir}`;
                    face.style.transform = `rotateX(${f.rx}deg) rotateY(${f.ry}deg) rotateZ(${f.rz}deg) translateZ(${f.tz}px)`;
                    cubie.appendChild(face);
                });
                cube.appendChild(cubie);
            }
        }
    }
}

initCube('cube-3d-resolver');
initCube('cube-3d-mezclar');
initCube('cube-3d-ajustes');

// Enganche automático del botón Ver Historial de la barra superior (sin onclick en el HTML)
const btnHistorialTop = document.getElementById('btn-historial');
if (btnHistorialTop) {
    btnHistorialTop.addEventListener('click', verHistorial);
}

// ---------------- UTILIDADES ----------------
function withCacheBuster(url) {
    if (!url) return '';
    const sep = url.includes('?') ? '&' : '?';
    return `${url}${sep}t=${Date.now()}`;
}

function clonarEstadoCubo(estado) {
    if (!estado) return null;
    try {
        return JSON.parse(JSON.stringify(estado));
    } catch (_) {
        return null;
    }
}

function hayModalAbierto() {
    return isUnfolded || isHistorialOpen || isResumenOpen;
}

function estaEnProcesoActivo() {
    return (
        resolverStep === 'ESCANEANDO' ||
        resolverStep === 'EJECUTANDO' ||
        mezclarStep === 'EJECUTANDO' ||
        camaraStep !== 'INACTIVO' ||
        isMoving
    );
}

function escaparHTML(texto) {
    return String(texto ?? '')
        .replace(/&/g, '&amp;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;');
}

function formatearFechaHora(fechaRaw) {
    if (!fechaRaw) return '-';
    const str = String(fechaRaw).trim();
    // Si viene en formato ISO: YYYY-MM-DDTHH:MM:SS o YYYY-MM-DD HH:MM:SS
    const matchISO = str.match(/^(\d{4})-(\d{2})-(\d{2})[T\s](\d{2}:\d{2}(?::\d{2})?)/);
    if (matchISO) {
        return `${matchISO[3]}/${matchISO[2]}/${matchISO[1]} ${matchISO[4]}`;
    }
    return str;
}

function parsearSegundos(val) {
    if (val === null || val === undefined || val === '') return null;
    const num = Number(val);
    return Number.isFinite(num) ? num : null;
}

function formatearSegundos(num) {
    if (num === null || num === undefined || !Number.isFinite(num)) return '-';
    return `${num.toFixed(2)} s`;
}

function calcularTiempoTotal(t1, t2) {
    if (t1 === null && t2 === null) return null;
    return (t1 ?? 0) + (t2 ?? 0);
}

function contarMovimientos(secuencia) {
    const limpia = String(secuencia || '').trim();
    if (!limpia) return 0;
    return limpia.split(/\s+/).length;
}

// ---------------- COMUNICACIÓN WEBSOCKET ----------------
function conectarServidor() {
    ws = new WebSocket('ws://127.0.0.1:8000/ws');

    ws.onopen = () => {
        isConnected = true;
        logTerminal("Conexión establecida con ScramblerBot.");
        const dot = document.getElementById('esp-status-dot');
        const txt = document.getElementById('esp-status-text');
        if (dot) dot.className = 'dot green-dot';
        if (txt) txt.innerText = 'CONECTADO';
    };

    ws.onmessage = (event) => {
        const respuesta = JSON.parse(event.data);

        switch (respuesta.tipo) {
            case "terminal":
                logTerminal(respuesta.mensaje);
                manejarMensajesErrorBackend(respuesta.mensaje);
                break;

            case "cargar_servos":
                if (respuesta.config) {
                    for (const [id, angulo] of Object.entries(respuesta.config)) {
                        actualizarDOMServo(id, angulo);
                    }
                }
                break;

            case "estado_resolver_actualizado":
                if (respuesta.estado) {
                    if (resolverStep !== 'EJECUTANDO') {
                        estadoInicialResolver = clonarEstadoCubo(respuesta.estado);
                    }
                    if (currentMode === 'resolver') {
                        renderizarEstadoCubo(respuesta.estado);
                    }
                }
                break;

            // ---------------- RESOLVER ----------------
            case "movimientos_resolver": {
                const solucion = (respuesta.datos || "").trim();
                const movesList = document.getElementById('moves-list-resolver');
                const movesText = document.getElementById('moves-text-resolver');
                const progressText = document.getElementById('progress-text-resolver');
                const progressFill = document.getElementById('progress-fill-resolver');

                if (movesList) movesList.innerText = solucion;
                const totalMovimientos = solucion ? solucion.split(/\s+/).length : 0;
                if (movesText) movesText.innerText = ` / ${totalMovimientos}`;
                if (progressText) progressText.innerText = "0";
                if (progressFill) progressFill.style.width = "0%";
                break;
            }

            case "resolver_revision":
                resolverStep = 'RESOLVER';
                isMoving = false;
                updateResolverUI();
                logTerminal(respuesta.mensaje || "Revisá el cubo. Pulsá RESOLVER para calcular y ejecutar la solución.");
                break;

            case "tiempo_resolver": {
                const seg = respuesta.tiempo_resolucion_s;
                logTerminal(`Tiempo de resolución: ${seg} s.`);
                break;
            }

            case "resolver_fin":
                resolverStep = 'INICIAR';
                isMoving = false;
                resolverCompletado = true;
                updateResolverUI();
                break;

            // ---------------- MEZCLAR ----------------
            case "secuencia_leida":
            case "preparar_mezcla":
                if (respuesta.tipo === "secuencia_leida") {
                    mezclarCompletado = false;
                    updateMezclarUI();
                    currentMezcla = (respuesta.datos || "").trim();
                    const movesList = document.getElementById('moves-list-mezclar');
                    const movesText = document.getElementById('moves-text-mezclar');
                    const progressText = document.getElementById('progress-text-mezclar');
                    const progressFill = document.getElementById('progress-fill-mezclar');

                    if (movesList) movesList.innerText = currentMezcla;
                    const totalMovimientos = currentMezcla ? currentMezcla.split(/\s+/).length : 0;
                    if (movesText) movesText.innerText = ` / ${totalMovimientos}`;
                    if (progressText) progressText.innerText = "0";
                    if (progressFill) progressFill.style.width = "0%";
                }

                const controls = document.getElementById('scramble-controls');
                const viewer = document.getElementById('cube-viewer-mezclar');
                if (controls) controls.classList.add('hidden');
                if (viewer) viewer.classList.remove('hidden');

                if (respuesta.estado) {
                    estadoFinalMezclar = clonarEstadoCubo(respuesta.estado);
                    renderizarEstadoCubo(respuesta.estado);
                }
                break;

            case "tiempo_mezclar": {
                const seg = respuesta.tiempo_mezcla_s;
                logTerminal(`Tiempo de mezcla: ${seg} s.`);
                break;
            }

            // ---------------- CUBO 3D Y PROGRESO ----------------
            case "actualizar_estado_cubo": {
                const modoCubo = respuesta.modo || currentMode;
                if (respuesta.estado) {
                    if (modoCubo === 'resolver' && (resolverStep !== 'EJECUTANDO' || respuesta.progreso === 0)) {
                        estadoInicialResolver = clonarEstadoCubo(respuesta.estado);
                    } else if (modoCubo === 'mezclar') {
                        estadoFinalMezclar = clonarEstadoCubo(respuesta.estado);
                    }
                }

                if (respuesta.animar && respuesta.movimiento) {
                    animarMovimientoYCubo(respuesta.movimiento, respuesta.estado);
                } else {
                    renderizarEstadoCubo(respuesta.estado);
                }

                if (respuesta.progreso !== undefined && respuesta.total !== undefined) {
                    const modo = respuesta.modo || 'resolver';
                    const pText = document.getElementById(`progress-text-${modo}`);
                    const pFill = document.getElementById(`progress-fill-${modo}`);
                    if (pText) pText.innerText = respuesta.progreso;
                    if (pFill && respuesta.total > 0) {
                        pFill.style.width = `${(respuesta.progreso / respuesta.total) * 100}%`;
                    }
                }
                break;
            }

            case "proceso_completado":
                isEnded = true;
                if (mezclarStep === 'EJECUTANDO') {
                    mezclarStep = 'INICIAR';
                    isMoving = false;
                    mezclarCompletado = true;
                    updateMezclarUI();
                } else if (resolverStep === 'EJECUTANDO') {
                    resolverStep = 'INICIAR';
                    isMoving = false;
                    resolverCompletado = true;
                    updateResolverUI();
                } else if (camaraStep === 'ESCANEANDO') {
                    camaraStep = 'INACTIVO';
                    isMoving = false;
                    updateCamaraUI();
                }
                break;

            // ---------------- HISTORIAL Y RESÚMENES ----------------
            case "historial_resolver": {
                const esResumen = Boolean(respuesta.resumen) || pendienteTipoConsulta === 'resumen';
                pendienteTipoConsulta = null;
                mostrarHistorial('resolver', respuesta.filas || [], esResumen, respuesta.error || '');
                break;
            }

            case "historial_mezclar": {
                const esResumen = Boolean(respuesta.resumen) || pendienteTipoConsulta === 'resumen';
                pendienteTipoConsulta = null;
                mostrarHistorial('mezclar', respuesta.filas || [], esResumen, respuesta.error || '');
                break;
            }

            // ---------------- MODO CÁMARA / VISIÓN ----------------
            case "imagen_capturada": {
                const info = `Captura #${respuesta.numero} | ${respuesta.bytes} bytes | JPEG ${respuesta.jpeg_valido ? 'válido' : 'inválido'}`;
                mostrarImagenCamara(respuesta.url, info);
                if (respuesta.jpeg_valido === false && camaraStep === 'PROBANDO') {
                    camaraStep = 'INACTIVO';
                    isMoving = false;
                    updateCamaraUI();
                }
                break;
            }

            case "vision_inicio":
                actualizarEstadoCamara(respuesta.mensaje || "Escaneo de visión iniciado...");
                logTerminal(respuesta.mensaje || "Escaneo de visión iniciado...");
                break;

            case "vision_prueba_resultado": {
                const msg = `Prueba OK: ${respuesta.detectados ?? '?'}/9 facelets | Modo: ${respuesta.modo || '-'}`;
                actualizarEstadoCamara(msg);
                if (respuesta.debug_url) {
                    mostrarImagenCamara(respuesta.debug_url, msg);
                }
                if (camaraStep === 'PROBANDO') {
                    camaraStep = 'INACTIVO';
                    isMoving = false;
                    updateCamaraUI();
                }
                break;
            }

            case "vision_cara_resultado": {
                const msg = `Cara ${respuesta.cara} (${respuesta.numero}/6) | Conf. media: ${formatearConfianza(respuesta.confianza_media)} (mín ${formatearConfianza(respuesta.confianza_minima)})`;
                if (respuesta.debug_url) {
                    mostrarImagenCamara(respuesta.debug_url, msg);
                } else {
                    actualizarEstadoCamara(msg);
                }
                break;
            }

            case "vision_resultado_cubo": {
                const ok = Boolean(respuesta.ok);
                const resumen = ok
                    ? `Cubo válido (${respuesta.metodo || 'visión'}) | Conf. media: ${formatearConfianza(respuesta.confianza_media)} | Conf. mín: ${formatearConfianza(respuesta.confianza_minima)}`
                    : `Lectura inválida: ${respuesta.error || 'estado incoherente'}`;
                actualizarEstadoCamara(resumen);
                logTerminal(resumen);
                if (!ok && camaraStep === 'ESCANEANDO') {
                    camaraStep = 'INACTIVO';
                    isMoving = false;
                    updateCamaraUI();
                }
                break;
            }

            // ---------------- DATASET MEZCLADO ----------------
            case "dataset_inicio":
                actualizarEstadoCamara(`Dataset iniciado: ${respuesta.cantidad} lote(s) desde #${respuesta.primer_lote}`);
                break;

            case "dataset_lote_inicio":
                actualizarEstadoCamara(`Lote ${respuesta.numero}/${respuesta.total} (#${respuesta.lote}) | Mezcla: ${respuesta.secuencia}`);
                break;

            case "dataset_progreso":
                actualizarEstadoCamara(`Dataset ${respuesta.etapa}: ${respuesta.actual}/${respuesta.total} (${respuesta.movimiento})`);
                break;

            case "dataset_lote_guardado": {
                const texto = `Lote ${respuesta.numero}/${respuesta.total} guardado (${respuesta.muestras} muestras).`;
                if (respuesta.debug_url) {
                    mostrarImagenCamara(respuesta.debug_url, texto);
                } else {
                    actualizarEstadoCamara(texto);
                }
                break;
            }

            case "dataset_fin":
                actualizarEstadoCamara(`Dataset finalizado: ${respuesta.completados} lote(s) en ${respuesta.carpeta}.`);
                camaraStep = 'INACTIVO';
                isMoving = false;
                updateCamaraUI();
                break;

            case "dataset_error":
                actualizarEstadoCamara(`Error en dataset: ${respuesta.mensaje}`);
                logTerminal(`Error en dataset: ${respuesta.mensaje}`);
                camaraStep = 'INACTIVO';
                isMoving = false;
                updateCamaraUI();
                break;
        }
    };

    ws.onclose = () => {
        isConnected = false;
        resetResolverState();
        resetMezclarState();
        resetCamaraState();
        logTerminal("Servidor desconectado. Reintentando...");
        const dot = document.getElementById('esp-status-dot');
        const txt = document.getElementById('esp-status-text');
        if (dot) dot.className = 'dot red-dot';
        if (txt) txt.innerText = 'DESCONECTADO';
        setTimeout(conectarServidor, 3000);
    };
}

conectarServidor();

// Desbloqueo defensivo cuando mainv2.py reporta un error por terminal sin evento de cierre propio
function manejarMensajesErrorBackend(mensaje) {
    if (!mensaje) return;
    const m = mensaje.toLowerCase();

    if (mezclarStep === 'EJECUTANDO' && (
        m.includes('mezcla detenida') ||
        m.includes('mezcla interrumpida') ||
        m.includes('error en proceso mezclar') ||
        m.includes('proceso detenido')
    )) {
        mezclarStep = 'INICIAR';
        isMoving = false;
        updateMezclarUI();
    }

    if (camaraStep === 'PROBANDO' && (
        m.includes('no llegó la captura') ||
        m.includes('error en prueba de visión') ||
        m.includes('ya hay un proceso en ejecución') ||
        m.includes('error')
    )) {
        actualizarEstadoCamara(mensaje);
        camaraStep = 'INACTIVO';
        isMoving = false;
        updateCamaraUI();
    }

    if (camaraStep === 'ESCANEANDO' && (
        m.includes('error en proceso captura') ||
        m.includes('error al recibir la cara') ||
        m.includes('error al posicionar') ||
        m.includes('error analizando las seis fotos') ||
        m.includes('demasiado oscura') ||
        m.includes('falta modelos/') ||
        m.includes('ya hay un proceso en ejecución')
    )) {
        actualizarEstadoCamara(mensaje);
        camaraStep = 'INACTIVO';
        isMoving = false;
        updateCamaraUI();
    }
}

// ---------------- RENDERIZADO Y ANIMACIONES FLUIDAS 3D ----------------
function obtenerColorHex(colorNombre) {
    if (!colorNombre) return '#FFFFFF';
    return COLOR_MAP[colorNombre] || COLOR_MAP[String(colorNombre).toUpperCase()] || '#FFFFFF';
}

function renderizarEstadoCubo(estado) {
    if (!estado) return;

    document.querySelectorAll('.cubie-face').forEach(f => {
        f.style.backgroundColor = '#000';
    });

    for (const [cara, stickers] of Object.entries(estado)) {
        if (!faceMapping[cara] || !Array.isArray(stickers)) continue;
        stickers.forEach((colorNombre, idx) => {
            const colorHex = obtenerColorHex(colorNombre);
            const coords = faceMapping[cara][idx];
            if (!coords) return;

            document.querySelectorAll(`.cubie-${coords[0]}-${coords[1]}-${coords[2]} .face-${cara}`).forEach(faceEl => {
                faceEl.style.backgroundColor = colorHex;
            });

            document.querySelectorAll(`.unfolded-cube [data-face="${cara}"] [data-idx="${idx}"]`).forEach(el => {
                el.style.backgroundColor = colorHex;
            });
        });
    }
}

function renderizarCubo2DResumen(estado) {
    const contenedor = document.getElementById('resumen-unfolded-cube');
    if (!contenedor) return;

    contenedor.querySelectorAll('.sticker').forEach(el => {
        el.style.backgroundColor = '#000';
    });

    const estadoRender = estado || ESTADO_RESUELTO;
    for (const [cara, stickers] of Object.entries(estadoRender)) {
        if (!Array.isArray(stickers)) continue;
        stickers.forEach((colorNombre, idx) => {
            const colorHex = obtenerColorHex(colorNombre);
            const stickerEl = contenedor.querySelector(`[data-face="${cara}"] [data-idx="${idx}"]`);
            if (stickerEl) stickerEl.style.backgroundColor = colorHex;
        });
    }
}

function animarMovimientoYCubo(movimiento, nuevoEstado) {
    const cara = movimiento[0].toUpperCase();
    const mod = movimiento.slice(1) || "";

    const viewActiva = document.querySelector('.view.active');
    const cubeActivo = viewActiva ? viewActiva.querySelector('.cube-3d') : null;
    if (!cubeActivo) return renderizarEstadoCubo(nuevoEstado);

    let selector = '';
    let axis = '';
    let deg = 90;
    if (cara === 'U') { selector = '[data-y="-1"]'; axis = 'Y'; deg = -90; }
    if (cara === 'D') { selector = '[data-y="1"]';  axis = 'Y'; deg = 90;  }
    if (cara === 'F') { selector = '[data-z="1"]';  axis = 'Z'; deg = 90;  }
    if (cara === 'B') { selector = '[data-z="-1"]'; axis = 'Z'; deg = -90; }
    if (cara === 'R') { selector = '[data-x="1"]';  axis = 'X'; deg = 90;  }
    if (cara === 'L') { selector = '[data-x="-1"]'; axis = 'X'; deg = -90; }

    if (!selector) return renderizarEstadoCubo(nuevoEstado);

    if (mod === "'") deg = -deg;
    if (mod === "2") deg = deg * 2;

    const piezasGirando = cubeActivo.querySelectorAll(`.cubie${selector}`);
    const pivot = document.createElement('div');
    pivot.className = 'pivot';
    cubeActivo.appendChild(pivot);

    piezasGirando.forEach(c => pivot.appendChild(c));
    void pivot.offsetWidth;

    pivot.style.transition = 'transform 0.35s ease-in-out';
    pivot.style.transform = `rotate${axis}(${deg}deg)`;

    setTimeout(() => {
        piezasGirando.forEach(c => cubeActivo.appendChild(c));
        pivot.remove();
        renderizarEstadoCubo(nuevoEstado);
    }, 360);
}

// ---------------- NAVEGACIÓN Y CONTROLES DOM ----------------
function setMode(modeId) {
    if (!modes[modeId]) return;
    if (hayModalAbierto() || estaEnProcesoActivo()) return;

    // Si el usuario sale de Resolver durante la pausa de revisión, cancelamos la espera en main.py
    const estabaEnRevision = (resolverStep === 'RESOLVER');
    if (estabaEnRevision && isConnected && ws && ws.readyState === WebSocket.OPEN) {
        ws.send(JSON.stringify({ comando: "detener_proceso" }));
    }

    currentMode = modeId;
    resetResolverState();
    resetMezclarState();
    resetCamaraState();

    isEnded = false;
    currentMezcla = "";
    resolverCompletado = false;
    mezclarCompletado = false;

    document.querySelectorAll('.nav-btn').forEach(btn => btn.classList.remove('active'));
    const activeBtn = document.getElementById(`btn-${modeId}`);
    if (activeBtn) activeBtn.classList.add('active');

    document.documentElement.style.setProperty('--active-neon', modes[modeId].color);

    const titleText = document.getElementById('current-mode-text');
    if (titleText) {
        titleText.innerText = modes[modeId].text;
        titleText.style.color = modes[modeId].color;
        titleText.style.textShadow = `0 0 8px ${modes[modeId].color}`;
    }

    document.querySelectorAll('.view').forEach(view => view.classList.remove('active'));
    const activeView = document.getElementById(`view-${modeId}`);
    if (activeView) activeView.classList.add('active');

    const btnHistorial = document.getElementById('btn-historial');
    if (btnHistorial) {
        btnHistorial.style.visibility = (modeId === 'ajustes' || modeId === 'camara') ? 'hidden' : 'visible';
    }

    if (!estabaEnRevision && isConnected && ws && ws.readyState === WebSocket.OPEN) {
        ws.send(JSON.stringify({ comando: "resetear_orientacion" }));
    }

    if (modeId === 'resolver' || modeId === 'ajustes') {
        renderizarEstadoCubo(ESTADO_RESUELTO);
    }

    if (modeId === 'mezclar') {
        // Limpiar la secuencia anterior de MEZCLAR (solo si no hay un proceso corriendo)
        if (!isMoving) { // usá tu variable/bandera de proceso activo si tenés una
            const listaMezclar = document.getElementById("moves-list-mezclar");
            if (listaMezclar) listaMezclar.textContent = "";

            // Resetear también el contador (0 / 0) y la barra de progreso
            // (ajustá estos IDs a los que tengas dentro de .progress-container)
            const pasoActual = document.getElementById("progress-text-mezclar");
            const pasoTotal  = document.getElementById("moves-text-mezclar");
            const barra      = document.getElementById("progress-fill-mezclar");

            if (pasoActual) pasoActual.textContent = "0";
            if (pasoTotal)  pasoTotal.textContent  = "/ 0";
            if (barra)      barra.style.width      = "0%";

            // Vaciar también la variable JS donde guardás la secuencia cargada/generada
            // (reemplazá "secuenciaActual" por el nombre real de tu variable)
            secuenciaActual = "";
        }
        const controls = document.getElementById('scramble-controls');
        const viewer = document.getElementById('cube-viewer-mezclar');
        if (controls) controls.classList.remove('hidden');
        if (viewer) viewer.classList.add('hidden');
    }
}

function logTerminal(message) {
    const output = document.getElementById('terminal-output');
    if (!output) return;
    const now = new Date();
    const dia = String(now.getDate()).padStart(2, '0');
    const mes = String(now.getMonth() + 1).padStart(2, '0');
    const anho = now.getFullYear();
    const hora = String(now.getHours()).padStart(2, '0');
    const minutos = String(now.getMinutes()).padStart(2, '0');
    output.innerText = `${dia}/${mes}/${anho} ${hora}:${minutos} - [STATUS]: ${message}`;
}

// Interacción 3D Global con Mouse
document.addEventListener('mousedown', (e) => {
    if (hayModalAbierto()) return;
    if (e.target.closest('.scene')) {
        isDragging = true;
        previousMousePosition = { x: e.clientX, y: e.clientY };
    }
});

document.addEventListener('mousemove', (e) => {
    if (isDragging && !hayModalAbierto()) {
        const deltaMove = {
            x: e.clientX - previousMousePosition.x,
            y: e.clientY - previousMousePosition.y
        };
        cubeRotations.y += deltaMove.x * 0.6;
        cubeRotations.x -= deltaMove.y * 0.6;
        document.querySelectorAll('.cube-3d').forEach(cube => {
            cube.style.transform = `rotateX(${cubeRotations.x}deg) rotateY(${cubeRotations.y}deg)`;
        });
        previousMousePosition = { x: e.clientX, y: e.clientY };
    }
});

document.addEventListener('mouseup', () => { isDragging = false; });
document.addEventListener('mouseleave', () => { isDragging = false; });

// ---------------- ACCIONES GENERALES ----------------
function startProcess(mode) {
    if (hayModalAbierto()) return;
    if (mode === 'resolver') return handleResolverMainAction();
    if (mode === 'mezclar') return handleMezclarMainAction();
    if (mode === 'ajustes') return capturarCubo();
    if (mode === 'camara') return probarCamara();
}

function stopProcess() {
    if (hayModalAbierto()) return;
    if (!isConnected) return logTerminal("Error: Sin conexión al servidor.");
    ws.send(JSON.stringify({ comando: "detener_proceso" }));
    resolverCompletado = false;
    mezclarCompletado = false;
    resetResolverState();
    resetMezclarState();
    resetCamaraState();
    logTerminal("Proceso detenido por el usuario.");
}

function viewProcess(mode) {
    if (hayModalAbierto()) return;
    if (!isConnected) return logTerminal("Error: Sin conexión al servidor.");
    if (estaEnProcesoActivo()) return;

    if (mode === 'resolver' && !resolverCompletado) {
        return logTerminal("Aviso: Debes completar una resolución antes de ver el resumen.");
    }
    if (mode === 'mezclar' && !mezclarCompletado) {
        return logTerminal("Aviso: Debes realizar una mezcla antes de ver el resumen.");
    }

    pendienteTipoConsulta = 'resumen';
    ws.send(JSON.stringify({
        comando: mode === 'resolver' ? "recibir_resumen_resolver" : "recibir_resumen_mezclar"
    }));
}

function verHistorial() {
    if (hayModalAbierto()) return;
    if (!isConnected) return logTerminal("Error: Sin conexión al servidor.");
    if (estaEnProcesoActivo()) return;
    pendienteTipoConsulta = 'historial';
    if (currentMode === 'resolver') {
        ws.send(JSON.stringify({ comando: "ver_historial_resolver" }));
    } else if (currentMode === 'mezclar') {
        ws.send(JSON.stringify({ comando: "ver_historial_mezclar" }));
    }
}

// ---------------- VENTANAS MODALES: HISTORIAL Y RESUMEN ----------------
function mostrarHistorial(modo, filas, esResumen, error) {
    if (error) {
        logTerminal(error);
        return;
    }

    if (esResumen) {
        abrirResumenModal(modo, filas);
    } else {
        abrirHistorialModal(modo, filas);
    }
}

function abrirHistorialModal(modo, filas) {
    const modal = document.getElementById('historial-modal');
    const titleEl = document.getElementById('historial-modal-title');
    const countEl = document.getElementById('historial-modal-count');
    const theadEl = document.getElementById('historial-table-head');
    const tbodyEl = document.getElementById('historial-table-body');
    if (!modal || !theadEl || !tbodyEl) return;

    const esResolver = (modo === 'resolver');
    if (titleEl) {
        titleEl.innerText = esResolver ? 'HISTORIAL - RESOLVER' : 'HISTORIAL - MEZCLAR';
    }
    if (countEl) {
        countEl.innerText = `${filas.length} ${filas.length === 1 ? 'registro' : 'registros'}`;
    }

    // Encabezados de las 5 columnas según el modo
    if (esResolver) {
        theadEl.innerHTML = `
            <tr>
                <th class="col-fecha">Fecha y Hora</th>
                <th class="col-movs">Movimientos</th>
                <th class="col-tiempo">T. Escaneo</th>
                <th class="col-tiempo">T. Ejecución</th>
                <th class="col-tiempo">T. Total</th>
            </tr>
        `;
    } else {
        theadEl.innerHTML = `
            <tr>
                <th class="col-fecha">Fecha y Hora</th>
                <th class="col-movs">Secuencia</th>
                <th class="col-tiempo">T. Mezcla</th>
                <th class="col-tiempo">T. Escaneo</th>
                <th class="col-tiempo">T. Total</th>
            </tr>
        `;
    }

    if (!filas.length) {
        tbodyEl.innerHTML = `
            <tr>
                <td colspan="5" class="historial-empty-cell">
                    No hay registros guardados en el historial de ${modo}.
                </td>
            </tr>
        `;
    } else {
        tbodyEl.innerHTML = filas.map(fila => {
            const fechaFmt = escaparHTML(formatearFechaHora(fila.fecha));
            const movsFmt = escaparHTML(fila.movimientos || '-');

            if (esResolver) {
                const tEsc = parsearSegundos(fila.tiempo_escaneo_s);
                const tEje = parsearSegundos(fila.tiempo_resolucion_s);
                const tTot = calcularTiempoTotal(tEsc, tEje);

                return `
                    <tr>
                        <td class="col-fecha">${fechaFmt}</td>
                        <td class="col-movs"><div class="moves-scroll-cell">${movsFmt}</div></td>
                        <td class="col-tiempo">${formatearSegundos(tEsc)}</td>
                        <td class="col-tiempo">${formatearSegundos(tEje)}</td>
                        <td class="col-tiempo col-total">${formatearSegundos(tTot)}</td>
                    </tr>
                `;
            } else {
                const tMez = parsearSegundos(fila.tiempo_mezcla_s);
                const tEsc = parsearSegundos(fila.tiempo_escaneo_s);
                const tTot = calcularTiempoTotal(tMez, tEsc);

                return `
                    <tr>
                        <td class="col-fecha">${fechaFmt}</td>
                        <td class="col-movs"><div class="moves-scroll-cell">${movsFmt}</div></td>
                        <td class="col-tiempo">${formatearSegundos(tMez)}</td>
                        <td class="col-tiempo">${formatearSegundos(tEsc)}</td>
                        <td class="col-tiempo col-total">${formatearSegundos(tTot)}</td>
                    </tr>
                `;
            }
        }).join('');
    }

    modal.classList.remove('hidden');
    isHistorialOpen = true;
}

function cerrarHistorialModal() {
    const modal = document.getElementById('historial-modal');
    if (modal) modal.classList.add('hidden');
    isHistorialOpen = false;
}

function abrirResumenModal(modo, filas) {
    if (!filas || !filas.length) {
        logTerminal(`No hay registros en el historial de ${modo} para mostrar resumen.`);
        return;
    }

    const modal = document.getElementById('resumen-modal');
    const titleEl = document.getElementById('resumen-modal-title');
    const fechaEl = document.getElementById('resumen-modal-fecha');
    const cubeLabelEl = document.getElementById('resumen-cube-label');
    const escaneoEl = document.getElementById('resumen-t-escaneo');
    const ejecucionEl = document.getElementById('resumen-t-ejecucion');
    const totalEl = document.getElementById('resumen-t-total');
    const cantMovsEl = document.getElementById('resumen-cant-movs');
    if (!modal) return;

    // Última línea del CSV (el backend devuelve las filas más recientes primero)
    const ultima = filas[0];
    const esResolver = (modo === 'resolver');

    if (titleEl) {
        titleEl.innerText = esResolver ? 'RESUMEN - RESOLVER' : 'RESUMEN - MEZCLAR';
    }
    if (fechaEl) {
        fechaEl.innerText = ultima.fecha ? formatearFechaHora(ultima.fecha) : '';
    }

    if (esResolver) {
        const tEsc = parsearSegundos(ultima.tiempo_escaneo_s);
        const tEje = parsearSegundos(ultima.tiempo_resolucion_s);
        const tTot = calcularTiempoTotal(tEsc, tEje);

        if (cubeLabelEl) cubeLabelEl.innerText = 'ESTADO INICIAL ESCANEADO';
        if (escaneoEl) escaneoEl.innerText = formatearSegundos(tEsc);
        if (ejecucionEl) ejecucionEl.innerText = formatearSegundos(tEje);
        if (totalEl) totalEl.innerText = formatearSegundos(tTot);
        if (cantMovsEl) cantMovsEl.innerText = String(contarMovimientos(ultima.movimientos));

        renderizarCubo2DResumen(ultima.estado_inicial || estadoInicialResolver || ESTADO_RESUELTO);
    } else {
        const tEsc = parsearSegundos(ultima.tiempo_escaneo_s);
        const tEje = parsearSegundos(ultima.tiempo_mezcla_s);
        const tTot = calcularTiempoTotal(tEsc, tEje);

        if (cubeLabelEl) cubeLabelEl.innerText = 'ESTADO FINAL MEZCLADO';
        if (escaneoEl) escaneoEl.innerText = formatearSegundos(tEsc);
        if (ejecucionEl) ejecucionEl.innerText = formatearSegundos(tEje);
        if (totalEl) totalEl.innerText = formatearSegundos(tTot);
        if (cantMovsEl) cantMovsEl.innerText = String(contarMovimientos(ultima.movimientos));

        renderizarCubo2DResumen(ultima.estado_final || estadoFinalMezclar || ESTADO_RESUELTO);
    }

    modal.classList.remove('hidden');
    isResumenOpen = true;
}

function cerrarResumenModal() {
    const modal = document.getElementById('resumen-modal');
    if (modal) modal.classList.add('hidden');
    isResumenOpen = false;
}

function downloadWCA() {
    if (hayModalAbierto()) return;
    if (isConnected) ws.send(JSON.stringify({ comando: "abrir_explorador" }));
}

function generateWCA() {
    if (hayModalAbierto()) return;
    if (isConnected) ws.send(JSON.stringify({ comando: "generar_movimientos" }));
}

// ---------------- MODO RESOLVER ----------------
function handleResolverMainAction() {
    if (hayModalAbierto()) return;
    if (!isConnected) return logTerminal("Error: Sin conexión al servidor.");

    if (resolverStep === 'INICIAR') {
        resolverCompletado = false;
        resolverStep = 'ESCANEANDO';
        isMoving = true;
        updateResolverUI();
        ws.send(JSON.stringify({ comando: "iniciar_resolver" }));
        logTerminal("Iniciando escaneo de las 6 caras...");
    } else if (resolverStep === 'RESOLVER') {
        resolverStep = 'EJECUTANDO';
        isMoving = true;
        updateResolverUI();
        ws.send(JSON.stringify({ comando: "confirmar_resolver" }));
        logTerminal("Calculando solución y ejecutando movimientos...");
    }
}

function updateResolverUI() {
    const btnMain = document.getElementById('btn-main-resolver');
    if (btnMain) {
        if (resolverStep === 'INICIAR') {
            btnMain.innerText = '▶ INICIAR';
            btnMain.className = 'action-btn btn-green';
        } else if (resolverStep === 'ESCANEANDO') {
            btnMain.innerText = 'ESCANEANDO...';
            btnMain.className = 'action-btn btn-orange';
        } else if (resolverStep === 'RESOLVER') {
            btnMain.innerText = '▶ RESOLVER';
            btnMain.className = 'action-btn btn-green';
        } else if (resolverStep === 'EJECUTANDO') {
            btnMain.innerText = 'RESOLVIENDO...';
            btnMain.className = 'action-btn btn-orange';
        }
    }
    actualizarCandados();
}

function resetResolverState() {
    resolverStep = 'INICIAR';
    isMoving = false;
    renderizarEstadoCubo(ESTADO_RESUELTO);

    const movesList = document.getElementById('moves-list-resolver');
    if (movesList) movesList.innerText = '';

    const movesText = document.getElementById('moves-text-resolver');
    if (movesText) movesText.innerText = ' / 0';

    const progressText = document.getElementById('progress-text-resolver');
    if (progressText) progressText.innerText = '0';

    const progressFill = document.getElementById('progress-fill-resolver');
    if (progressFill) progressFill.style.width = '0%';

    updateResolverUI();
}

// ---------------- MODO MEZCLAR ----------------
function handleMezclarMainAction() {
    if (hayModalAbierto()) return;
    if (!isConnected) return logTerminal("Error: Sin conexión al servidor.");
    if (!currentMezcla) return logTerminal("Error: Genera o sube una secuencia primero.");

    if (mezclarStep === 'INICIAR') {
        mezclarCompletado = false;
        mezclarStep = 'EJECUTANDO';
        isMoving = true;
        updateMezclarUI();
        ws.send(JSON.stringify({ comando: "iniciar_mezclar", secuencia: currentMezcla }));
        logTerminal("Ejecutando secuencia de mezcla...");
    }
}

function updateMezclarUI() {
    const btnMain = document.getElementById('btn-main-mezclar');
    if (btnMain) {
        if (mezclarStep === 'INICIAR') {
            btnMain.innerText = '▶ INICIAR';
            btnMain.className = 'action-btn btn-green';
        } else if (mezclarStep === 'EJECUTANDO') {
            btnMain.innerText = 'EJECUTANDO...';
            btnMain.className = 'action-btn btn-orange';
        }
    }
    actualizarCandados();
}

function resetMezclarState() {
    mezclarStep = 'INICIAR';
    isMoving = false;
    updateMezclarUI();
}

// ---------------- MODO CÁMARA Y ESCANEO ----------------
function probarCamara() {
    if (hayModalAbierto()) return;
    if (!isConnected) return logTerminal("Error: Sin conexión al servidor.");
    if (estaEnProcesoActivo()) return;

    camaraStep = 'PROBANDO';
    isMoving = true;
    updateCamaraUI();
    actualizarEstadoCamara("Capturando foto de prueba...");
    ws.send(JSON.stringify({ comando: "probar_camara" }));
}

function capturarCubo() {
    if (hayModalAbierto()) return;
    if (!isConnected) return logTerminal("Error: Sin conexión al servidor.");
    if (estaEnProcesoActivo()) return;

    camaraStep = 'ESCANEANDO';
    isMoving = true;
    updateCamaraUI();
    actualizarEstadoCamara("Iniciando escaneo de las 6 caras...");
    logTerminal("Iniciando escaneo de las 6 caras...");
    ws.send(JSON.stringify({ comando: "capturar_cubo" }));
}

function updateCamaraUI() {
    const btnProbar = document.querySelector('#view-camara .camera-test-btn');
    if (btnProbar) {
        btnProbar.innerText = (camaraStep === 'PROBANDO') ? 'PROBANDO...' : 'PROBAR CÁMARA';
    }
    actualizarCandados();
}

function resetCamaraState() {
    camaraStep = 'INACTIVO';
    isMoving = false;
    updateCamaraUI();
}

function actualizarEstadoCamara(texto) {
    const statusEl = document.getElementById('camera-preview-status');
    if (statusEl) statusEl.innerText = texto;
}

function mostrarImagenCamara(url, infoTexto = '') {
    const img = document.getElementById('camera-preview-img');
    if (img && url) {
        img.src = withCacheBuster(url);
        img.classList.remove('hidden');
    }
    const placeholder = document.getElementById('camera-preview-placeholder');
    if (placeholder && url) {
        placeholder.classList.add('hidden');
    }
    if (infoTexto) {
        actualizarEstadoCamara(infoTexto);
    }
}

function formatearConfianza(valor) {
    if (valor === null || valor === undefined || Number.isNaN(Number(valor))) return '-';
    return `${(Number(valor) * 100).toFixed(1)}%`;
}

// ---------------- MODO AJUSTES (SERVOS Y MOVIMIENTOS) ----------------
function actualizarDOMServo(id, value) {
    const maxGrados = id.startsWith('inf-') ? 270 : 180;
    const cleanValue = Math.max(0, Math.min(maxGrados, Number(value)));

    const slider = document.getElementById(`slider-${id}`);
    const input = document.getElementById(`input-${id}`);
    if (slider) slider.value = cleanValue;
    if (input) input.value = cleanValue;
}

function syncAngle270(id, value) {
    if (hayModalAbierto()) return;
    const cleanValue = Math.max(0, Math.min(270, Number(value)));
    actualizarDOMServo(id, cleanValue);

    if (isConnected) {
        ws.send(JSON.stringify({
            comando: "guardar_servo",
            clave: id,
            angulo: cleanValue
        }));
    }
}

function syncAngle(id, value) {
    if (hayModalAbierto()) return;
    const cleanValue = Math.max(0, Math.min(180, Number(value)));
    actualizarDOMServo(id, cleanValue);

    if (isConnected) {
        ws.send(JSON.stringify({
            comando: "guardar_servo",
            clave: id,
            angulo: cleanValue
        }));
    }
}

function testServo(servoName, positionName) {
    if (hayModalAbierto()) return;
    if (!isConnected) return logTerminal("Error: Sin conexión al servidor.");
    if (estaEnProcesoActivo()) return;

    const idMap = {
        'Inferior-Derecha': 'inf-der',
        'Inferior-Centro': 'inf-cen',
        'Inferior-Izquierda': 'inf-izq',
        'Superior-Abajo': 'sup-aba',
        'Superior-Arriba': 'sup-arr',
        'Superior-Volteo': 'sup-vol'
    };
    const key = idMap[`${servoName}-${positionName}`];
    const inputEl = document.getElementById(`input-${key}`);
    if (!key || !inputEl) return;

    ws.send(JSON.stringify({
        comando: "mover_servo",
        clave: key,
        servo: servoName,
        angulo: parseInt(inputEl.value, 10)
    }));
}

function toggleDropdownAjustes(event) {
    if (hayModalAbierto()) return;
    event.stopPropagation();
    const menu = document.getElementById('dropdown-menu-ajustes');
    if (menu) menu.classList.toggle('hidden');
}

document.addEventListener('click', (e) => {
    const dropdown = document.getElementById('dropdown-ajustes');
    const menu = document.getElementById('dropdown-menu-ajustes');
    if (menu && !menu.classList.contains('hidden') && dropdown && !dropdown.contains(e.target)) {
        menu.classList.add('hidden');
    }
});

function selectMove(mov) {
    if (hayModalAbierto()) return;
    movimientoAjustesSeleccionado = mov;
    const label = document.getElementById('selected-move-text');
    if (label) label.innerText = `Movimiento: ${mov}`;
    const menu = document.getElementById('dropdown-menu-ajustes');
    if (menu) menu.classList.add('hidden');
}

function ejecutarMovimientoAjustes() {
    if (hayModalAbierto()) return;
    if (!isConnected) return logTerminal("Error: Sin conexión con el servidor.");
    if (estaEnProcesoActivo()) return;
    if (!movimientoAjustesSeleccionado) {
        return logTerminal("Error: Seleccione un movimiento primero.");
    }

    ws.send(JSON.stringify({
        comando: "ejecutar_movimiento_ajustes",
        movimiento: movimientoAjustesSeleccionado,
        scan: true
    }));
}

// ---------------- MODAL 2D ----------------
function toggleUnfold() {
    if (isHistorialOpen || isResumenOpen) return;
    const modal = document.getElementById('unfold-modal');
    if (!modal) return;
    modal.classList.toggle('hidden');
    isUnfolded = !isUnfolded;
}

// ---------------- CANDADOS (BLOQUEO DE UI) ----------------
function actualizarCandados() {
    const enProceso = estaEnProcesoActivo();

    // 1. Navegación lateral e historial
    document.querySelectorAll('.nav-btn').forEach(btn => {
        btn.classList.toggle('disabled-btn', enProceso);
    });
    const btnHistorial = document.getElementById('btn-historial');
    if (btnHistorial) btnHistorial.classList.toggle('disabled-btn', enProceso);

    // 2. Resolver
    const bloquearResolver = (resolverStep === 'ESCANEANDO' || resolverStep === 'EJECUTANDO');
    const btnMainResolver = document.getElementById('btn-main-resolver');
    const btnVerResolver = document.getElementById('btn-ver-resolver');
    if (btnMainResolver) btnMainResolver.classList.toggle('disabled-btn', bloquearResolver);
    if (btnVerResolver) {
        btnVerResolver.classList.toggle('disabled-btn', enProceso);
        btnVerResolver.classList.toggle('summary-pending', !enProceso && !resolverCompletado);
    }

    // 3. Mezclar
    const bloquearMezclar = (mezclarStep === 'EJECUTANDO');
    const btnMainMezclar = document.getElementById('btn-main-mezclar');
    const btnVerMezclar = document.getElementById('btn-ver-mezclar');
    if (btnMainMezclar) btnMainMezclar.classList.toggle('disabled-btn', bloquearMezclar);
    if (btnVerMezclar) {
        btnVerMezclar.classList.toggle('disabled-btn', enProceso);
        btnVerMezclar.classList.toggle('summary-pending', !enProceso && !mezclarCompletado);
    }

    // 4. Ajustes
    const btnScanAjustes = document.querySelector('#view-ajustes .start-circular-btn');
    const btnPlayMove = document.querySelector('#view-ajustes .btn-play-move');
    if (btnScanAjustes) btnScanAjustes.classList.toggle('disabled-btn', enProceso);
    if (btnPlayMove) btnPlayMove.classList.toggle('disabled-btn', enProceso);

    // 5. Cámara
    const btnProbarCamara = document.querySelector('#view-camara .camera-test-btn');
    if (btnProbarCamara) btnProbarCamara.classList.toggle('disabled-btn', enProceso);
}

setMode('resolver');