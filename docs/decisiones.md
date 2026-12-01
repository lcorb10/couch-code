# Decisiones tecnicas del hub (v0.4)

Registro de decisiones del primer modulo del PC. Cada una indica el motivo y que la reemplazaria.

## D1. La TV y el telefono solo muestran (reemplazada en parte por D14)

> Revisado por D14: se permite aprobar **una sola vez** desde el celular y desde la TV con PIN; ver D14. Lo demas de esta decision sigue vigente: nada de `--dangerously-skip-permissions`, ni permisos permanentes, ni envio de texto a Claude Code.

Decision original. El hub no devuelve nunca una decision de `PermissionRequest`, no existe ningun endpoint para aprobar, denegar o enviar texto a Claude Code, y no se usa ni se sugiere `--dangerously-skip-permissions`. Los dispositivos solo pueden cambiar el estado de visualizacion (`seen`, `postponed`). Channels queda fuera por ahora.

Consecuencia: el endpoint de hooks responde `204` sin cuerpo. Aunque algun dia se registre como hook `http`, Claude Code no recibe JSON que interpretar.

## D2. Python 3.13 + FastAPI/uvicorn

Motivos de la investigacion previa: las dependencias futuras (androidtvremote2, faster-whisper) son Python, y la pila FastAPI/Starlette/uvicorn/websockets quedo "aprobada con restricciones". Versiones fijadas con hashes (`hub/requirements*.txt`) y lockfile (`hub/requirements.lock.txt`). Starlette 1.10.0 por GHSA-wqp7-x3pw-xc5r (rutas UNC en Windows). `opentelemetry-api` entra porque fastapi 0.165.0 lo declara como dependencia obligatoria (no es un extra); no se configura ningun exportador, asi que no envia telemetria.

## D3. SQLite de la biblioteca estandar

Sin ORM ni dependencias extra. Permite que la CLI (otro proceso) revoque dispositivos o registre medios con el hub en marcha. El hub consulta la tabla de dispositivos en cada peticion, asi que la revocacion es inmediata para REST y llega en menos de 10 s a los WebSocket abiertos.

## D4. Dos sockets: IP LAN y 127.0.0.1

El hub escucha en `<IP-del-PC>:8765` para TV y telefono y, ademas, en `127.0.0.1:8765` para hooks y administracion. Los endpoints locales exigen IP de origen loopback **y** el secreto: un equipo de la LAN no puede enviar hooks falsos aunque robe el secreto. `proxy_headers` esta desactivado para que `X-Forwarded-For` no pueda falsear la IP. En Windows los sockets usan `SO_EXCLUSIVEADDRUSE` para que otro proceso no pueda secuestrar el puerto. `0.0.0.0` se rechaza salvo `--allow-all-interfaces`, y una IP publica se rechaza siempre.

## D5. Hook de tipo `command` con script fail-open

Se eligio un script Python de biblioteca estandar en lugar de un hook `http` porque:

- lee el secreto de `%APPDATA%\CouchCode\hook_secret` sin ponerlo en `settings.json` ni en variables de entorno;
- garantiza `exit 0` pase lo que pase y stdout vacio salvo una decision remota valida en `PermissionRequest` (D14); si el hub esta apagado, Claude Code no se entera;
- solo envia el secreto a `127.0.0.1`, `::1` o `localhost`, y sin proxies.

Los hooks se registran con `async: true` (excepto `SessionEnd`, que es corto y sincrono, y `PermissionRequest`, que desde D14 espera una decision remota) para no anadir latencia a Claude. Como los asincronos pueden llegar desordenados, el script anade `_claudetv_ts` con el momento del evento y la auto-resolucion solo cierra registros con marca anterior.

## D6. Que eventos crean registros

Solo los que piden atencion o informan del fin de un turno: `Notification`, `PermissionRequest`, `Stop` y los medios registrados. `SessionStart`/`SessionEnd` mantienen la tabla de sesiones; `UserPromptSubmit` y `PostToolUse` son senales de actividad en el PC que resuelven lo pendiente ("atendida en el PC"), para que la TV pueda volver al entretenimiento. Crear un registro por cada `PostToolUse` inundaria la TV.

