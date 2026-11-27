#!/usr/bin/env bash
# Verifica a implantacao em 3 VMs. Rode de qualquer maquina que alcance as 3 VMs (porta 8080).
# Uso: ./deploy/verificar.sh            (le IP_* do .env na raiz)
#      ./deploy/verificar.sh IP1 IP2 IP3   (montadora baterias assentos)
set -uo pipefail
cd "$(dirname "$0")/.."
if [ $# -eq 3 ]; then M=$1; B=$2; A=$3
else set -a; . ./.env; set +a; M=$IP_MONTADORA; B=$IP_BATERIAS; A=$IP_ASSENTOS; fi

ok=0; fail=0
chk() { if [ "$2" = "0" ]; then echo "  OK    $1"; ok=$((ok+1)); else echo "  FALHA $1"; fail=$((fail+1)); fi; }

echo "1) Conectores respondendo (porta 8080)"
for pair in "montadora:$M" "baterias:$B" "assentos:$A"; do
  n=${pair%%:*}; ip=${pair#*:}
  out=$(curl -s -m 5 "http://$ip:8080/health"); echo "$out" | grep -q "\"participant\":\"$n\""
  chk "connector-$n  http://$ip:8080/health" $?
done

echo "2) Orion de cada VM alcanca o proprio conector? (/entities consulta o Orion local)"
for pair in "montadora:$M" "baterias:$B" "assentos:$A"; do
  n=${pair%%:*}; ip=${pair#*:}
  curl -s -m 8 -f "http://$ip:8080/entities" >/dev/null; chk "orion-$n via connector-$n" $?
done

echo "3) Orion NAO deve estar exposto na rede (porta 1026 fechada para fora)"
for pair in "montadora:$M" "baterias:$B" "assentos:$A"; do
  n=${pair%%:*}; ip=${pair#*:}
  curl -s -m 3 "http://$ip:1026/version" >/dev/null 2>&1; r=$?
  [ $r -ne 0 ]; chk "orion-$n inacessivel em $ip:1026" $?
done

echo; echo "Resultado: $ok ok, $fail falha(s)"
[ $fail -eq 0 ] && echo "Para o fluxo completo E0-E7:  URL_MONTADORA=http://$M:8080 URL_BATERIAS=http://$B:8080 URL_ASSENTOS=http://$A:8080 python tools/roteiro.py"
exit $fail
