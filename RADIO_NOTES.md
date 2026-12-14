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
- **El fundido no se alinea al compás** (§4.5). Se conoce el bpm, pero no dónde cae el primer tiempo.
- **El modelo de lenguaje escribe caption y letra, nada más.** Ollama se usa por su API propia con
  `num_gpu: 0`, para no quitarle memoria a ACE; llama.cpp, por la compatible con OpenAI. Si tarda
  demasiado o responde algo inservible dos veces, se usa el texto del director.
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