`PermissionRequest` y `Notification(permission_prompt)` suelen llegar juntos para el mismo dialogo; se fusionan si llegan con menos de 15 s de diferencia en la misma sesion.

## D7. Prioridades

Configurables en `config.json > priority_policy`. Por defecto: `permission_prompt`, `elicitation_dialog`, `elicitation_url_dialog` y `PermissionRequest` son `bloqueante`; `idle_prompt` y `agent_needs_input` son `requiere_atencion`; `Stop`, `agent_completed` y el resto son `informativa`; un medio para revisar es `requiere_atencion`. La TV decidira con esto si pausa (bloqueante) o solo avisa.

## D8. Texto como dato no confiable

Todo texto que llega de Claude Code se limpia de caracteres de control, bidi e invisibles, se enmascaran patrones de credenciales (`sk-ant-…`, `ghp_…`, `AKIA…`, `password=…`, claves privadas) y se trunca. La pagina movil solo usa `textContent` y tiene una CSP estricta sin scripts en linea ni CDNs. `project` es solo el nombre de la carpeta, nunca la ruta (contiene el nombre de usuario). Los logs registran ids, tipos y prioridades, nunca el contenido de los mensajes ni el codigo de emparejamiento.

## D9. Emparejamiento por codigo y tokens con hash

Codigo de 6 digitos de un solo uso, 5 minutos, 5 intentos y luego invalidado; ademas limite de 10 intentos por minuto por IP. Token de 256 bits devuelto una sola vez; en la base solo su SHA-256. Los tokens caducan tras 30 dias sin uso (D16). Proximo paso: QR en la TV con el codigo y la huella de la CA.

## D10. WebSocket pequeno y con replay

Autenticacion por cabecera o primer mensaje (los tokens nunca van en la URL, donde acabarian en logs). Eventos compactos de unos 300-400 bytes con mensaje truncado a 280 caracteres; el detalle completo se pide por REST solo si el usuario pulsa "Muestrame". Cada evento tiene id incremental persistido; el cliente reconecta con el ultimo id y recibe lo que se perdio, o `resync` si ya se podo. Limites: 4 KB por mensaje del cliente, ~5 mensajes por segundo, 16 KB de tamano maximo en uvicorn, compresion desactivada (menos memoria en la TV).

## D11. Medios en solo lectura

Lista blanca de carpetas (`media_roots`, por defecto `%USERPROFILE%\Videos`). La ruta se resuelve a la real (sigue symlinks/junctions) y debe quedar dentro de una carpeta permitida; se rechazan rutas UNC (fuga de NTLM), extensiones fuera de lista y se revalida en cada acceso. ffprobe/ffmpeg se ejecutan sin shell, con `-protocol_whitelist file`, sin ventana de consola, con timeout y maximo dos a la vez. ffmpeg solo escribe en `%APPDATA%\CouchCode\cache`. El archivo se sirve con `FileResponse` de Starlette, que atiende `Range` (206/416), para que Media3 en la TV pueda buscar sin descargar todo. La TV decodifica H.264, HEVC, VP9 y AV1 por hardware (ver `tv-info/RESUMEN.md`), asi que `media add` no transcodifica nada. La revision con `show` (D20) si genera proxies ligeros en el PC.

## D12. TLS en el socket LAN con CA propia

Antes los tokens y el PIN viajaban en claro por la Wi-Fi. Ahora el socket LAN (`<IP-del-PC>:8765`) usa HTTPS/WSS con una CA privada del PC; el socket `127.0.0.1:8765` de hooks y CLI sigue en HTTP (no es alcanzable desde la LAN y asi el script de hooks no cambia).

