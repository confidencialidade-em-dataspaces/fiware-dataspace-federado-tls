#!/usr/bin/env bash
# Gera a Autoridade Certificadora (CA) do laboratorio e um certificado de servidor
# para o proxy HTTPS de cada participante. Rode UMA vez, em uma das VMs (ou no WSL),
# na raiz do projeto:
#   bash tls/gerar-certificados.sh <IP_MONTADORA> <IP_BATERIAS> <IP_ASSENTOS>
# Saida em tls/certs/:
#   ca.crt                      -> copiar para as 3 VMs e instalar no Windows (navegador)
#   ca.key                      -> chave privada da CA: NAO copiar para as VMs; guardar
#   <participante>.crt / .key   -> certificado e chave do proxy de cada VM
# Se os IPs das VMs mudarem, rode de novo (a CA existente e reaproveitada).
set -euo pipefail
cd "$(dirname "$0")"
M=${1:-}; B=${2:-}; A=${3:-}
[ -n "$M" ] && [ -n "$B" ] && [ -n "$A" ] || { echo "Uso: bash tls/gerar-certificados.sh IP_MONTADORA IP_BATERIAS IP_ASSENTOS"; exit 1; }
DIAS=${DIAS:-825}
mkdir -p certs && cd certs

if [ ! -f ca.key ]; then
  echo "==> Criando a CA do laboratorio"
  openssl genrsa -out ca.key 4096
  openssl req -x509 -new -key ca.key -sha256 -days 3650 -out ca.crt \
    -subj "/C=BR/O=TCC FATEC SCS - Data Space Federado/CN=CA Laboratorio Data Space"
else
  echo "==> CA existente reaproveitada (tls/certs/ca.key)"
fi

emitir() {  # participante ip
  local n=$1 ip=$2
  echo "==> Certificado do proxy de '$n' (IP $ip)"
  openssl genrsa -out "$n.key" 2048
  openssl req -new -key "$n.key" -out "$n.csr" -subj "/C=BR/O=TCC FATEC SCS - Data Space Federado/CN=$n"
  cat > "$n.ext" <<EXT
basicConstraints = CA:FALSE
keyUsage = critical, digitalSignature, keyEncipherment
extendedKeyUsage = serverAuth
subjectAltName = IP:$ip, DNS:$n, DNS:proxy-$n, DNS:localhost, IP:127.0.0.1
EXT
  openssl x509 -req -in "$n.csr" -CA ca.crt -CAkey ca.key -CAcreateserial \
    -out "$n.crt" -days "$DIAS" -sha256 -extfile "$n.ext"
  rm -f "$n.csr" "$n.ext"
  openssl verify -CAfile ca.crt "$n.crt"
}
emitir montadora "$M"
emitir baterias "$B"
emitir assentos "$A"
chmod 644 ./*.crt ./*.key; chmod 600 ca.key

echo
echo "Pronto. Arquivos em tls/certs/:"; ls -1
echo "Lembre: ca.key fica so com voces; ca.crt vai para as 3 VMs e para o Windows."
