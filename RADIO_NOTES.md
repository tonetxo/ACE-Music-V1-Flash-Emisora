# Notas de ACE Radio

Registro de decisiones, discrepancias con `ACE_RADIO_SPEC.md` y mediciones. Donde la especificación
contradice al código, manda el código.

## Discrepancias con la especificación

| La especificación dice | El código o la medición dicen | Qué se hace |
| --- | --- | --- |
| Las etiquetas de sección ordenan los instrumentales (§4.3c) | Con letra formada solo por etiquetas, el modelo de lenguaje recibe `[Instrumental]` (`acemusic/lm/contract.py`, `prepare_user_prompt`); las etiquetas solo llegan al DiT (`acemusic/lm/stages.py`) | La intro y el cierre se piden también en el caption |
| Varios segmentos en la cola del servicio (§4.4) | `stop` sobre una canción en espera no la saca de la cola (`daemon/mod.rs`, `cancel`) | Se envía un solo segmento a la vez; el resto sigue en `planned` y se puede editar |
| Corregir la deriva de bpm y tonalidad con `metadata` (§4.4) | Los valores dados se escriben en el plan tal cual | Solo se corrige la duración; si el usuario no da bpm o tonalidad, se adoptan los del plan del primer segmento |
| `fake_engine.py` para probar el scheduler (§6) | Ese motor no emite audio ni atiende `pcm` | Se usa `src/tests/cli/model_fixture.py`, con el servicio Rust y el ejecutor reales |
| Pruebas en `radio/tests` (§4.1) | El comando de `AGENTS.md` solo descubre `src/tests` | Las pruebas están en `src/tests/test_radio_*.py` |
| `abc` no se menciona | Si se omite vale `true` (`acemusic/options.py`) y retrasa el primer audio | Se envía siempre `abc: false` |

## Decisiones

- **Servidor propio en Python** (`python -m radio`, puerto 23790), solo con la biblioteca estándar.
  El núcleo no se toca en la fase 1. Aplica las mismas reglas de `Host` y `Origin` que el servicio.
- **PCM siempre con `mix=preview`** y ganancia propia, para que el volumen no salte cuando la canción
  pasa a `complete`.
- **Ningún segmento se borra** de la biblioteca. Cada hora ocupa unos 1,4 GB en `audio.f32`.
- **Modo instrumental**: quita la voz del caption aunque las descripciones la mencionen y rechaza los
  textos del modelo de lenguaje que hablen de una voz.
- **`loop: restart` vuelve a la salida viajando**, no de golpe: es un tramo más, en sentido contrario.
- **El fundido se alinea al compás** (§4.5, `radio/beats.py`). Al terminar cada canción se buscan su tempo
  exacto y su primer tiempo, partiendo del bpm del plan. Dos primeros tiempos coinciden en el centro del
  fundido, que dura compases enteros. La página y la exportación usan el mismo cálculo.
- **Cuanto más distintos los tempos, más corto el fundido**, hasta un compás: la velocidad de las canciones
  no se cambia, así que sus golpes solo coinciden cerca del centro. Un viaje más largo, con saltos de
  tempo menores, conserva los fundidos largos.
- **Sin un golpe claro no se alinea nada** y el fundido es el de siempre. Tampoco si la siguiente canción
  aún se está escribiendo cuando llega el momento.
- **La radio tiene su propio worklet** (`src/web/radio/worklet.js`): el del servicio no permite empezar en un
  instante dado, y cambiarlo tocaría el programa Rust.
- **El modelo de lenguaje escribe caption y letra, nada más.** Ollama se usa por su API propia con
  `num_gpu: 0`, para no quitarle memoria a ACE; llama.cpp, por la compatible con OpenAI. Si tarda
  demasiado o responde algo inservible dos veces, se usa el texto del director.
- **Solo se edita la letra de una canción que no se ha enviado**: el servicio no permite cambiarla después.
  Mientras se edita, la canción se retiene hasta que queda un minuto de música o pasan diez minutos.
  El texto del oyente no lo pisan ni el modelo de lenguaje ni un reintento; cambiar el destino o congelar sí lo
  descarta, porque rehace el plan.
- **El tema de la letra** solo lo usa el modelo de lenguaje; sin él, la página no muestra el campo.
- **El idioma de la letra se pide por su nombre** («Galician»): con el código `gl`, un modelo pequeño
  escribió en español.
- **Exportación**: el FLAC lleva en la etiqueta `WORKFLOW` la emisora y todos los prompts y semillas, y en
  `CUESHEET` los cortes. Usa el mismo limitador que el servicio (`acemusic/audio_output.py`).
- **Tipografías** incluidas en la página: Michroma y Archivo Narrow, ambas con SIL Open Font License.

## Mediciones

Máquina: RTX 5070 Ti (16 GB), Linux, acemusic 0.1.0, vLLM int8 y PyTorch, 2026-12-14.

