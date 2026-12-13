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
