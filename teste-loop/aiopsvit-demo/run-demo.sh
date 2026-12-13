#!/bin/bash
# AIOPS-VIT — FASE 2: demo curta com Loki local (um bug só, família conhecida).
#
# Roteiro: serviço de brinquedo do r1 do AIOPS-108 (pool exhaustion) → Loki →
# regra LogQL do Grafana → webhook do aiops-agent → logs do Loki → diagnóstico
# --no-llm → rascunho de card. Reaproveita teste-loop/aiops-108 (toy, regra,
# contact point) e o desenho de launcher/pacotes do 111/113.
#
# Roda na máquina de orquestração; os containers sobem num host Docker remoto via
# contexto docker. Nada é publicado em porta; nenhum túnel é aberto.
#
# Uso (sem argumentos; tudo por variável de ambiente obrigatória, sem padrão pessoal):
#   AIOPSVIT_DOCKER_CONTEXT=<contexto docker> AIOPSVIT_SSH_HOST=<host ssh> \
#   AIOPSVIT_VENV_SP=<site-packages com os 6 pacotes puros> \
#   AIOPSVIT_CI_SLOT_CMD=<caminho do gestor de vagas no host remoto> \
#   AIOPSVIT_CI_SLOT_BASE=<pasta das travas do gestor de vagas no host remoto> \
#   AIOPSVIT_OTHER_LABS_PREFIX=<prefixo dos containers de outros labs, para o filtro> \
#     bash teste-loop/aiopsvit-demo/run-demo.sh
#
# Vaga (P1-1/P1-2): um ssh "holder" em segundo plano faz o acquire do lado remoto
# com --pid do próprio holder, arma o release no trap e fica lendo o stdin, que é
# um FIFO mantido aberto por este script. Fechar o FIFO (ou este script morrer,
# ou o ssh cair) = EOF no remoto = release. Ctrl-C durante o --wait também mata o
# acquire remoto. Release explícito (só se a vaga ainda for do holder) é reserva.
#
# Regras: só imagens já presentes (--pull never), --memory em todos, nomes
# aiopsvit-*, rede aiopsvit-net (--internal), teto rígido de 900 s por watchdog,
# limpeza sempre (só aiopsvit-*), nunca --force. Slack em dry-run, Jira não chamado.
# Desvio aprovado (13/12 07:23): o toy roda na hybrid-rag-service-api:latest
# (Python 3.11), porque a python:3.12-slim não existe mais no host Docker.

set -euo pipefail

LIMIT_LINE="família conhecida; com bug novo a heurística erra (ver README)"
OWNER="aiops-vit"
PROJECT="aiops-agent"
CAP_S=900
CAP_GRACE_S=90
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
: "${AIOPSVIT_VENV_SP:?defina AIOPSVIT_VENV_SP (site-packages com os 6 pacotes puros)}"
: "${AIOPSVIT_CI_SLOT_CMD:?defina AIOPSVIT_CI_SLOT_CMD (gestor de vagas no host remoto)}"
: "${AIOPSVIT_CI_SLOT_BASE:?defina AIOPSVIT_CI_SLOT_BASE (pasta das travas do gestor de vagas)}"
: "${AIOPSVIT_OTHER_LABS_PREFIX:?defina AIOPSVIT_OTHER_LABS_PREFIX (containers de outros labs)}"
CI_SLOT_CMD="$AIOPSVIT_CI_SLOT_CMD"
CI_SLOT_BASE_R="$AIOPSVIT_CI_SLOT_BASE"
OTHER_LABS="$AIOPSVIT_OTHER_LABS_PREFIX"
HOMES_DIR="$(dirname "$HOME")"   # diretório-pai das homes locais (filtro e grep)
VENV_SP="$AIOPSVIT_VENV_SP"
export DOCKER_CONTEXT="$AIOPSVIT_DOCKER_CONTEXT"

REPO="$(git rev-parse --show-toplevel)"
cd "$REPO"
DEMO="teste-loop/aiopsvit-demo"
SHA="$(git rev-parse --short=7 HEAD)"

