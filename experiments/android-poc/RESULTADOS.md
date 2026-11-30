# App de TV - resultados de la prueba de concepto

Probado en un televisor Google TV de gama baja (Android TV 11+, `low_ram`, UI a 720p).

App Java pura (sin dependencias), compilada con `build.sh` (aapt2 + javac + d8 + apksigner).
Ordenes de prueba solo por adb: `adb shell am broadcast -a com.couchcode.tv.CMD -n com.couchcode.tv/.CommandReceiver --es cmd <notice|prompt|hide|sessions|pause|resume|chime|hubstart|pair> [--ei sound 0-2] [--ei secs N]`.

Permisos concedidos por adb (se mantienen tras `install -r`):
`appops set com.couchcode.tv SYSTEM_ALERT_WINDOW allow`, `cmd notification allow_listener com.couchcode.tv/com.couchcode.tv.MediaListener`, `pm grant com.couchcode.tv android.permission.RECORD_AUDIO`.

| Prueba | Resultado |
|---|---|
| Overlay arriba a la derecha (inicio y sobre YouTube) | OK. Oculto en Ajustes (comportamiento normal de Android) |
| Notification listener en `low_ram` | OK, se conecta y `getActiveSessions` funciona |
| Servicio en primer plano `specialUse` | OK |
| Pausa de YouTube y posicion exacta | OK leyendo la posicion ya en `PAUSED` |
| Reanudar en el segundo exacto | OK (diferencias de menos de 1 s) |
| Sonido de aviso (2 niveles) | Se oye; se rehizo mas largo y distintivo |
| Overlay interactivo con foco D-pad | OK, toma el foco; "Muestrame" abre la pantalla de solicitud |
| Volver a la app anterior al salir | OK automatico |
| `RecognizerIntent` (voz de Google) | OK, texto en espanol |
| `AudioRecord` `VOICE_RECOGNITION` | Recibe audio via remote-submix; falta confirmar que es solo la voz |

## Leccion critica
YouTube para TV publica `lastPositionUpdateTime` con otra base de reloj: mientras reproduce, la posicion
extrapolada por el framework no es fiable (puede llegar a igualar la duracion). En `PAUSED` es exacta.
Regla: leer la posicion solo en `PAUSED`; no hacer seek si el contenido cambio o si la posicion supera la duracion.

## Apps con DRM y conexion con el hub
| Prueba | Resultado |
|---|---|
| Aviso encima de una app de streaming con DRM | OK (las capturas de pantalla salen en negro por el DRM, el aviso si se ve) |
| Pausa con posicion exacta en esa app | OK; esta app informa bien la posicion tambien reproduciendo |
| Emparejamiento TV - hub (codigo de 6 digitos por adb) | OK |
| Hook `PermissionRequest` -> hub -> TV: pausa, doble tono y aviso con botones | OK |
| "Muestrame" -> pantalla de solicitud -> Visto | OK; algunas apps ignoran `play()` antes de volver al frente, por eso se reintenta hasta confirmar |
| Respondido en el PC (`PostToolUse`) -> la TV cierra el aviso y reanuda | OK |

Leccion: tras volver de nuestra pantalla, reintentar `play()` hasta confirmar `STATE_PLAYING`.

## Pendiente
Anuncios de YouTube, otras apps con DRM, confirmar el audio del microfono.