Tres instrumentales de 90 s por HTTP, con la misma semilla, 80 BPM y D minor, `abc: false`, leyendo
`/pcm` mientras se escribían:

| Petición | Primer audio | Total | RTF | Nivel en el último bloque de 3 s |
| --- | --- | --- | --- | --- |
| Caption, sin letra | 12,4 s | 30,6 s | 2,92 | −17 dB |
| Caption y etiquetas de sección | 12,4 s | 30,2 s | 2,97 | −17 dB |
| Caption que pide intro y cierre, y etiquetas | 12,4 s | 30,2 s | 2,98 | −38 dB |

Las dos primeras tienen el mismo perfil de nivel: las etiquetas no cambiaron la estructura. Pedir el
cierre en el caption sí produjo un fundido final. La intro pedida no bajó el nivel inicial.

En 29 canciones ya existentes en esta máquina, 16 terminan con 1 s o más de silencio (hasta 7 s).
Por eso el fundido parte del final audible y no del final de la canción.

Modelos de lenguaje, una petición de caption y letra con ACE Music cargado:

| Modelo | Tiempo | Resultado |
| --- | --- | --- |
| llama.cpp, Qwen4-35B-A3B Q4 | 50,3 s | Letra válida en gallego; la GPU llegó a 15,1 GB |
| Ollama, Qwen3.5-9B en CPU | 65,6 s | Respuesta válida, pero en español; es anterior a pedir el idioma por su nombre y no se ha repetido |

Los modelos de Ollama en la nube no se han probado.

Emisión de 31 minutos en la página (Chrome sin ventana, 2026-12-14): 11 instrumentales de 72 a 122 BPM,
fundidos de 6 s, sin modelo de lenguaje.

- Primer sonido antes de 25 s. RTF de 2,92 al principio y 2,81 al final.
- Ningún silencio de más de 0,5 s entre canciones ni dentro de ellas. El tramo más largo por debajo de
  −54 dB duró 0,36 s y cae en un pasaje muy suave de la segunda canción, no en un fundido.
- Exportar esa sesión a FLAC tardó 51 s: 1859 s de audio, 346 MB, pico de 0,93. La etiqueta `WORKFLOW`,
  leída con ffprobe, es idéntica al `.json`.

El servidor de esa emisión era anterior a dos cambios menores: el vocabulario de géneros y recordar el RTF
de la emisora anterior.

Alineación, con las 11 canciones de esa emisión (72 a 122 BPM):

- Analizadas por mitades, las dos mitades dan el mismo compás que la canción entera en todas, salvo el
  final de una ambiental. El bpm real se aparta hasta un 2 % del pedido. El análisis tarda unos 0,3 s.
- Los ataques caen a entre 0 y 9 ms de la cuadrícula en los 20 s del principio y del final; 25 ms en la
  peor de las que tienen un golpe claro. La ambiental se desvía más (33 y 70 ms), con pocos ataques.
- Que el tiempo elegido sea el primero del compás se apoya en los graves y en los cambios de armonía; no
  hay una referencia externa con la que compararlo.
- En Chrome, grabando la mezcla, cuatro fundidos empezaron a menos de una muestra de lo calculado, y un salto
  cayó en el compás con 0,01 ms de error. Esta prueba sirvió las canciones ya hechas, sin generar.
- Con fundidos de 6 s, los diez de esa emisión quedan entre 2,2 y 6,7 s.

Emisión cantada de 6 minutos (mismo equipo, Chrome sin ventana, 2026-12-14): 4 canciones de 104 a 122 BPM,
letra propia en gallego, textos de la radio.

- Primer sonido a los 22 s, RTF de 2,9 y ningún tramo de 0,1 s por debajo de −54 dB de principio a fin.
- Los tres fundidos, alineados, duraron 4,6, 2,2 y 2,1 s y empezaron a 0,01 ms o menos de lo calculado.
- La letra de la tercera canción se cambió desde la página mientras sonaba la primera, y es la que recibió el
  modelo. No se ha comprobado de oído que la cante entera.
- El FLAC de la sesión dura 365 s y su `WORKFLOW` es idéntico al `.json`.

Tema de la letra con Ollama, Qwen3.5-9B en CPU: 89 s. Escribió en gallego sobre el tema de la salida, pero lo
citó casi literalmente y repitió el estribillo cuatro veces.

`acemusic service start` ejecutado dentro del repositorio usa su `.venv`, que no trae vLLM, y falla al cargar
los modelos. `radio/start.sh` lo arranca desde la carpeta personal.

Secuencia de tonos (2026-12-14): `keys` en la estación y en `destination`, `--keys` en la línea de órdenes. Sustituye
al camino por el círculo de quintas y se reparte a partes iguales por canciones, sin seguir la curva. Comprobada
con las pruebas y en el navegador con canciones ya hechas; falta una emisión real con ella.