OUT="$DEMO/gravacao"
STATE="$(mktemp -d "${TMPDIR:-/tmp}/aiopsvit.XXXXXX")"
trap 'rm -rf "$STATE"' EXIT   # até o on_exit ser armado (preflight)
MAIN_PID=$$
SLOT_NUM=""
HOLDER_PID=""
REMOTE_HOLDER_PID=""
WATCHDOG_PID=""

ts() { date '+%Y-%m-%d %H:%M:%S %z'; }
say() { printf '[%s] %s\n' "$(ts)" "$*"; }
ev() { printf '%s | %s\n' "$(ts)" "$*" >>"$OUT/eventos.txt"; say "EVENTO: $*"; }
die() { say "ERRO: $*"; exit 1; }
stop_here() { say "PARE: $*"; exit 2; }   # falta imagem/pacote/ferramenta: decisão do dono do projeto

# P1-4: toda saída de ssh vai para $STATE (nunca para a gravação).
ssh_m() { ssh -o BatchMode=yes -o ConnectTimeout=15 -o ServerAliveInterval=30 "$AIOPSVIT_SSH_HOST" "$@"; }

# ---------------------------------------------------------------- preflight
# (nada é criado antes daqui; sem trap de limpeza armado ainda)
for t in git docker ssh tar python3 mktemp mkfifo base64 pkill awk; do
  command -v "$t" >/dev/null 2>&1 || stop_here "ferramenta ausente no orquestrador: $t"
done
tar --no-xattrs --no-mac-metadata -cf /dev/null /dev/null 2>/dev/null \
  || stop_here "o tar local não aceita --no-xattrs/--no-mac-metadata (precisa do bsdtar)"
[ -z "$(git status --porcelain)" ] || die "worktree com mudanças; a demo roda num SHA commitado"
[ -d "$OUT" ] && die "$OUT já existe; a demo roda UMA vez (apague só se o supervisor mandar)"
for p in $PKGS; do
  [ -d "$VENV_SP/$p" ] || stop_here "pacote puro ausente: $p"
  if [ -n "$(find "$VENV_SP/$p" -name '*.so')" ]; then
    stop_here "o pacote $p tem .so; não é puro"
  fi
done
docker context inspect "$DOCKER_CONTEXT" >/dev/null 2>&1 || stop_here "contexto docker inexistente"
DOCKER_ENDPOINT="$(docker context inspect "$DOCKER_CONTEXT" --format '{{.Endpoints.docker.Host}}' 2>/dev/null || true)"
for img in "$IMG_LOKI" "$IMG_GRAFANA" "$IMG_AGENT"; do
  docker image inspect "$img" >/dev/null 2>&1 || stop_here "imagem ausente no host Docker: $img (não baixo nada)"
done
if [ -n "$(docker ps -a --filter name=aiopsvit- --format '{{.Names}}')" ] \
  || [ -n "$(docker network ls --filter name=aiopsvit- --format '{{.Name}}')" ]; then
  die "já existem containers/rede aiopsvit-* no host Docker; não mexo, aviso o supervisor"
fi

# ---------------------------------------------------------------- gravação com filtro (P1-4)
# Tudo que vai para a tela e para terminal.log passa por um filtro que troca host,
# contexto, endpoint, usuário, HOME, diretório das homes, /private, /var/folders e
# containers de outros labs. Prefixos vêm por argv (sem literal no script).
SCRUB_PY='import re,sys
homes,labs=sys.argv[1],sys.argv[2]
lits=sorted({x for x in sys.argv[3:] if len(x)>=3},key=len,reverse=True)
pats=[(re.compile(r"ssh://\S+"),"ssh://<host>"),(re.compile(r"/private/\S*"),"<tmp>"),
      (re.compile(r"/var/folders/\S*"),"<tmp>")]
for pre,rep in ((homes,"<home>"),(labs,"<outro-lab>")):
    if len(pre)>=3: pats.append((re.compile(re.escape(pre)+(r"/[^/\s]+" if pre==homes else r"\S*")),rep))