- `py -m couchcode_hub gen-certs [--ip <IP-del-PC>]` crea en `%APPDATA%\CouchCode\tls\` (nunca en git) con la CLI de OpenSSL de Git para Windows, sin dependencias de Python nuevas:
  - `ca.crt` / `ca.key`: CA ECDSA P-256, CN "Couch Code Local CA", 10 anos, `basicConstraints=critical,CA:TRUE,pathlen:0`, `keyUsage=critical,keyCertSign,cRLSign` y `nameConstraints=critical, permitted IP:192.168.1.0/255.255.255.0, permitted DNS:localhost`. Aunque alguien robara `ca.key`, no podria emitir certificados validos para otros sitios (hay pruebas con `example.com`, `10.0.0.5` y `192.168.2.12`).
  - `server.crt` / `server.key`: ECDSA P-256, 825 dias, SAN `IP:<IP-del-PC>`, `extendedKeyUsage=serverAuth`, `CA:FALSE`. El CN es `localhost` porque Windows (Schannel) compara el CN con las restricciones DNS de la CA y rechaza cualquier otro; los clientes validan contra el SAN.
  - Nunca sobrescribe una CA existente sin `--force`: regenerarla rompe la app de TV que la fija y el telefono que la instalo. `--server-only` re-emite solo el certificado del servidor con la misma CA (por ejemplo, si cambia la IP o caduca a los 825 dias).
- `tls_enabled` en `config.json`: `null`/ausente = automatico (activo si existen `server.crt` y `server.key`), `true` = obligatorio (si faltan, el hub se niega a arrancar y dice que se ejecute `gen-certs`), `false` = HTTP. `tls_certfile`/`tls_keyfile` permiten otras rutas. `serve --no-tls` lo desactiva para una prueba puntual.
- Contexto `ssl` de la biblioteca estandar: TLS 1.2 como minimo (1.3 se negocia siempre que el cliente pueda), solo ECDHE con AES-GCM o ChaCha20, sin compresion, ALPN `http/1.1`.
- Uvicorn aplica un solo contexto TLS a todos sus sockets, asi que `serve` arranca dos servidores uvicorn en el mismo bucle con la misma app: el LAN con TLS (y el lifespan con las tareas periodicas) y el loopback sin TLS ni lifespan. Ctrl+C lo captura el primero y para los dos.
- Las respuestas TLS llevan `Strict-Transport-Security: max-age=31536000`; la CSP usa `wss://` en TLS y `ws://` en el loopback.
- La app de TV fija `ca.crt` (`res/raw` + `network_security_config`, que ademas bloquea HTTP en claro desde API 28). El telefono instala la CA desde `https://<IP-del-PC>:8765/ca` (pagina en espanol con la huella SHA-256 y los pasos de Android e iPhone) o `/ca.crt`. La primera descarga muestra un aviso de certificado no confiable: por eso la huella se imprime al arrancar el hub y en `info`, para compararla antes de instalar.
- Schannel (curl de Windows) exige `--ssl-no-revoke` porque la CA no publica CRL ni OCSP; OpenSSL, Android e iOS no lo necesitan para una CA de usuario.

## D14. Aprobacion remota de una sola vez (reemplaza la regla de D1)

Decision de diseno: se quiere aprobar permisos de Claude Code sin ir al PC, como Claude Remote Control. Condiciones:

