#!/bin/bash
# AIOPS-VIT — FASE 2: demo curta com Loki local (um bug só, família conhecida).
#
# Roteiro: serviço de brinquedo do r1 do AIOPS-108 (pool exhaustion) → Loki →
# regra LogQL do Grafana → webhook do aiops-agent → logs do Loki → diagnóstico
# --no-llm → rascunho de card. Reaproveita teste-loop/aiops-108 (toy, regra,
# contact point) e o desenho de launcher/pacotes do 111/113.
#
# Roda no host de orquestração; os containers sobem num host Docker remoto via
# contexto docker. Nada é publicado em porta; nenhum túnel é aberto.
#
# Uso (sem argumentos; tudo por variável de ambiente, sem padrão para o host):
#   AIOPSVIT_DOCKER_CONTEXT=<contexto docker> AIOPSVIT_SSH_HOST=<host ssh> \
#     bash teste-loop/aiopsvit-demo/run-demo.sh
# Opcionais: AIOPSVIT_CI_SLOT (padrão ~/iago-ci-infra/ci-slot.sh, no host remoto),
#   AIOPSVIT_VENV_SP (site-packages com os 6 pacotes puros; padrão
#   ../analise/.venv/lib/python3.12/site-packages, relativo à raiz do repo).
#
# Regras: só imagens já presentes (--pull never), --memory em todos, nomes
# aiopsvit-*, rede aiopsvit-net, dentro de uma vaga do ci-slot.sh (acquire aqui,
# release no trap, nunca --force), teto rígido de 900 s por watchdog, limpeza
# sempre (só aiopsvit-*). Slack em dry-run, Jira não chamado.
# Desvio aprovado (13/12 07:23): o toy roda na hybrid-rag-service-api:latest
# (Python 3.11), porque a python:3.12-slim não existe mais no host Docker.

set -euo pipefail

LIMIT_LINE="família conhecida; com bug novo a heurística erra (ver README)"
OWNER="aiops-vit"
PROJECT="aiops-agent"
CAP_S=900
ACQUIRE_WAIT_S=1800

IMG_LOKI="grafana/loki:3.7.11"
IMG_GRAFANA="grafana/grafana-oss:13.0.2"
IMG_AGENT="hybrid-rag-service-api:latest"   # agente E toy (desvio aprovado)

NET="aiopsvit-net"
C_LOKI="aiopsvit-loki"
C_GRAFANA="aiopsvit-grafana"
C_AGENT="aiopsvit-agent"
C_TOY="aiopsvit-toy-r1"
CONTAINERS="$C_TOY $C_GRAFANA $C_AGENT $C_LOKI"   # ordem de remoção

PKGS="pydantic_settings structlog drain3 cachetools jsonpickle slack_sdk"
TOY_DURATION_S=150
WAIT_DRAFT_S=360

: "${AIOPSVIT_DOCKER_CONTEXT:?defina AIOPSVIT_DOCKER_CONTEXT}"
: "${AIOPSVIT_SSH_HOST:?defina AIOPSVIT_SSH_HOST}"
CI_SLOT_CMD="${AIOPSVIT_CI_SLOT:-~/iago-ci-infra/ci-slot.sh}"
export DOCKER_CONTEXT="$AIOPSVIT_DOCKER_CONTEXT"

REPO="$(git rev-parse --show-toplevel)"
cd "$REPO"
DEMO="teste-loop/aiopsvit-demo"
VENV_SP="${AIOPSVIT_VENV_SP:-../analise/.venv/lib/python3.12/site-packages}"
SHA="$(git rev-parse --short=7 HEAD)"

OUT="$DEMO/gravacao"
STATE="$(mktemp -d "${TMPDIR:-/tmp}/aiopsvit.XXXXXX")"
MAIN_PID=$$
SLOT_NUM=""
WATCHDOG_PID=""

ts() { date '+%Y-%m-%d %H:%M:%S %z'; }
say() { printf '[%s] %s\n' "$(ts)" "$*"; }
ev() { printf '%s | %s\n' "$(ts)" "$*" >>"$OUT/eventos.txt"; say "EVENTO: $*"; }
die() { say "ERRO: $*"; exit 1; }
stop_here() { say "PARE: $*"; exit 2; }   # falta imagem/pacote/ferramenta: decisão do Allan

ssh_m() { ssh -o BatchMode=yes -o ConnectTimeout=15 -o ServerAliveInterval=30 "$AIOPSVIT_SSH_HOST" "$@"; }

