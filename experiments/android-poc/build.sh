#!/usr/bin/env bash
# Compila la app de TV sin Gradle ni dependencias externas: aapt2 + javac + d8 + zipalign + apksigner.
#
# Configuracion (variables de entorno o archivo local hub.env, que no se sube a git):
#   HUB_HOST   IP LAN del PC con el hub (obligatoria), p. ej. 192.168.1.50
#   HUB_PORT   puerto del hub (8765 por defecto)
#   CA_FILE    CA del hub (por defecto %APPDATA%/CouchCode/tls/ca.crt, creada con gen-certs)
#   ANDROID_HOME, JAVA_HOME, BUILD_TOOLS (37.0.0), PLATFORM (android-36), KEYSTORE
#
# Genera (ignorados por git): res/xml/network_security_config.xml, res/raw/couchcode_ca.crt y
# gen/com/couchcode/tv/Config.java. Salida: build/couch-code.apk
set -euo pipefail
cd "$(dirname "$0")"

ENV_HUB_HOST="${HUB_HOST:-}"; ENV_HUB_PORT="${HUB_PORT:-}"; ENV_CA_FILE="${CA_FILE:-}"
if [ -f hub.env ]; then
  # Solo se leen claves conocidas (no se ejecuta el archivo).
  while IFS='=' read -r k v; do
    v="${v%$'\r'}"
    case "$k" in HUB_HOST) HUB_HOST="$v" ;; HUB_PORT) HUB_PORT="$v" ;; CA_FILE) CA_FILE="$v" ;; esac
  done < <(grep -E '^(HUB_HOST|HUB_PORT|CA_FILE)=' hub.env || true)
fi
# El entorno gana sobre hub.env
HUB_HOST="${ENV_HUB_HOST:-${HUB_HOST:-}}"
HUB_PORT="${ENV_HUB_PORT:-${HUB_PORT:-8765}}"
CA_FILE="${ENV_CA_FILE:-${CA_FILE:-}}"

if [ -z "$HUB_HOST" ]; then
  echo "ERROR: falta HUB_HOST. Copia hub.env.example a hub.env y pon la IP LAN del PC." >&2; exit 2
fi
if ! [[ "$HUB_HOST" =~ ^(10|172|192)\.[0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3}$ ]]; then
  echo "ERROR: HUB_HOST debe ser una IPv4 privada de la LAN (p. ej. 192.168.1.50), no '$HUB_HOST'." >&2; exit 2
fi
if ! [[ "$HUB_PORT" =~ ^[0-9]{1,5}$ ]]; then echo "ERROR: HUB_PORT invalido: '$HUB_PORT'" >&2; exit 2; fi
if [ -z "$CA_FILE" ]; then
  APPDATA_DIR="$(cygpath -u "${APPDATA:-$HOME/AppData/Roaming}")"
  CA_FILE="$APPDATA_DIR/CouchCode/tls/ca.crt"
  # Datos aun sin migrar (version anterior con el nombre provisional ClaudeTV)
  [ -f "$CA_FILE" ] || { [ -f "$APPDATA_DIR/ClaudeTV/tls/ca.crt" ] && CA_FILE="$APPDATA_DIR/ClaudeTV/tls/ca.crt"; } || true
fi
if [ ! -f "$CA_FILE" ] || ! grep -q "BEGIN CERTIFICATE" "$CA_FILE"; then
  echo "ERROR: no se encontro la CA del hub en '$CA_FILE'. Ejecuta antes: py -m couchcode_hub gen-certs" >&2; exit 2
fi

SDK="${ANDROID_HOME:-$HOME/Android/sdk}"
JDK="${JAVA_HOME:-$HOME/Android/jdk17}"
JDK="$(cygpath -u "$JDK")"; SDK="$(cygpath -u "$SDK")"
BT="$SDK/build-tools/${BUILD_TOOLS:-37.0.0}"
JAR="$SDK/platforms/${PLATFORM:-android-36}/android.jar"
OUT=build
export JAVA_HOME="$(cygpath -w "$JDK")"; export PATH="$JDK/bin:$PATH"
rm -rf "$OUT" gen; mkdir -p "$OUT/classes" "$OUT/dex" gen/com/couchcode/tv res/xml res/raw

# Archivos generados con la configuracion local
sed "s/@HUB_HOST@/$HUB_HOST/g" templates/network_security_config.xml.in > res/xml/network_security_config.xml
sed -e "s/@HUB_HOST@/$HUB_HOST/g" -e "s/@HUB_PORT@/$HUB_PORT/g" templates/Config.java.in > gen/com/couchcode/tv/Config.java
cp "$CA_FILE" res/raw/couchcode_ca.crt
echo "Hub: https://$HUB_HOST:$HUB_PORT  CA: $CA_FILE"

"$BT/aapt2.exe" compile --dir res -o "$OUT/res.zip"
"$BT/aapt2.exe" link -o "$OUT/base.apk" -I "$JAR" --manifest AndroidManifest.xml \
  --min-sdk-version 30 --target-sdk-version 34 "$OUT/res.zip"
"$JDK/bin/javac" -encoding UTF-8 -source 11 -target 11 -Xlint:-options -classpath "$JAR" \
  -d "$OUT/classes" $(find src gen -name '*.java')
cmd //c "$(cygpath -w "$BT/d8.bat") --release --lib $(cygpath -w "$JAR") --min-api 30 --output $(cygpath -w "$OUT/dex") $(find "$OUT/classes" -name '*.class' -exec cygpath -w {} \; | tr '\n' ' ')"
py -I -c "import zipfile,sys; z=zipfile.ZipFile(sys.argv[1],'a'); z.write(sys.argv[2],'classes.dex'); z.close()" "$OUT/base.apk" "$OUT/dex/classes.dex"
"$BT/zipalign.exe" -f -p 4 "$OUT/base.apk" "$OUT/aligned.apk"

# Clave de firma de depuracion local (fuera del repositorio)
KS="${KEYSTORE:-$HOME/.couchcode/debug.keystore}"
if [ ! -f "$KS" ]; then
  mkdir -p "$(dirname "$KS")"
  "$JDK/bin/keytool" -genkeypair -keystore "$KS" -storepass couchcode-debug -keypass couchcode-debug \
    -alias debug -keyalg RSA -keysize 2048 -validity 3650 -dname "CN=Couch Code debug" >/dev/null 2>&1
fi
cmd //c "$(cygpath -w "$BT/apksigner.bat") sign --ks $(cygpath -w "$KS") --ks-pass pass:couchcode-debug --out $(cygpath -w "$OUT/couch-code.apk") $(cygpath -w "$OUT/aligned.apk")"
cmd //c "$(cygpath -w "$BT/apksigner.bat") verify $(cygpath -w "$OUT/couch-code.apk")" && echo "OK -> $OUT/couch-code.apk"