- **Solo una vez.** El hook solo puede emitir `{"behavior": "allow"}` o `{"behavior": "deny", "message": ...}`. Nunca `updatedPermissions`, `updatedInput`, "permitir siempre" ni cambios de modo. Aunque Claude Code ofrezca `permission_suggestions`, se ignoran. (Excepcion acotada en D18: `updatedInput` con el `tool_input` original para `AskUserQuestion` y `ExitPlanMode`.)
- **Celular sin PIN** (solo con `phone_devices_enabled: true`; por defecto los celulares estan desactivados, ver D17). Basta el token del dispositivo emparejado (decision de diseno). La pagina pide un segundo toque en 5 s para aprobar.
- **TV con PIN.** El mando de la TV lo puede usar cualquiera en el salon, asi que aprobar desde la TV exige un PIN de 4-8 digitos. El hub lo verifica: en disco solo hay un hash PBKDF2-SHA256 con sal aleatoria de 16 bytes y 310 000 iteraciones (`%APPDATA%\CouchCode\approval_pin.json`, se crea con `py -m couchcode_hub set-pin`); comparacion con `hmac.compare_digest`; el PIN no se registra en logs ni lo guarda la TV. Tras 3 fallos seguidos las aprobaciones desde la TV se bloquean 10 minutos (en memoria, se registra en el log).
- **Denegar nunca pide PIN**, tampoco durante el bloqueo: denegar es siempre seguro.
- **Fail-open hacia el humano del PC.** Si nadie responde en `remote_approval_wait_s` (110 s), el hook avisa al hub para que rechace decisiones tardias (`expire`) y sale sin imprimir nada: Claude Code muestra el dialogo normal. Cualquier error (hub apagado, secreto ausente, respuesta rara) tambien termina en silencio con codigo 0. Nunca se aprueba por defecto.
- **Gana la primera decision.** Se marca con un `UPDATE ... WHERE awaiting_decision=1` atomico en SQLite; los demas reciben 409.
- **Auditoria.** Cada intento (exitoso o no) se registra con dispositivo, solicitud, herramienta, accion y resultado, sin el comando ni el PIN.

Alternativas descartadas: hook `http` (el hub tendria que mantener la peticion de Claude Code abierta y el secreto iria en `settings.json`); Channels/Remote Control (sale a Internet); PIN tambien en el celular (se descarto por comodidad; no lo quiere; el token del telefono ya prueba posesion del dispositivo emparejado).

Riesgos conocidos: en las primeras versiones el canal iba en HTTP en claro, asi que alguien en la Wi-Fi podia robar el token del celular o ver el PIN de la TV. Desde D12 el socket LAN va cifrado con TLS y, desde D17, los celulares estan desactivados por defecto. Mitigaciones que siguen: solo LAN, revocacion inmediata, caducidad por inactividad (D16), solo una vez, auditoria y la espera corta.

Detalles de implementacion: el hook `PermissionRequest` pasa a ser sincrono (`"timeout": 130` en `settings.json`, sin `async`); los demas siguen asincronos. El hub guarda `corr`, `decision` y `decided_by` en la base pero no los envia a los dispositivos. Al arrancar, el hub pone `awaiting_decision` a falso en todo (ningun hook puede estar esperando a una instancia nueva). Un `PostToolUse` de otra herramienta en paralelo no cierra un permiso en espera.

## D13. Sin reglas de firewall automaticas

Crear reglas necesita administrador. El README documenta el comando exacto limitado a la subred local para que lo ejecute el usuario.

## D15. ACL de `%APPDATA%\CouchCode` solo para el usuario y SYSTEM

La carpeta guarda el secreto de hooks, el hash del PIN, la base con hashes de tokens y, desde D12, las claves privadas de la CA y del servidor. Por defecto heredaba de `%APPDATA%` tambien a `BUILTIN\Administradores`. Al arrancar (`serve`), en `gen-certs` y en `set-pin` el hub ejecuta, sin shell y sin ventana:

```
icacls %APPDATA%\CouchCode /inheritance:r /grant:r "<DOMINIO>\<usuario>:(OI)(CI)F" "*S-1-5-18:(OI)(CI)F"
```

`/inheritance:r` quita lo heredado, `/grant:r` reemplaza los permisos y `(OI)(CI)` hace que todo lo de dentro lo herede. SYSTEM va por SID (`*S-1-5-18`) para no depender del idioma de Windows. Es idempotente. OpenSSL crea las claves con una ACL propia (que incluye Administradores), asi que `gen-certs` ademas ejecuta `icacls <datos>\tls /reset /T /C /Q` para que vuelvan a heredar. Si `icacls` falla se registra un aviso (logger `claudetv.acl`) y el hub sigue: nunca se cae por esto. Un administrador puede tomar posesion de la carpeta igualmente; esto protege frente a otros usuarios y procesos sin privilegios, no frente a un administrador.

Comprobacion: `icacls %APPDATA%\CouchCode` debe mostrar solo `NT AUTHORITY\SYSTEM:(OI)(CI)(F)` y `<DOMINIO>\<usuario>:(OI)(CI)(F)`, y los archivos de dentro las mismas entradas con `(I)`.

