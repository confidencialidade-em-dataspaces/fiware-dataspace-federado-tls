#!/usr/bin/env bash
# Sobe a demo federada SEM Docker: 3 Orions simulados (tools/mock_orion.py) + 3 conectores
# + simulador estático. Requer: pip install -r connector/requirements.txt
# Uso: ./tools/run_local.sh        (Ctrl+C encerra tudo)
set -euo pipefail
cd "$(dirname "$0")/.."
PY=${PYTHON:-python3}

export ORION_URL_MONTADORA=http://localhost:1026  PUBLIC_URL_MONTADORA=http://localhost:8080
export ORION_URL_BATERIAS=http://localhost:1027   PUBLIC_URL_BATERIAS=http://localhost:8081
export ORION_URL_ASSENTOS=http://localhost:1028   PUBLIC_URL_ASSENTOS=http://localhost:8082

pids=()
trap 'kill ${pids[@]} 2>/dev/null' EXIT
$PY tools/mock_orion.py 1026 & pids+=($!)
$PY tools/mock_orion.py 1027 & pids+=($!)
$PY tools/mock_orion.py 1028 & pids+=($!)
(cd connector && PARTICIPANT_ID=montadora $PY -m uvicorn app:app --port 8080 --log-level warning) & pids+=($!)
(cd connector && PARTICIPANT_ID=baterias  $PY -m uvicorn app:app --port 8081 --log-level warning) & pids+=($!)
(cd connector && PARTICIPANT_ID=assentos  $PY -m uvicorn app:app --port 8082 --log-level warning) & pids+=($!)
$PY -m http.server 8090 --directory simulator >/dev/null 2>&1 & pids+=($!)
echo "Simulador: http://localhost:8090   (Ctrl+C para encerrar)"
wait