for line in sys.stdin:
    for l in lits: line=line.replace(l,"<redigido>")
    for p,r in pats: line=p.sub(r,line)
    sys.stdout.write(line); sys.stdout.flush()'
# Nome e usuário do host remoto: só para o filtro e o grep (saída em $STATE, nunca impressa).
ssh_m 'hostname; hostname -s; id -un; printf "%s\n" "$HOME"; dirname "$HOME"' >"$STATE/remote-id.txt" 2>"$STATE/remote-id.err" \
  || stop_here "ssh ao host remoto falhou no preflight"
REMOTE_IDS=()
while IFS= read -r l; do REMOTE_IDS+=("$l"); done <"$STATE/remote-id.txt"
LEAK_LITS=("$HOME" "$AIOPSVIT_SSH_HOST" "$DOCKER_CONTEXT" "${DOCKER_ENDPOINT#ssh://}" "$(hostname)" "$(hostname -s)" "${USER:-}" "${REMOTE_IDS[@]}")
mkdir -p "$OUT/rascunhos" "$OUT/loki-export"
exec > >(python3 -u -c "$SCRUB_PY" "$HOMES_DIR" "$OTHER_LABS" "${LEAK_LITS[@]}" | tee -a "$OUT/terminal.log") 2>&1

leak_check() {
  # grep por host, usuário, diretório das homes, /private e outros labs na gravação.
  # Imprime só o nº do padrão e o arquivo, nunca o padrão (para não vazar no log).
  local i=0 hits=0 pat
  for pat in "${LEAK_LITS[@]}" "$HOMES_DIR/" "/private/" "$OTHER_LABS"; do
    i=$((i + 1))
    [ "${#pat}" -ge 3 ] || continue
    if grep -rlF -- "$pat" "$OUT" >"$STATE/leak.txt" 2>/dev/null; then
      hits=1
      say "VAZAMENTO: padrão nº $i em: $(tr '\n' ' ' <"$STATE/leak.txt")"
    fi
  done
  if [ "$hits" -eq 0 ]; then
    say "checagem de vazamento: limpa (host, contexto, usuário, homes, /private, outros labs)"
  else
    : >"$OUT/VAZAMENTO-NAO-COMMITAR"
    say "gravação com vazamento: NÃO commitar (marcador VAZAMENTO-NAO-COMMITAR criado)"
  fi
}

# ---------------------------------------------------------------- holder remoto da vaga (P1-1/P1-2)
# Roda do lado remoto via "bash -c" (entregue em base64, sem problema de aspas).
# Saída para o orquestrador: só HOLDER_PID=, SLOT=, RELEASED=, ACQUIRE_FAILED=,
# PARSE_FAILED, RELEASE_FAILED=. A saída do gestor de vagas fica num tmp remoto.
# read -d '' em vez de $(cat <<...): o bash 3.2 analisa mal parênteses de heredoc dentro de $(...)
IFS= read -r -d '' HOLDER_SH <<'HOLDER' || true
set -u
CI="$1"; OWNER="$2"; PROJECT="$3"; WAIT="$4"; BASE="$5"
case "$CI" in "~/"*) CI="$HOME/${CI#\~/}" ;; esac
[ -n "$BASE" ] || { echo "ACQUIRE_FAILED=base"; exit 2; }
ME=$$
SLOT=""; APID=""; WPID=""
TMPD="$(mktemp -d /tmp/aiopsvit-holder.XXXXXX)"
exec 3<&0 </dev/null
echo "HOLDER_PID=$ME"
slot_of_me() {   # vaga cujo owner.json tem pid = este holder (reserva se o parse falhar)
  local n d
  for n in 1 2; do
    if [ "$n" = 1 ]; then d="$BASE/ci-wt.lock"; else d="$BASE/ci-wt.slot2"; fi
    if grep -Eq "\"pid\": *${ME}([,}[:space:]]|$)" "$d/owner.json" 2>/dev/null; then echo "$n"; return 0; fi
  done
  return 1
}
release_mine() {
  local s="$SLOT"
  [ -n "$s" ] || s="$(slot_of_me)" || s=""
  if [ -z "$s" ]; then echo "RELEASED=none"; return 0; fi
  if "$CI" release --slot "$s" --owner "$OWNER" >"$TMPD/rel.out" 2>&1; then
    echo "RELEASED=$s"
  else
    echo "RELEASE_FAILED=$s"
  fi
}
on_exit() {
  trap '' HUP TERM INT
  if [ -n "$APID" ]; then
    pkill -TERM -P "$APID" 2>/dev/null   # primeiro os filhos do acquire (sleep do --wait)
    kill -TERM "$APID" 2>/dev/null
    wait "$APID" 2>/dev/null
  fi
  if [ -n "$WPID" ]; then kill "$WPID" 2>/dev/null; fi
  release_mine
  rm -rf "$TMPD"
}
trap on_exit EXIT
trap 'exit 129' HUP
trap 'exit 143' TERM
trap 'exit 130' INT
# Vigia do stdin: EOF (FIFO fechado, orquestrador morto ou ssh caído) encerra o holder.
( cat <&3 >/dev/null; kill -TERM "$ME" 2>/dev/null ) &
WPID=$!
exec 3<&-
"$CI" acquire --owner "$OWNER" --project "$PROJECT" --slot any --wait "$WAIT" --pid "$ME" \
  >"$TMPD/acq.out" 2>"$TMPD/acq.err" </dev/null &