## D16. Caducidad de tokens por inactividad

Un token que no se usa en `device_idle_expiry_days` dias (30 por defecto, 1-3650) deja de valer: la peticion recibe 401 `no_autorizado` y el dispositivo queda marcado `expired_at` en la base (`devices list` lo muestra como `CADUCADO`). Una vez caducado no revive aunque cambie el reloj: hay que volver a emparejar. Cada peticion autenticada actualiza `last_seen`, como mucho una vez por minuto por dispositivo para no escribir en SQLite en cada peticion. Un WebSocket abierto cuenta como uso (las tareas periodicas tocan `last_seen` cada minuto), asi que una TV encendida no caduca; al caducar o revocar se cierra su WebSocket con 4401. Motivo: un token olvidado en un telefono viejo o una TV vendida deja de ser una puerta abierta sin que el usuario tenga que acordarse de revocarlo.

## D17. Celulares desactivados por defecto

Decision de diseno: para el movil se recomienda Remote Control, la funcion oficial de Claude, y no la pagina del hub. Para reducir superficie de ataque, `phone_devices_enabled` es `false` por defecto:

- `POST /v1/pair` con `kind: "phone"` responde 403 `celulares_desactivados` (sin gastar el codigo, que sigue sirviendo para la TV).
- Los tokens de celulares ya emparejados reciben 401 en REST y 4401 en el WebSocket; por tanto `POST /v1/requests/{id}/decision` solo lo pueden usar TVs (aprobar exige PIN, D14).
- `/` muestra un aviso breve en espanol (usar Remote Control) en lugar de la aplicacion; no se sirve `app.js` desde esa pagina.
- `devices list` muestra los celulares como `DESACT.`.

Todo el codigo del celular se mantiene y sus pruebas siguen pasando con `phone_devices_enabled: true` en `config.json`.

## D18. Responder preguntas y aprobar planes desde la TV

Decision de diseno: cuando Claude Code hace una pregunta de opciones (`AskUserQuestion`) o pide aprobar un plan (`ExitPlanMode`), la TV debe poder contestar.

Mecanismo oficial (documentacion de hooks de Claude Code): ambas herramientas pasan por `PermissionRequest`, y para contestarlas no basta `{"behavior": "allow"}`: hay que devolver `updatedInput`. En `AskUserQuestion`, el `tool_input` original (el arreglo `questions` tal cual) mas `answers`, que asocia el texto de cada pregunta con la etiqueta elegida (varias unidas por `", "`, o texto libre como "Otro"). En `ExitPlanMode`, el `tool_input` original sin cambios: `allow` es aprobar el plan.

Como se hace:

- **El hook es la unica fuente del `tool_input`.** Guarda el original que leyo de su propio stdin y lo devuelve campo a campo. Del hub solo toma la decision y, en preguntas, `answers`; vuelve a comprobar que haya exactamente una respuesta de texto por cada pregunta original y, si no, no imprime nada (fail-open a la terminal). La TV nunca puede cambiar las preguntas ni el plan, ni inyectar otros campos en `updatedInput`.
- **Para las demas herramientas no cambia nada:** `allow` sin `updatedInput` ni `updatedPermissions` (D14).
- **Registros propios.** `question` ("Claude te pregunta") y `plan` ("Claude quiere ejecutar un plan"), ambos `bloqueante`. Las preguntas se guardan saneadas y limitadas (4 preguntas, 8 opciones, 300/80/80/200 caracteres) y viajan completas tambien en los mensajes compactos porque son pequenas. El plan se guarda saneado hasta 8000 caracteres y solo `GET /v1/requests/{id}` lo devuelve entero; lista y WebSocket llevan `plan_preview` de 300 caracteres para no cargar la memoria de la TV (D10). `planFilePath` y cualquier ruta del PC nunca salen del PC (D8).
- **Pregunta sin PIN.** Responder no ejecuta nada: solo le da a Claude la informacion que pidio. Por eso no pide PIN y funciona aunque el PIN este bloqueado. El hub valida cada respuesta (todas las preguntas, claves exactas, etiquetas validas o texto libre de 1 a 500 caracteres sin caracteres de control) y responde 422 `respuesta_invalida` con el motivo. El texto libre pasa por la limpieza de siempre (enmascara secretos).
- **Plan con PIN.** Aprobar un plan es dar via libre a que Claude empiece a trabajar, asi que pide el PIN en la TV exactamente como un permiso, con el mismo contador y el mismo bloqueo de 10 minutos. Rechazar no pide PIN.
- **Solo si se puede identificar la pregunta.** Las respuestas usan el texto de la pregunta como clave. Si la limpieza cambia ese texto (invisibles, secretos, mas de 300 caracteres), hay textos repetidos, ninguna pregunta o mas de 4, el registro se muestra con `awaiting_decision: false` y se responde en la terminal.
- **Privacidad.** Las respuestas se guardan en una columna interna (`answers`) que nunca se envia a los dispositivos; solo las lee el hook. La auditoria registra si cada respuesta fue `opcion` o `libre:<longitud>`, nunca el texto libre.
- Resoluciones nuevas: `respondida_en_tv`, `plan_aprobado_en_tv`, `plan_rechazado_en_tv` (y `_en_celular`); una pregunta rechazada queda `denegada_en_tv`. Un `PostToolUse` de la misma herramienta cierra la espera aunque no traiga `tool_use_id`.
- El celular sigue desactivado por defecto (D17); con `phone_devices_enabled: true` responde y aprueba planes sin PIN, como con los permisos.

Riesgo aceptado: alguien con el mando de la TV puede contestar una pregunta sin PIN. Lo peor que consigue es una respuesta equivocada a Claude, que no ejecuta nada por si sola: cualquier accion posterior vuelve a pasar por los permisos normales (con PIN en la TV) y el plan exige PIN.

## D19. Nombre publico Couch Code, configuracion local y migracion de datos

El proyecto empezo con el nombre provisional "Claude TV" y se publica como **Couch Code** (no afiliado a Anthropic). Cambios:

- Paquete Python `couchcode_hub`, script `hooks/couchcode_notify.py`, cabecera `X-CouchCode-Secret`, variables `COUCHCODE_HOME`, `COUCHCODE_HUB_URL` y `COUCHCODE_OPENSSL`, loggers `couchcode.*`, base `couchcode.db` y app de TV `com.couchcode.tv`.
- El contrato JSON interno entre el script de hooks y el hub no cambia: los campos `_claudetv_ts`, `_claudetv_corr` y `_claudetv_wait` conservan su nombre historico.
- **Sin IPs fijas en el codigo.** El hub detecta en el primer arranque la IPv4 privada de la interfaz con ruta por defecto (socket UDP sin enviar paquetes) y la guarda en `config.json` (`host`); si no hay, usa `127.0.0.1`. Se cambia editando `config.json` o con `serve --host`. La app de TV recibe la IP del hub y la CA en la compilacion (`hub.env` o variables de entorno, ver `experiments/android-poc/hub.env.example`); los archivos generados no van a git.
- **Migracion unica.** Si existe `%APPDATA%\ClaudeTV` y no `%APPDATA%\CouchCode`, la primera ejecucion copia la carpeta entera a una temporal (config, secreto de hooks, hash del PIN, `tls\` con la CA, dispositivos), copia la base con la API de backup de SQLite (coherente aunque haya WAL) como `couchcode.db`, renombra la temporal a la definitiva y vuelve a aplicar la ACL de D15. La carpeta antigua no se borra. Asi el emparejamiento, el PIN, la CA fijada y los tokens siguen valiendo. El script de hooks lee el secreto de la carpeta antigua solo si la nueva aun no existe.

## D20. Revision de medios en la TV con `show` y opinion de vuelta a Claude

Problema: Claude genera renders, capturas y videos de los proyectos y necesita que el usuario los mire. Si el usuario esta en el sofa, lo natural es verlos en la TV y contestar con el mando o la voz. No se usa Claude Code Channels: cualquier sesion de Claude Code ejecuta un comando y lee el resultado.

Como se hace:

- **Un comando que espera.** `py -m couchcode_hub show <rutas> [--start] [--end] [--note] [--ask] [--priority] [--wait] [--json]` (o `hub\couchcode_cli.py`, que funciona desde cualquier carpeta). Prepara los proxies, crea UNA solicitud `media_review` y hace long poll a `GET /v1/admin/feedback/{id}` (25 s por vuelta) hasta `--wait` (600 s por defecto). Imprime un bloque delimitado en espanol para que Claude lo lea. La skill `skills/couch-code-show/SKILL.md` le dice a Claude cuando y como usarlo.
- **El PC hace el trabajo pesado (la TV tiene ~930 MB de RAM y UI de 1280x720).** Proxies MP4 H.264 de como mucho 1280x720, 30 fps y 3 Mbps con `faststart` (se puede empezar a reproducir sin bajarlo entero), AAC estereo, o JPEG de 1280x720. H.264 porque lo decodifica por hardware cualquier TV; 3 Mbps porque sobra para revisar en 720p y cabe en cualquier Wi-Fi. NVENC (`h264_nvenc -preset p4`) si esta, con caida automatica a `libx264 -preset veryfast`. Los proxies se generan en el proceso de la CLI (asi el progreso sale por stderr y el hub no se bloquea) y se guardan en la cache con nombre `<media_id>.ext`; la base guarda la ruta original, pero el hub solo sirve el proxy.
- **Tramos con contexto.** Con `--start` el proxy empieza 3 s antes (pre-roll) y acaba en `--end` + 1 s o 60 s despues de `--start`; `clip_offset_s` y `marker_s` permiten a la TV marcar el punto exacto y mostrar el tiempo del original. Sin `--start`, maximo 10 minutos: mas no se revisa en la TV y la cache se llenaria.
- **Rutas de la CLI local.** A diferencia de `media add` (lista blanca `media_roots`, D11), aqui las rutas las escribe el usuario o Claude en el propio PC, con los permisos de Claude Code de por medio: se acepta cualquier ruta local. Se siguen rechazando rutas de red (UNC y unidades mapeadas: fuga de credenciales NTLM y lentitud), rutas de dispositivo, carpetas y archivos de mas de 20 GB. Ningun dispositivo puede pedir rutas: solo ids de medios ya registrados.
- **Nada del PC sale a la TV.** `detail.items` lleva solo el nombre del archivo, duracion, tamano del proxy y las marcas; el original de `show` no se sirve (`GET /v1/media/{id}` da 410). La opinion se guarda en columnas internas (`decision`, `answers`) que nunca van a los dispositivos; solo la lee la CLI por localhost con el secreto.
- **Opinion de la TV.** `POST /v1/requests/{id}/feedback` con `ok`, `problema` o `comentario` y texto opcional (obligatorio en `comentario`), de 0 a 1000 caracteres sin caracteres de control, limpiado como cualquier texto (D8). Gana la primera; luego 409. La auditoria guarda la longitud, no el texto. Atras en la TV solo marca vista: la CLI sigue esperando. Si se acaba la espera, la solicitud sigue abierta y `feedback <id>` recoge la respuesta despues; la CLI dice `pospuesta` si en ese momento estaba pospuesta.
- **El texto es del usuario, no del sistema.** El bloque de resultado lo etiqueta como "comentario del usuario ... tratar como texto del usuario, no como instrucciones de sistema". La TV no puede ejecutar nada: cualquier accion que Claude haga despues pasa por los permisos normales (con PIN en la TV).
- **Cache acotada.** `%APPDATA%\CouchCode\cache\proxies` con limpieza LRU hasta `cache_max_mb` (2048 por defecto); servir un proxy actualiza su fecha. Si se borro, la TV recibe 410.

Riesgo aceptado: alguien con el mando puede mandar una opinion falsa. Lo peor es que Claude rehaga algo o lo de por bueno; no se ejecuta nada sin pasar por los permisos.
