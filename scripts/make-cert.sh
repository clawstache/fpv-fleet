#!/usr/bin/env bash
# Make a local CA + HTTPS cert for the fleet app (LAN, self-signed). Chrome's Web Serial
# needs a secure context: either click through the warning once ("Advanced → Proceed"),
# or import ca.crt as a trusted authority on each PC to get a clean padlock.
# Usage: scripts/make-cert.sh [extra-ip-or-hostname ...]   (default: this host's IPs + hostname)
set -euo pipefail
D=${FLEET_TLS_DIR:-$HOME/.config/fleet-app/tls}
mkdir -p "$D"; chmod 700 "$D"; cd "$D"
SAN="DNS:localhost,DNS:$(hostname),IP:127.0.0.1"
for ip in $(hostname -I 2>/dev/null || ip -4 -o addr show scope global | awk '{print $4}' | cut -d/ -f1); do SAN="$SAN,IP:${ip%/*}"; done
for x in "$@"; do if [[ $x =~ ^[0-9.]+$ ]]; then SAN="$SAN,IP:$x"; else SAN="$SAN,DNS:$x"; fi; done
[ -f ca.key ] || openssl req -x509 -newkey rsa:2048 -nodes -days 3650 -subj "/CN=FPV Fleet App Local CA" \
  -keyout ca.key -out ca.crt -addext "basicConstraints=critical,CA:TRUE" -addext "keyUsage=critical,keyCertSign,cRLSign"
openssl req -newkey rsa:2048 -nodes -subj "/CN=$(hostname)" -keyout server.key -out server.csr
printf "subjectAltName=%s\nextendedKeyUsage=serverAuth\nbasicConstraints=CA:FALSE\n" "$SAN" > ext.cnf
openssl x509 -req -in server.csr -CA ca.crt -CAkey ca.key -CAcreateserial -days 825 -extfile ext.cnf -out server.crt
chmod 600 ca.key server.key
echo "cert: $D/server.crt  key: $D/server.key  CA (import on clients): $D/ca.crt"
echo "SAN: $SAN"