# ---------------------------------------------------------------- preflight
# (nada é criado antes daqui; sem trap de limpeza armado ainda)
for t in git docker ssh tar python3 mktemp; do
  command -v "$t" >/dev/null 2>&1 || stop_here "ferramenta ausente no orquestrador: $t"
done
[ -z "$(git status --porcelain)" ] || die "worktree com mudanças; a demo roda num SHA commitado"
[ -d "$OUT" ] && die "$OUT já existe; a demo roda UMA vez (apague só se o supervisor mandar)"
for p in $PKGS; do
  [ -d "$VENV_SP/$p" ] || stop_here "pacote puro ausente: $p em $VENV_SP"
done
SO_FOUND="$(find $(for p in $PKGS; do printf '%s/%s ' "$VENV_SP" "$p"; done) -name '*.so')"
if [ -n "$SO_FOUND" ]; then
  stop_here "algum dos 6 pacotes tem .so; não é puro"
fi
docker context inspect "$DOCKER_CONTEXT" >/dev/null 2>&1 || stop_here "contexto docker inexistente"
for img in "$IMG_LOKI" "$IMG_GRAFANA" "$IMG_AGENT"; do
  docker image inspect "$img" >/dev/null 2>&1 || stop_here "imagem ausente no host Docker: $img (não baixo nada)"
done
if [ -n "$(docker ps -a --filter name=aiopsvit- --format '{{.Names}}')" ] \
  || [ -n "$(docker network ls --filter name=aiopsvit- --format '{{.Name}}')" ]; then
  die "já existem containers/rede aiopsvit-* no host Docker; não mexo, aviso o supervisor"
fi

mkdir -p "$OUT/rascunhos" "$OUT/loki-export"
exec > >(tee -a "$OUT/terminal.log") 2>&1

# ---------------------------------------------------------------- limpeza
cleanup() {
  # Idempotente. Só nomes fixos aiopsvit-*. Sem "rm -f" (= --force): stop e depois rm.
  if ! mkdir "$STATE/cleanup.lock" 2>/dev/null; then
    [ "${1:-}" = "watchdog" ] || return 0
  fi
  say "limpeza: removendo só containers e rede aiopsvit-*"
  for c in $CONTAINERS; do
    if docker container inspect "$c" >/dev/null 2>&1; then
      docker stop -t 10 "$c" >/dev/null 2>&1 || true
      docker rm "$c" >/dev/null 2>&1 || say "aviso: não consegui remover $c"
    fi
  done
  if docker network inspect "$NET" >/dev/null 2>&1; then
    docker network rm "$NET" >/dev/null 2>&1 || say "aviso: não consegui remover $NET"
  fi
  local left
  left="$(docker ps -a --filter name=aiopsvit- --format '{{.Names}}' 2>&1 || true)"
  say "conferência docker ps -a --filter name=aiopsvit-: ${left:-<vazio>}"
  say "túnel: nenhum foi aberto nesta demo"
  release_slot
}

release_slot() {
  [ -n "$SLOT_NUM" ] || return 0
  mkdir "$STATE/released" 2>/dev/null || return 0
  if ssh_m "$CI_SLOT_CMD release --slot $SLOT_NUM --owner $OWNER"; then
    say "vaga $SLOT_NUM liberada (release --owner $OWNER, sem --force)"
  else
    say "aviso: release da vaga $SLOT_NUM falhou; avisar o supervisor (NÃO usar --force)"
  fi
}

on_exit() {
  local rc=$?
  set +e
  if [ -n "$WATCHDOG_PID" ]; then
    pkill -P "$WATCHDOG_PID" 2>/dev/null   # o sleep do watchdog
    kill "$WATCHDOG_PID" 2>/dev/null
  fi
  cleanup
  say "fim (rc=$rc). Limitação: $LIMIT_LINE"
  rm -rf "$STATE"
}
trap on_exit EXIT
trap 'say "sinal recebido; encerrando"; exit 143' TERM INT HUP

# ---------------------------------------------------------------- vaga
say "AIOPS-VIT demo, SHA $SHA. Limitação: $LIMIT_LINE"
say "pedindo vaga no ci-slot.sh (owner=$OWNER, slot any, espera até ${ACQUIRE_WAIT_S}s)"
ACQ="$(ssh_m "$CI_SLOT_CMD acquire --owner $OWNER --project $PROJECT --slot any --wait $ACQUIRE_WAIT_S")" \
  || die "não consegui a vaga (ocupada ou recurso); nada foi criado"