APID=$!
wait "$APID"; rc=$?
APID=""
if [ "$rc" -ne 0 ]; then echo "ACQUIRE_FAILED=$rc"; exit 3; fi
# Formato real: export CI_SLOT="1". Aceita também sem export, sem aspas ou com aspas simples.
SLOT="$(sed -n -E "s/^[[:space:]]*(export[[:space:]]+)?CI_SLOT=[\"']?([0-9]+)[\"']?[[:space:]]*;?[[:space:]]*\$/\2/p" "$TMPD/acq.out" | head -1)"
case "$SLOT" in
  1|2) ;;
  *) SLOT=""; echo "PARSE_FAILED"; exit 4 ;;   # on_exit libera pela busca por pid
esac
echo "SLOT=$SLOT"
wait "$WPID"   # segura a vaga até o stdin fechar
HOLDER

warn_parse_failed() {   # uma vez só, visível na gravação
  if grep -q '^PARSE_FAILED' "$STATE/holder.out" 2>/dev/null && mkdir "$STATE/parse.warned" 2>/dev/null; then
    say "AVISO: o holder não entendeu a saída do acquire (PARSE_FAILED); liberou a vaga pela busca do pid no owner.json"
    printf '%s | %s\n' "$(ts)" "AVISO: PARSE_FAILED no acquire" >>"$OUT/eventos.txt"
  fi
}

holder_field() {  # chave → primeiro valor em holder.out
  awk -F= -v k="$1" '$1==k {print $2; exit}' "$STATE/holder.out" 2>/dev/null
}

start_holder() {
  local b64
  b64="$(printf '%s' "$HOLDER_SH" | base64 | tr -d '\n')"
  mkfifo "$STATE/holder.fifo"
  # shellcheck disable=SC2029  # expansão local intencional; ~ expande no remoto
  ssh -o BatchMode=yes -o ConnectTimeout=15 -o ServerAliveInterval=30 -o ServerAliveCountMax=4 \
    "$AIOPSVIT_SSH_HOST" \
    "bash -c \"\$(printf %s $b64 | base64 -D)\" aiopsvit-holder $CI_SLOT_CMD $OWNER $PROJECT $ACQUIRE_WAIT_S $CI_SLOT_BASE_R" \
    <"$STATE/holder.fifo" >"$STATE/holder.out" 2>"$STATE/holder.err" &
  HOLDER_PID=$!
  exec 7>"$STATE/holder.fifo"   # mantém o stdin do holder aberto
}

