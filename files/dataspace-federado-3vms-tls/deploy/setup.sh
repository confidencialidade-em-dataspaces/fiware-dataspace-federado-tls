set -euo pipefail
cd "$(dirname "$0")/.."

ROLE=${1:-}; M=${2:-}; B=${3:-}; A=${4:-}; TOKEN=${5:-dataspace-demo-trust-2026}
case "$ROLE" in montadora|baterias|assentos) ;; *)
  echo "Uso: bash deploy/setup.sh <montadora|baterias|assentos> IP_MONTADORA IP_BATERIAS IP_ASSENTOS [TOKEN]"; exit 1;; esac
[ -n "$M" ] && [ -n "$B" ] && [ -n "$A" ] || { echo "Informe os 3 IPs."; exit 1; }

echo "==> [1/5] Pacotes basicos"
sudo apt-get update -y
sudo apt-get install -y curl ca-certificates python3 python3-pip

echo "==> [2/5] Docker"
if ! command -v docker >/dev/null 2>&1; then
  curl -fsSL https://get.docker.com | sudo sh
fi
sudo systemctl enable --now docker
sudo usermod -aG docker "$USER" || true
sudo docker compose version

echo "==> [3/5] Relogio (NTP)"
sudo timedatectl set-ntp true || true
timedatectl | grep -i synchronized || true

echo "==> [4/5] Certificados e arquivo .env"
for f in tls/certs/ca.crt "tls/certs/$ROLE.crt" "tls/certs/$ROLE.key"; do
  [ -f "$f" ] || { echo "Falta $f. Gere com: bash tls/gerar-certificados.sh $M $B $A (e copie para esta VM)"; exit 1; }
done
cat > .env <<EOF
IP_MONTADORA=$M
IP_BATERIAS=$B
IP_ASSENTOS=$A
PEER_PORT=8443
SHARED_TOKEN=$TOKEN
POLICY_TTL_MINUTES=15
EOF
cat .env
chmod +x deploy/verificar.sh tools/*.sh 2>/dev/null || true

echo "==> [5/5] Subindo containers de '$ROLE' (o primeiro build demora alguns minutos)"
sudo docker compose -f "deploy/docker-compose.$ROLE.yaml" --env-file .env up -d --build
sleep 5
sudo docker compose -f "deploy/docker-compose.$ROLE.yaml" --env-file .env ps

echo
echo "Teste local do conector:"
curl -s -m 10 --cacert tls/certs/ca.crt https://localhost:8443/health && echo || echo "(conector ainda iniciando; tente: curl http://localhost:8080/health)"
echo
echo "Pronto: VM '$ROLE' no ar. Quando as 3 estiverem prontas, rode em qualquer uma: ./deploy/verificar.sh"
[ "$ROLE" = montadora ] && echo "Simulador: http://$M:8090/?montadora=https://$M:8443&baterias=https://$B:8443&assentos=https://$A:8443"
exit 0