SLOT_NUM="$(printf '%s\n' "$ACQ" | sed -n 's/^export CI_SLOT="\([12]\)"$/\1/p')"
[ -n "$SLOT_NUM" ] || die "acquire não devolveu CI_SLOT"
say "vaga $SLOT_NUM adquirida; teto rígido de ${CAP_S}s a partir de agora"

# ---------------------------------------------------------------- watchdog (o host não tem timeout)
(
  trap - EXIT TERM INT HUP
  sleep "$CAP_S"
  say "WATCHDOG: teto de ${CAP_S}s estourado; matando a demo"
  kill -TERM "$MAIN_PID" 2>/dev/null || exit 0
  sleep 45
  if kill -0 "$MAIN_PID" 2>/dev/null; then
    kill -KILL "$MAIN_PID" 2>/dev/null
    cleanup watchdog
  fi
) &
WATCHDOG_PID=$!

# ---------------------------------------------------------------- staging local (arquivos entram por docker cp)
STG="$STATE/stage"
mkdir -p "$STG/aiops-deps" "$STG/aiops-drafts" "$STG/toy" "$STG/grafana"
for p in $PKGS; do
  (cd "$VENV_SP" && tar -cf - --exclude '__pycache__' "$p") | tar -xf - -C "$STG/aiops-deps"
done
cp teste-loop/aiops-108/toy/toy_service.py "$STG/toy/toy_service.py"
cp -R "$DEMO/grafana/provisioning" "$STG/grafana/provisioning"
{
  echo "sha=$SHA"
  for img in "$IMG_LOKI" "$IMG_GRAFANA" "$IMG_AGENT"; do
    echo "image $img $(docker image inspect "$img" --format '{{.Id}}')"
  done
  (cd "$VENV_SP" && ls -d *.dist-info | grep -E "^($(echo "$PKGS" | tr ' ' '|'))-" | sed 's/^/pkg /') || true
  echo "toy_sha256 $(shasum -a 256 teste-loop/aiops-108/toy/toy_service.py | cut -d' ' -f1)"
} >"$OUT/meta.txt"

# ---------------------------------------------------------------- containers
docker network create "$NET" >/dev/null
ev "rede $NET criada"

docker run -d --pull never --name "$C_LOKI" --network "$NET" --memory 512m "$IMG_LOKI" >/dev/null
ev "$C_LOKI no ar"

AGENT_PY='import uvicorn, run_webhook_server as s
from core.logging import configure_logging
configure_logging("INFO")
uvicorn.run(s.create_webhook_app(), host="0.0.0.0", port=47890, log_level="info")'
docker create --pull never --name "$C_AGENT" --network "$NET" --memory 1g \
  --entrypoint python3 \
  -e PYTHONPATH=/aiops-deps:/aiops:/aiops/infra \
  -e AIOPS_LOKI_URL="http://$C_LOKI:3100" \
  -e GRAFANA_WEBHOOK_TOKEN=test-grafana-token-local \
  -e AIOPS_DRAFT_DIR=/aiops-drafts \
  -e AIOPS_WEBHOOK_SLACK_REAL=0 \
  "$IMG_AGENT" -c "$AGENT_PY" >/dev/null
git archive --format=tar --prefix=aiops/ HEAD | docker cp - "$C_AGENT:/"
tar -C "$STG" -cf - aiops-deps aiops-drafts | docker cp - "$C_AGENT:/"
docker start "$C_AGENT" >/dev/null
ev "$C_AGENT no ar (código do SHA $SHA via git archive; 6 pacotes puros em /aiops-deps; --no-llm)"

docker create --pull never --name "$C_GRAFANA" --network "$NET" --memory 512m "$IMG_GRAFANA" >/dev/null
docker cp "$STG/grafana/provisioning/." "$C_GRAFANA:/etc/grafana/provisioning/"
docker start "$C_GRAFANA" >/dev/null
ev "$C_GRAFANA no ar (regra LogQL do AIOPS-108 r1)"

# Espera por HTTP, de dentro do agente (nenhuma porta publicada).
wait_http() {  # nome url segundos
  local name="$1" url="$2" max="$3" i=0
  while [ "$i" -lt "$max" ]; do
    if docker exec "$C_AGENT" python3 -c "import urllib.request,sys; urllib.request.urlopen('$url', timeout=3).read()" >/dev/null 2>&1; then
      ev "$name pronto"
      return 0
    fi
    sleep 3; i=$((i + 3))
  done
  die "$name não ficou pronto em ${max}s"
}
wait_http "agente (/health)" "http://127.0.0.1:47890/health" 120
wait_http "Loki (/ready)" "http://$C_LOKI:3100/ready" 120
wait_http "Grafana (/api/health)" "http://$C_GRAFANA:3000/api/health" 120