stop_holder() {
  [ -n "$HOLDER_PID" ] || return 0
  mkdir "$STATE/holder.stopped" 2>/dev/null || return 0
  exec 7>&- 2>/dev/null || true   # EOF no remoto → release pelo trap do holder
  local i=0
  while kill -0 "$HOLDER_PID" 2>/dev/null && [ "$i" -lt 30 ]; do sleep 1; i=$((i + 1)); done
  if kill -0 "$HOLDER_PID" 2>/dev/null; then kill -TERM "$HOLDER_PID" 2>/dev/null || true; fi
  wait "$HOLDER_PID" 2>/dev/null || true
  REMOTE_HOLDER_PID="$(holder_field HOLDER_PID)"
  warn_parse_failed
  local rel
  rel="$(holder_field RELEASED)"
  case "$rel" in
    1|2)
      say "vaga liberada pelo holder (RELEASED=$rel)"
      return 0 ;;
    none)
      say "holder não achou vaga sua para liberar (RELEASED=none)" ;;
    "")
      say "holder saiu sem confirmar o release" ;;
  esac
  if grep -q '^RELEASE_FAILED=' "$STATE/holder.out" 2>/dev/null; then
    say "aviso: o release do holder falhou (RELEASE_FAILED); tento a reserva"
  fi
  [ -n "$SLOT_NUM" ] || { say "holder sem confirmação e sem vaga conhecida; nada a liberar"; return 0; }
  # Reserva: release explícito, só se a vaga ainda tiver o pid do holder (nunca --force).
  local d
  if [ "$SLOT_NUM" = 1 ]; then d="ci-wt.lock"; else d="ci-wt.slot2"; fi
  if [ -n "$REMOTE_HOLDER_PID" ] && ssh_m "f=$CI_SLOT_BASE_R/$d/owner.json; if grep -Eq '\"pid\": *${REMOTE_HOLDER_PID}([,}[:space:]]|\$)' \"\$f\" 2>/dev/null; then $CI_SLOT_CMD release --slot $SLOT_NUM --owner $OWNER && echo RESERVA_OK; else echo NAO_E_NOSSA; fi" \
    >"$STATE/release.out" 2>&1; then
    if grep -q RESERVA_OK "$STATE/release.out"; then
      say "vaga $SLOT_NUM liberada pelo release de reserva (sem --force)"
    else
      say "vaga $SLOT_NUM já não é do holder; nada liberado"
    fi
  else
    say "aviso: release de reserva da vaga $SLOT_NUM falhou; avisar o supervisor (NÃO usar --force)"
  fi
}

# ---------------------------------------------------------------- limpeza
cleanup() {
  # Idempotente. Só nomes fixos aiopsvit-*. Sem "rm -f" (= --force): stop e depois rm.
  # O watchdog entra mesmo com o lock tomado (main morto no meio da limpeza).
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
  left="$(docker ps -a --filter name=aiopsvit- --format '{{.Names}}' 2>/dev/null || echo '?')"
  say "conferência docker ps -a --filter name=aiopsvit-: ${left:-<vazio>}"
  say "túnel: nenhum foi aberto nesta demo"
  stop_holder
  : >"$STATE/cleanup.done"
}

on_exit() {
  local rc=$?
  trap '' TERM INT HUP          # P1-3: a limpeza não pode ser interrompida por sinal
  set +e
  cleanup
  if [ -n "$WATCHDOG_PID" ]; then  # só DEPOIS da limpeza (cleanup.done já existe)
    kill -TERM "$WATCHDOG_PID" 2>/dev/null
    pkill -P "$WATCHDOG_PID" 2>/dev/null   # o sleep do watchdog
    wait "$WATCHDOG_PID" 2>/dev/null
  fi
  [ -e "$STATE/watchdog.fired" ] && say "teto de ${CAP_S}s foi estourado; a demo foi interrompida pelo watchdog"
  leak_check
  say "fim (rc=$rc). Limitação: $LIMIT_LINE"
  rm -rf "$STATE"
}
trap on_exit EXIT
trap 'say "sinal recebido; encerrando"; exit 143' TERM INT HUP

