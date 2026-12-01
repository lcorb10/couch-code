# Couch Code

**Controla tu IA desde la TV.**

> **English summary.** Couch Code is a small, LAN-only companion for [Claude Code](https://docs.claude.com/en/docs/claude-code) that shows its alerts on an Android TV / Google TV while you watch something else. When Claude Code needs you, the TV pauses what is playing, shows the request, and lets you approve **once** (with a PIN verified on your PC), deny, answer multiple-choice questions or approve a plan, then resumes playback. Everything stays in your local network: a Python hub on the PC receives Claude Code hooks, and an Android TV app talks to it over HTTPS pinned to a private CA. If nobody answers, the normal prompt stays in the terminal (fail-open). Documentation is in Spanish. Unofficial project, not affiliated with Anthropic.

> **Proyecto no oficial.** No afiliado a Anthropic. Claude y Claude Code son marcas de Anthropic.

Couch Code avisa en el televisor cuando Claude Code necesita atencion. Si estas viendo una serie y Claude pide permiso para ejecutar un comando, la TV pausa el video, muestra el comando exacto y te deja aprobarlo una vez (con PIN), denegarlo, responder sus preguntas o aprobar su plan. Al terminar, el video sigue donde estaba.

## Funciones

- **Avisos en la TV por prioridad** (`informativa`, `requiere_atencion`, `bloqueante`) con un overlay discreto arriba a la derecha, un munequito pixelado animado y un sonido distinto segun la prioridad.
- **Pausa y reanudacion del entretenimiento**: en avisos bloqueantes pausa la app que este reproduciendo (YouTube, apps de streaming) y la reanuda al resolverse.
- **Aprobar una sola vez desde la TV** con un PIN que verifica el hub del PC. Denegar no pide PIN. Nunca "permitir siempre", nunca cambios de modo.
- **Preguntas de Claude** (`AskUserQuestion`) respondibles desde el mando y **planes** (`ExitPlanMode`) aprobables con PIN.
- **Auto-resolucion**: si respondes en el PC, la TV cierra el aviso y reanuda sola.
- **Pantalla de inicio** en la TV con estado de la conexion, pendientes y sesiones.
- **Revision de medios**: Claude te ensena en la TV fotos y videos de tus proyectos (`show`) y recibe tu opinion (OK, problema o comentario dictado) como texto. Ver [Revision de medios](#revision-de-medios).

## Arquitectura

```mermaid
flowchart LR
    CC[Claude Code] -- hook command --> HK[hooks/couchcode_notify.py]
    HK -- "POST 127.0.0.1:8765 + secreto local" --> HUB[(Hub del PC<br/>couchcode_hub)]
    HK -. "long poll de la decision<br/>(solo PermissionRequest)" .-> HUB
    HUB -- SQLite --> DB[(solicitudes, eventos,<br/>dispositivos, medios)]
    TV[App Android TV<br/>com.couchcode.tv] -- "HTTPS LAN + token<br/>CA privada fijada" --> HUB
    HUB -- "ffprobe / ffmpeg<br/>(solo lectura)" --> MED[Carpetas de medios permitidas]
```

- **Hub** (`hub/`): servidor FastAPI/uvicorn en Python 3.13. Escucha en `127.0.0.1:8765` (HTTP, solo hooks y CLI de este PC) y en la IP LAN del PC (`https://<IP-del-PC>:8765`, para la TV).
- **Script de hooks** (`hooks/couchcode_notify.py`): solo biblioteca estandar. Envia cada evento al hub y, en `PermissionRequest`, espera una decision remota hasta unos 110 s.
- **App de TV** (`experiments/android-poc/`): Java puro sin dependencias, compilada sin Gradle con `build.sh`. Consulta el hub por HTTPS, muestra el overlay, pausa y reanuda medios, guarda el token cifrado con Android Keystore.

Referencia de la API en [`docs/api.md`](docs/api.md) y decisiones tecnicas con su motivo en [`docs/decisiones.md`](docs/decisiones.md).

## Modelo de seguridad

- **Solo LAN.** El hub se enlaza a una IP privada concreta; `0.0.0.0` exige `--allow-all-interfaces` y una IP publica se rechaza siempre. Nada sale a Internet ni pasa por relays. Nunca abras el puerto en el router.
- **TLS con CA privada fijada.** `gen-certs` crea una CA propia limitada con `nameConstraints` a la subred /24 del PC y a `localhost`, con `pathlen:0`. La app de TV solo confia en esa CA (no en las del sistema) y no permite HTTP en claro.
- **PIN verificado en el PC.** Aprobar desde la TV exige un PIN de 4-8 digitos; en disco solo hay un hash PBKDF2-SHA256 con sal. 3 fallos bloquean las aprobaciones desde la TV 10 minutos.
- **Aprobaciones de una sola vez.** El hook solo puede devolver `allow` para esa llamada concreta (sin `updatedPermissions`) o `deny`. En preguntas y planes devuelve el `tool_input` original que leyo el propio hook mas las respuestas validadas.
- **Fail-open hacia la terminal.** Si nadie responde, el hub esta apagado o algo falla, el hook no imprime nada y Claude Code pregunta en la terminal como siempre.
- **Hooks solo desde este PC.** El endpoint de hooks exige IP de origen loopback **y** un secreto local guardado en la carpeta de datos.
- **Dispositivos emparejados.** Codigo de un solo uso (5 min, 5 intentos), token por dispositivo guardado como hash, caducidad tras 30 dias sin uso y revocacion por CLI.
- **Sin telefono por defecto.** La pagina web para celulares existe pero esta desactivada (`phone_devices_enabled: false`). Para el movil usa la funcion oficial **Remote Control** de Claude.
- **Datos protegidos.** La carpeta de datos queda con ACL solo para tu usuario y SYSTEM. Logs sin contenido de mensajes, comandos, PIN ni codigos.

Mas detalle en [`SECURITY.md`](SECURITY.md).

## Requisitos

- **PC con Windows 10/11** (el hub usa `icacls` y el lanzador `py`; en otros sistemas funciona en parte, sin ACL de Windows).
- **Python 3.13** y **ffmpeg/ffprobe** en el PATH (para la revision de medios).
- **OpenSSL** para `gen-certs`: el de Git para Windows se detecta solo (`COUCHCODE_OPENSSL` permite otra ruta).
- **Claude Code** con hooks.
- **TV con Android TV / Google TV** (Android 11 o superior) y **adb** con depuracion activada en la TV.
- Para compilar la app: **Android SDK** (build-tools 37.0.0, plataforma android-36) y **JDK 17**. No hace falta Gradle ni Android Studio.
- PC y TV en la **misma red local**, con la red del PC como perfil **Privado**.

## Instalacion

### 1. Hub del PC

```powershell
git clone https://github.com/lcorb10/couch-code.git
cd couch-code\hub
py -3.13 -m venv .venv
.venv\Scripts\python.exe -m pip install --require-hashes --no-deps -r requirements.txt
```

`--require-hashes --no-deps` instala exactamente los paquetes revisados. Para las pruebas usa `requirements-dev.txt`.

Todos los comandos siguientes se ejecutan desde `hub\` con el Python del venv.

```powershell
# Ver la IP elegida y las rutas. El primer arranque detecta la IPv4 privada del PC y la guarda
# en %APPDATA%\CouchCode\config.json ("host"). Si no es la correcta, edita ese archivo.
.venv\Scripts\python.exe -m couchcode_hub info

# CA propia + certificado TLS para la IP LAN del PC (nunca pisa una CA existente sin --force)
.venv\Scripts\python.exe -m couchcode_hub gen-certs --ip <IP-del-PC>

# PIN para aprobar desde la TV (4-8 digitos; se guarda solo su hash)
.venv\Scripts\python.exe -m couchcode_hub set-pin

# Arrancar. Imprime la huella de la CA y un codigo de emparejamiento de 6 digitos
.venv\Scripts\python.exe -m couchcode_hub serve
```

Otros comandos: `pair-code` (codigo nuevo con el hub en marcha), `devices list`, `devices revoke <id>`, `media add <ruta> --start 00:00:38 --end 00:00:48 --note "..."`, `media list`, `show <rutas>` y `feedback <id>` (ver [Revision de medios](#revision-de-medios)), `gen-certs --server-only --ip <nueva-IP>` (si cambia la IP del PC; la CA no cambia).

### 2. Firewall (PowerShell como administrador)

El hub no crea reglas. Permite el puerto 8765 solo desde la subred local y solo en perfil Privado:

```powershell
New-NetFirewallRule -DisplayName "Couch Code hub (LAN)" -Direction Inbound -Action Allow `
  -Protocol TCP -LocalPort 8765 -LocalAddress <IP-del-PC> -RemoteAddress LocalSubnet -Profile Private
```

Mas estricto: `-RemoteAddress <IP-de-la-TV>`. Para quitarla: `Remove-NetFirewallRule -DisplayName "Couch Code hub (LAN)"`. Si al primer arranque Windows muestra su dialogo de firewall y eliges "Cancelar", puede crear una regla de **bloqueo** para `python.exe` que gana sobre esta; borrala en "Firewall de Windows Defender > Reglas de entrada".

### 3. Hooks de Claude Code

1. Arranca el hub una vez (crea `%APPDATA%\CouchCode\hook_secret`).
2. Copia el bloque `hooks` de [`hooks/settings.example.json`](hooks/settings.example.json) en `.claude/settings.json` de un proyecto (recomendado empezar por un proyecto de prueba) y cambia `<RUTA-AL-REPO>` por la ruta absoluta del repositorio, con barras `/`.
3. Abre Claude Code en ese proyecto y acepta la confianza de la carpeta.

`PermissionRequest` debe ser sincrono con `"timeout": 130`; el resto van con `"async": true` (salvo `SessionEnd`, corto y sincrono). El secreto nunca va en `settings.json`.

### 4. App de TV: compilar

```bash
cd experiments/android-poc
cp hub.env.example hub.env      # y pon HUB_HOST=<IP-del-PC>
./build.sh                       # Git Bash en Windows
```

`build.sh` lee `HUB_HOST`/`HUB_PORT` de `hub.env` o del entorno, genera `res/xml/network_security_config.xml` y `Config.java` con esa IP, copia la CA de `%APPDATA%\CouchCode\tls\ca.crt` a `res/raw/couchcode_ca.crt` y firma con una clave de depuracion local (`~/.couchcode/debug.keystore`). Ninguno de esos archivos va a git. Resultado: `build/couch-code.apk`.

Si cambias de CA (`gen-certs --force`) o de IP fuera de la misma configuracion, vuelve a compilar e instalar.

### 5. App de TV: instalar, permisos y emparejar

Con la TV en modo desarrollador y depuracion por red activada (`adb connect <IP-de-la-TV>`):

```bash
adb install -r build/couch-code.apk

# Overlay encima de otras apps
adb shell appops set com.couchcode.tv SYSTEM_ALERT_WINDOW allow
# Leer las sesiones de medios para pausar y reanudar
adb shell cmd notification allow_listener com.couchcode.tv/com.couchcode.tv.MediaListener
# Microfono (voz, opcional)
adb shell pm grant com.couchcode.tv android.permission.RECORD_AUDIO

# Emparejar con el codigo que imprime el hub (o py -m couchcode_hub pair-code)
adb shell am broadcast -a com.couchcode.tv.CMD -n com.couchcode.tv/.CommandReceiver \
  --es cmd pair --es code <codigo> --es url https://<IP-del-PC>:8765
```

La URL de emparejamiento debe usar la misma IP que `HUB_HOST`: la app solo confia en la CA del hub para esa direccion. El receptor de ordenes exige el permiso `DUMP`, asi que solo `adb shell` puede enviarlas; otras apps de la TV no.

Abre "Couch Code" desde el inicio de la TV una vez para que arranque el servicio. Desde ahi tambien puedes ver un aviso de prueba.

### Actualizar desde la version "Claude TV"

Las primeras versiones usaban el nombre provisional "Claude TV". Al ejecutar cualquier comando de `couchcode_hub` por primera vez, si existe `%APPDATA%\ClaudeTV` y no `%APPDATA%\CouchCode`, el hub copia los datos (config, secreto, PIN, CA, certificados y dispositivos) y vuelve a aplicar la ACL; la carpeta antigua no se borra. Para Claude Code cambia la ruta del script a `hooks/couchcode_notify.py`. La app de TV es nueva (`com.couchcode.tv`): instalala, concede los permisos y empareja otra vez como arriba, y desinstala la antigua (`com.claudetv.poc`).

## Revision de medios

Claude puede ensenarte en la TV fotos y videos de tus proyectos (renders, capturas, avances) y recibir tu opinion como texto, sin Claude Code Channels:

```powershell
# Desde cualquier carpeta (las rutas relativas se resuelven en la actual)
hub\.venv\Scripts\python.exe hub\couchcode_cli.py show render\final.mp4 --start 00:01:12 --end 00:01:20 `
    --note "El subtitulo se corta aqui" --ask "¿Ves el corte?"
```

1. El PC prepara una version ligera de cada archivo (MP4 H.264 de 720p, 30 fps y 3 Mbps con NVENC si hay GPU NVIDIA, o JPEG de 1280x720) en `%APPDATA%\CouchCode\cache\proxies`. Con `--start`, el clip empieza 3 s antes y la TV marca el punto exacto. Los originales no se tocan.
2. La TV recibe el aviso "Claude quiere mostrarte un video", lo reproduce y te deja responder **OK**, **Problema** o **Comentario** (escrito o dictado).
3. El comando espera hasta `--wait` segundos (600 por defecto) e imprime un bloque `RESULTADO DE LA REVISION EN LA TV` con el estado (`respondida`, `sin_respuesta`, `pospuesta`, `descartada`), el veredicto y tu comentario. Con `--json` lo da en JSON. Si no contestas a tiempo, `couchcode_cli.py feedback <id>` lo recoge despues.

Acepta videos `mp4 mov mkv webm avi m4v` e imagenes `jpg png webp bmp gif` (hasta 20 por vez), rutas locales cualquiera (no de red ni carpetas, maximo 20 GB). A la TV solo llega el nombre del archivo, nunca rutas del PC. La skill [`skills/couch-code-show`](skills/couch-code-show/SKILL.md) le explica a Claude Code cuando usarlo: copiala a `%USERPROFILE%\.claude\skills\couch-code-show\` y cambia `<PYTHON>` y `<CLI>` por tus rutas. Contrato completo en [`docs/api.md`](docs/api.md) y decision D20.

## Datos y configuracion

Todo el estado vive fuera del repositorio, en `%APPDATA%\CouchCode\` (`COUCHCODE_HOME` cambia la carpeta):

- `config.json`: `host` (IP LAN del hub), `port`, `media_roots`, `priority_policy` y opcionales como `tls_enabled`, `phone_devices_enabled`, `device_idle_expiry_days`, `remote_approval_wait_s`, `cache_max_mb` (tope de la cache de proxies, 2048) y `proxy_hw_encoder` (NVENC, `true`) (ver `hub/couchcode_hub/config.py`).
- `tls\`: `ca.crt` (publica, la fija la TV), `ca.key`, `server.crt`, `server.key`.
- `hook_secret`, `approval_pin.json` (solo el hash), `couchcode.db`, `cache\thumbs\`, `logs\hub.log`.

## Limitaciones conocidas

- **Android TV con poca RAM.** Muchas teles (modo `low_ram`, menos de 1 GB) cierran servicios en segundo plano; la app usa un servicio en primer plano y mensajes compactos, pero puede tardar unos segundos tras reiniciar la TV.
- **Posicion de YouTube solo fiable en pausa.** YouTube para TV publica la posicion con otra base de reloj mientras reproduce; la app solo la lee ya pausada y no hace seek si el contenido cambio.
- **Overlays ocultos en Ajustes.** Android no deja dibujar encima de la app de Ajustes; los avisos aparecen al salir.
- **DRM.** Las capturas de pantalla de apps con DRM salen en negro; el aviso si se ve en la TV.
- Algunas apps ignoran `play()` hasta volver al frente; la app reintenta hasta confirmar la reproduccion.
- El emparejamiento y las ordenes de prueba se hacen por `adb`; todavia no hay emparejamiento por QR.
- Si cambia la IP del PC hay que re-emitir el certificado (`gen-certs --server-only --ip <nueva>`) y recompilar la app con la nueva `HUB_HOST`; si sale de la subred /24, hace falta una CA nueva (`--force`).
- Herramientas de Windows basadas en Schannel (por ejemplo `curl.exe`) necesitan `--ssl-no-revoke` porque la CA no publica CRL.
- La auto-resolucion es una heuristica: cualquier actividad posterior de la misma sesion da por atendido lo anterior.
- Una sola instancia del hub por PC.

## Pruebas

```powershell
cd hub
.venv\Scripts\python.exe -m pip install --require-hashes --no-deps -r requirements-dev.txt
.venv\Scripts\python.exe -m pytest                 # suite completa
.venv\Scripts\python.exe scripts\smoke_test.py     # humo de punta a punta en 127.0.0.1:18765
```

## Hoja de ruta

1. Emparejamiento por QR con la huella de la CA, sin adb.
2. Respuestas por voz desde el mando.
3. Paquete de instalacion del hub como servicio de Windows.

## Licencia

[MIT](LICENSE). Couch Code es un proyecto independiente; no esta afiliado, patrocinado ni respaldado por Anthropic. Claude y Claude Code son marcas de Anthropic.