docker create --pull never --name "$C_TOY" --network "$NET" --memory 256m \
  --entrypoint python3 \
  -e BUG=r1 -e LOKI_URL="http://$C_LOKI:3100" -e DURATION_S="$TOY_DURATION_S" \
  "$IMG_AGENT" /toy/toy_service.py >/dev/null
tar -C "$STG" -cf - toy | docker cp - "$C_TOY:/"
docker start "$C_TOY" >/dev/null
ev "toy-orders (bug r1 do AIOPS-108: conexão não devolvida ao pool no erro de validação) começou a mandar logs ao Loki"

# ---------------------------------------------------------------- espera o rascunho
i=0
while [ "$i" -lt "$WAIT_DRAFT_S" ]; do
  # sem "| grep -q": com pipefail o SIGPIPE do produtor daria falso negativo
  docker logs "$C_AGENT" >"$STATE/agent.poll" 2>&1 || true
  if grep -q 'pipeline.card_draft_written' "$STATE/agent.poll"; then
    break
  fi
  sleep 3; i=$((i + 3))
done
docker logs "$C_AGENT" >"$OUT/agent-server.log" 2>&1 || true
grep -q 'pipeline.card_draft_written' "$OUT/agent-server.log" \
  || die "nenhum rascunho em ${WAIT_DRAFT_S}s (alerta não chegou?); ver agent-server.log"

# Horários do agente (UTC, do log JSON): alerta recebido, telemetria, diagnóstico, rascunho.
for e in webhook.accepted pipeline.telemetry_fixture pipeline.executed pipeline.card_draft_written; do
  grep "\"event\": \"$e\"" "$OUT/agent-server.log" | head -1 \
    | python3 -c 'import json,sys
for l in sys.stdin:
    d=json.loads(l); keep={k:d[k] for k in ("timestamp","event","alert_title","service","telemetry_source","root_cause","path") if k in d}
    print(json.dumps(keep, ensure_ascii=False))' >>"$OUT/eventos.txt" || true
done
ev "rascunho de card escrito pelo agente"

# ---------------------------------------------------------------- toy para, export bruto do Loki, rascunho
docker stop -t 5 "$C_TOY" >/dev/null 2>&1 || true
sleep 3
EXPORT_PY='import json,sys,time,urllib.parse,urllib.request
q="{service=\"toy-orders\",round=\"r1\"}"
end=time.time_ns(); start=end-3600*10**9
u="http://aiopsvit-loki:3100/loki/api/v1/query_range?"+urllib.parse.urlencode({"query":q,"start":start,"end":end,"limit":5000,"direction":"forward"})
d=json.load(urllib.request.urlopen(u,timeout=30))
rows=sorted(((v[0],r["stream"],v[1]) for r in d["data"]["result"] for v in r["values"]),key=lambda x:int(x[0]))
for t,s,l in rows: print(json.dumps({"ts":t,"stream":s,"line":l}))
lv={}
for _,s,_ in rows: lv[s.get("level")]=lv.get(s.get("level"),0)+1
err=[int(t) for t,s,_ in rows if s.get("level")=="ERROR"]
fmt=lambda n: time.strftime("%Y-%m-%dT%H:%M:%SZ",time.gmtime(n/1e9))
print("export: %d linhas %s; 1a linha %s; 1o ERROR %s; limite 5000 atingido=%s"%(len(rows),lv,fmt(int(rows[0][0])) if rows else "-",fmt(err[0]) if err else "-",len(rows)>=5000),file=sys.stderr)'
docker exec "$C_AGENT" python3 -c "$EXPORT_PY" >"$OUT/loki-export/r1.jsonl" 2>"$STATE/export.err" \
  || { cat "$STATE/export.err"; die "export do Loki falhou"; }
cat "$STATE/export.err" | tee -a "$OUT/eventos.txt"
ev "export bruto do Loki salvo em $OUT/loki-export/r1.jsonl"

docker cp "$C_AGENT:/aiops-drafts/." "$OUT/rascunhos/"
DRAFT="$(ls "$OUT/rascunhos/"*.md | head -1)"
say "----- rascunho de card gerado ($DRAFT) -----"
cat "$DRAFT"
say "----- fim do rascunho -----"
say "Limitação: $LIMIT_LINE"
ev "demo concluída; limpeza a seguir (trap)"