# ---------------------------------------------------------------- vaga
say "AIOPS-VIT demo, SHA $SHA. Limitação: $LIMIT_LINE"
say "pedindo vaga no gestor de vagas (owner=$OWNER, slot any, espera até ${ACQUIRE_WAIT_S}s)"
start_holder
deadline=$(( $(date +%s) + ACQUIRE_WAIT_S + 60 ))
while :; do
  SLOT_NUM="$(holder_field SLOT)"
  case "$SLOT_NUM" in 1|2) break ;; *) SLOT_NUM="" ;; esac
  if [ -n "$(holder_field ACQUIRE_FAILED)" ] || grep -q '^PARSE_FAILED' "$STATE/holder.out" 2>/dev/null; then
    warn_parse_failed
    die "acquire sem vaga utilizável (o holder liberou o que tivesse); nada foi criado"
  fi
  kill -0 "$HOLDER_PID" 2>/dev/null || die "holder ssh saiu sem vaga; nada foi criado"
  [ "$(date +%s)" -lt "$deadline" ] || die "acquire não respondeu a tempo; nada foi criado"
  sleep 2
done
say "vaga $SLOT_NUM adquirida; teto rígido de ${CAP_S}s a partir de agora"

# ---------------------------------------------------------------- watchdog (o host não tem timeout) (P1-3)
(
  trap - EXIT
  trap '' INT HUP             # Ctrl-C não derruba o teto; o main o mata com TERM depois da limpeza
  trap 'exit 0' TERM
  sleep "$CAP_S" &
  wait $!
  # Se o sleep morreu porque o main já limpou (pkill -P no on_exit), não é estouro.
  [ -e "$STATE/cleanup.done" ] && exit 0
  : >"$STATE/watchdog.fired"
  say "WATCHDOG: teto de ${CAP_S}s estourado; matando a demo"
  kill -TERM "$MAIN_PID" 2>/dev/null || true
  i=0
  while [ ! -e "$STATE/cleanup.done" ] && [ "$i" -lt "$CAP_GRACE_S" ]; do sleep 1; i=$((i + 1)); done
  if [ ! -e "$STATE/cleanup.done" ]; then
    kill -KILL "$MAIN_PID" 2>/dev/null || true
    say "WATCHDOG: limpeza não concluída em ${CAP_GRACE_S}s; limpando eu mesmo"
    cleanup watchdog
  fi
) 7>&- &
WATCHDOG_PID=$!

# ---------------------------------------------------------------- staging local (arquivos entram por docker cp)
# Todo tar que alimenta docker cp vai sem xattrs nem metadados do Mac: o Linux do
# container recusa com.apple.provenance (lsetxattr ... operation not supported).
export COPYFILE_DISABLE=1
tar_c() { tar --no-xattrs --no-mac-metadata -cf - "$@"; }
STG="$STATE/stage"
mkdir -p "$STG/aiops-deps" "$STG/aiops-drafts" "$STG/toy" "$STG/grafana"
for p in $PKGS; do
  (cd "$VENV_SP" && tar_c --exclude '__pycache__' "$p") | tar --no-xattrs --no-mac-metadata -xf - -C "$STG/aiops-deps"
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
SO_STG="$(find "$STG/aiops-deps" -name '*.so')"
[ -z "$SO_STG" ] || stop_here "staging de /aiops-deps tem .so; não copio"
docker network create --internal "$NET" >/dev/null
ev "rede $NET criada (--internal, sem saída externa)"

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
tar_c -C "$STG" aiops-deps aiops-drafts | docker cp - "$C_AGENT:/"
docker start "$C_AGENT" >/dev/null
ev "$C_AGENT no ar (código do SHA $SHA via git archive; 6 pacotes puros em /aiops-deps; --no-llm)"

docker create --pull never --name "$C_GRAFANA" --network "$NET" --memory 512m \
  -e GF_ANALYTICS_REPORTING_ENABLED=false -e GF_ANALYTICS_CHECK_FOR_UPDATES=false \
  "$IMG_GRAFANA" >/dev/null
tar_c -C "$STG/grafana" provisioning | docker cp - "$C_GRAFANA:/etc/grafana/"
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
tar_c -C "$STG" toy | docker cp - "$C_TOY:/"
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
