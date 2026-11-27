#!/usr/bin/env bash
# Verifica a implantacao em 3 VMs -- CENARIO B (HTTPS/TLS entre conectores).
# Rode de qualquer VM, na raiz do projeto (precisa de tls/certs/ca.crt).
# Uso: ./deploy/verificar.sh            (le IP_* e PEER_PORT do .env)
#      ./deploy/verificar.sh IP1 IP2 IP3   (montadora baterias assentos)
set -uo pipefail
cd "$(dirname "$0")/.."
PORT=8443
if [ $# -eq 3 ]; then M=$1; B=$2; A=$3
else set -a; . ./.env; set +a; M=$IP_MONTADORA; B=$IP_BATERIAS; A=$IP_ASSENTOS; PORT=${PEER_PORT:-8443}; fi
CA=tls/certs/ca.crt
[ -f "$CA" ] || { echo "Falta $CA (gere com tls/gerar-certificados.sh e copie para esta VM)"; exit 1; }

ok=0; fail=0
chk() { if [ "$2" = "0" ]; then echo "  OK    $1"; ok=$((ok+1)); else echo "  FALHA $1"; fail=$((fail+1)); fi; }
ALL="montadora:$M baterias:$B assentos:$A"

echo "1) Conectores respondendo via proxy HTTPS (certificado validado pela CA)"
for pair in $ALL; do n=${pair%%:*}; ip=${pair#*:}
  curl -s -m 5 --cacert "$CA" "https://$ip:$PORT/health" | grep -q "\"participant\":\"$n\""
  chk "proxy-$n  https://$ip:$PORT/health" $?
done

echo "2) Orion de cada VM alcancado pelo proprio conector (via HTTPS)"
for pair in $ALL; do n=${pair%%:*}; ip=${pair#*:}
  curl -s -m 8 -f --cacert "$CA" "https://$ip:$PORT/entities" >/dev/null; chk "orion-$n via proxy-$n" $?
done

echo "3) Versao do TLS negociada"
for pair in $ALL; do n=${pair%%:*}; ip=${pair#*:}
  v=$(echo | openssl s_client -connect "$ip:$PORT" -CAfile "$CA" 2>/dev/null | grep -E "^ *Protocol *:|New, TLSv" | head -1 | sed 's/^ *//')
  [ -n "$v" ]; chk "proxy-$n: ${v:-sem handshake}" $?
done

echo "4) Conector NAO deve aceitar HTTP pela rede (porta 8080 fechada para fora)"
for pair in $ALL; do n=${pair%%:*}; ip=${pair#*:}
  curl -s -m 3 "http://$ip:8080/health" >/dev/null 2>&1; r=$?
  [ $r -ne 0 ]; chk "connector-$n inacessivel em http://$ip:8080" $?
done

echo "5) Orion NAO deve estar exposto na rede (porta 1026 fechada para fora)"
for pair in $ALL; do n=${pair%%:*}; ip=${pair#*:}
  curl -s -m 3 "http://$ip:1026/version" >/dev/null 2>&1; r=$?
  [ $r -ne 0 ]; chk "orion-$n inacessivel em $ip:1026" $?
done

echo; echo "Resultado: $ok ok, $fail falha(s)"
[ $fail -eq 0 ] && echo "Fluxo E0-E7 por linha de comando:  CA_FILE=$CA URL_MONTADORA=https://$M:$PORT URL_BATERIAS=https://$B:$PORT URL_ASSENTOS=https://$A:$PORT python3 tools/roteiro.py"
exit $fail
