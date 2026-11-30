# Seguridad

Couch Code puede aprobar acciones de Claude Code en tu PC, asi que los fallos de seguridad importan. Gracias por avisar con responsabilidad.

## Como reportar una vulnerabilidad

- Usa **GitHub > Security > Report a vulnerability** (aviso privado) en este repositorio.
- No abras un issue publico con detalles explotables.
- Incluye version o commit, pasos para reproducirlo, impacto esperado y, si puedes, una propuesta de arreglo.
- Respuesta inicial en unos 7 dias. Es un proyecto personal sin recompensas economicas.

Versiones con soporte: solo la rama `main`.

## Modelo de amenazas (resumen)

**Que se protege:** la decision de permitir acciones de Claude Code en el PC, el secreto de hooks, los tokens de dispositivo, el PIN de la TV, la clave privada de la CA y el contenido de las solicitudes (comandos, rutas, planes).

**Supuestos:** el PC es de confianza (quien controla tu usuario de Windows ya controla Claude Code). La red local es semiconfiable: puede haber otros equipos o invitados en la Wi-Fi. La TV esta en un espacio compartido y cualquiera puede usar el mando.

| Amenaza | Mitigacion |
|---|---|
| Un equipo de la LAN envia hooks falsos o lee decisiones | Endpoints de hooks y administracion solo desde loopback **y** con secreto local; el loopback no escucha en la LAN |
| Alguien en la Wi-Fi intercepta tokens o el PIN | TLS 1.2+ en el socket LAN con CA privada fijada en la app; HTTP en claro bloqueado en la app |
| La CA privada se usa para suplantar otros sitios | `nameConstraints` a la subred /24 del PC y `localhost`, `pathlen:0`; la clave de la CA nunca sale del PC |
| Alguien con el mando aprueba un comando | Aprobar exige PIN verificado en el PC (PBKDF2, tiempo constante, bloqueo tras 3 fallos); denegar es libre |
| Una aprobacion remota se convierte en permiso permanente | El hook solo emite `allow` de una vez, sin `updatedPermissions`; en preguntas y planes devuelve el `tool_input` original que leyo el propio hook |
| Ataques de navegador (DNS rebinding, CSRF) | Validacion de `Host` y `Origin`, CSP estricta, sin `/docs` ni OpenAPI |
| Texto malicioso en mensajes de Claude | Limpieza de caracteres invisibles y bidi, enmascarado de credenciales, truncado, `textContent` |
| Lectura de archivos arbitrarios via medios | Lista blanca de carpetas con ruta real, rechazo de UNC y traversal, revalidacion en cada acceso |
| Dispositivo robado o perdido | Token por dispositivo (hash en disco), caducidad por inactividad, `devices revoke` inmediato |
| Exposicion a Internet | Bind solo a IP privada; IPs publicas rechazadas; regla de firewall limitada a `LocalSubnet` |
| Fallo del hub o de la red | Fail-open: sin respuesta, Claude Code pregunta en la terminal como siempre |

**Fuera de alcance:** un atacante con control de tu usuario de Windows o de la TV (root/adb), apps maliciosas con permisos de accesibilidad en la TV y la seguridad del propio Claude Code.

**Riesgos aceptados:** responder preguntas (`AskUserQuestion`) desde la TV no pide PIN, porque no ejecuta nada por si solo; cualquier accion posterior vuelve a pasar por los permisos. La primera descarga de `/ca.crt` en un telefono no esta protegida; compara la huella SHA-256 que imprime el hub.
