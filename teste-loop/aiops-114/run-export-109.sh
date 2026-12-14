#!/bin/bash
# AIOPS-114 — job do host Docker: roda de novo os 3 toys do AIOPS-109 com um Loki
# local SÓ para exportar as linhas brutas (r1 deadlock, r2 retry storm, r3 fd leak).
#
# Sem Grafana e sem agente: o instante do alerta é recalculado no replay
# (teste-loop/aiops-114/replay.py, cut_at_alert). Nenhum LLM é chamado aqui.
# Padrão: teste-loop/aiopsvit-demo/run-demo.sh (holder vivo no gestor de vagas,
# watchdog, filtro de gravação, limpeza só do que criou).
#
# Roda na máquina de orquestração; os containers sobem num host Docker remoto via
# contexto docker. Nada é publicado em porta; nenhum túnel é aberto.
#
# Uso (sem argumentos; tudo por variável de ambiente obrigatória, sem padrão pessoal):
#   AIOPS114_DOCKER_CONTEXT=<contexto docker> AIOPS114_SSH_HOST=<host ssh> \
#   AIOPS114_CI_SLOT_CMD=<caminho do gestor de vagas no host remoto> \
#   AIOPS114_CI_SLOT_BASE=<pasta das travas do gestor de vagas no host remoto> \
#   AIOPS114_OTHER_LABS_PREFIX=<prefixo dos containers de outros labs, para o filtro> \
#     bash teste-loop/aiops-114/run-export-109.sh
#
# Regras: só imagens já presentes (--pull never), --memory em todos, nomes
# aiops114-*, rede aiops114-net (--internal), teto rígido de 900 s por watchdog,
# limpeza sempre (só aiops114-*, nunca --force), nunca toca containers de outros
# labs. Toy do 109 sem mudança (sha256 registrado), na hybrid-rag-service-api:latest
# (Python 3.11; desvio já aprovado no AIOPS-VIT: a python:3.12-slim não existe no host).
# r3 com --ulimit nofile=256:256, como no 109.

set -euo pipefail

OWNER="aiops-114"
PROJECT="aiops-agent"
CAP_S=900
CAP_GRACE_S=90
ACQUIRE_WAIT_S=1800

IMG_LOKI="grafana/loki:3.7.11"
IMG_PY="hybrid-rag-service-api:latest"   # toys e exportador (Python 3.11, stdlib)

PFX="aiops114-"
NET="${PFX}net"
C_LOKI="${PFX}loki"
C_EXP="${PFX}exporter"
C_TOYS="${PFX}toy-r1 ${PFX}toy-r2 ${PFX}toy-r3"
CONTAINERS="$C_TOYS $C_EXP $C_LOKI"   # ordem de remoção

TOY_DURATION_S=150     # o alerta do 109 veio em <20 s; o corte do replay é alerta + 15 s
ROUND_GRACE_S=60       # teto extra por toy além da duração
EXPORT_PAGE=5000       # max_entries_limit_per_query padrão do Loki; paginado

: "${AIOPS114_DOCKER_CONTEXT:?defina AIOPS114_DOCKER_CONTEXT}"
: "${AIOPS114_SSH_HOST:?defina AIOPS114_SSH_HOST}"
: "${AIOPS114_CI_SLOT_CMD:?defina AIOPS114_CI_SLOT_CMD (gestor de vagas no host remoto)}"
: "${AIOPS114_CI_SLOT_BASE:?defina AIOPS114_CI_SLOT_BASE (pasta das travas do gestor de vagas)}"
: "${AIOPS114_OTHER_LABS_PREFIX:?defina AIOPS114_OTHER_LABS_PREFIX (containers de outros labs)}"
CI_SLOT_CMD="$AIOPS114_CI_SLOT_CMD"
CI_SLOT_BASE_R="$AIOPS114_CI_SLOT_BASE"
OTHER_LABS="$AIOPS114_OTHER_LABS_PREFIX"
HOMES_DIR="$(dirname "$HOME")"
export DOCKER_CONTEXT="$AIOPS114_DOCKER_CONTEXT"

case "$OTHER_LABS" in "$PFX"*) echo "ERRO: prefixo de outros labs colide com $PFX" >&2; exit 1 ;; esac
case "$PFX" in "$OTHER_LABS"*) echo "ERRO: $PFX está dentro do prefixo de outros labs" >&2; exit 1 ;; esac

REPO="$(git rev-parse --show-toplevel)"
cd "$REPO"
CARD="teste-loop/aiops-114"
TOY_SRC="teste-loop/aiops-109/toy/toy_service.py"
SHA="$(git rev-parse --short=7 HEAD)"

OUT="$CARD/loki-export-109"
STATE="$(mktemp -d "${TMPDIR:-/tmp}/aiops114.XXXXXX")"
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
stop_here() { say "PARE: $*"; exit 2; }

ssh_m() { ssh -o BatchMode=yes -o ConnectTimeout=15 -o ServerAliveInterval=30 "$AIOPS114_SSH_HOST" "$@"; }

# ---------------------------------------------------------------- preflight
# (nada é criado antes daqui; sem trap de limpeza armado ainda)
for t in git docker ssh tar python3 mktemp mkfifo base64 pkill awk shasum; do
  command -v "$t" >/dev/null 2>&1 || stop_here "ferramenta ausente no orquestrador: $t"
done
tar --no-xattrs --no-mac-metadata -cf /dev/null /dev/null 2>/dev/null \
  || stop_here "o tar local não aceita --no-xattrs/--no-mac-metadata (precisa do bsdtar)"
[ -z "$(git status --porcelain)" ] || die "worktree com mudanças; o job roda num SHA commitado"
[ -d "$OUT" ] && die "$OUT já existe; o export roda UMA vez (apague só se o supervisor mandar)"
[ -f "$TOY_SRC" ] || die "toy do 109 ausente: $TOY_SRC"
docker context inspect "$DOCKER_CONTEXT" >/dev/null 2>&1 || stop_here "contexto docker inexistente"
DOCKER_ENDPOINT="$(docker context inspect "$DOCKER_CONTEXT" --format '{{.Endpoints.docker.Host}}' 2>/dev/null || true)"
for img in "$IMG_LOKI" "$IMG_PY"; do
  docker image inspect "$img" >/dev/null 2>&1 || stop_here "imagem ausente no host Docker: $img (não baixo nada)"
done
if [ -n "$(docker ps -a --filter "name=$PFX" --format '{{.Names}}')" ] \
  || [ -n "$(docker network ls --filter "name=$PFX" --format '{{.Name}}')" ]; then
  die "já existem containers/rede $PFX* no host Docker; não mexo, aviso o supervisor"
fi

# ---------------------------------------------------------------- gravação com filtro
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
ssh_m 'hostname; hostname -s; id -un; printf "%s\n" "$HOME"; dirname "$HOME"' >"$STATE/remote-id.txt" 2>"$STATE/remote-id.err" \
  || stop_here "ssh ao host remoto falhou no preflight"
REMOTE_IDS=()
while IFS= read -r l; do REMOTE_IDS+=("$l"); done <"$STATE/remote-id.txt"
LEAK_LITS=("$HOME" "$AIOPS114_SSH_HOST" "$DOCKER_CONTEXT" "${DOCKER_ENDPOINT#ssh://}" "$(hostname)" "$(hostname -s)" "${USER:-}" "${REMOTE_IDS[@]}")
mkdir -p "$OUT"
exec > >(python3 -u -c "$SCRUB_PY" "$HOMES_DIR" "$OTHER_LABS" "${LEAK_LITS[@]}" | tee -a "$OUT/terminal.log") 2>&1

leak_check() {
  # Imprime só o nº do padrão e o arquivo, nunca o padrão.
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

# ---------------------------------------------------------------- holder remoto da vaga
# Mesmo holder do run-demo.sh (AIOPS-VIT P1-1/P1-2): acquire com --pid do holder,
# release no trap, segura a vaga enquanto o stdin (FIFO local) estiver aberto.
IFS= read -r -d '' HOLDER_SH <<'HOLDER' || true
set -u
CI="$1"; OWNER="$2"; PROJECT="$3"; WAIT="$4"; BASE="$5"
case "$CI" in "~/"*) CI="$HOME/${CI#\~/}" ;; esac
[ -n "$BASE" ] || { echo "ACQUIRE_FAILED=base"; exit 2; }
ME=$$
SLOT=""; APID=""; WPID=""
TMPD="$(mktemp -d /tmp/aiops114-holder.XXXXXX)"
exec 3<&0 </dev/null
echo "HOLDER_PID=$ME"
slot_of_me() {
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
    pkill -TERM -P "$APID" 2>/dev/null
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
( cat <&3 >/dev/null; kill -TERM "$ME" 2>/dev/null ) &
WPID=$!
exec 3<&-
"$CI" acquire --owner "$OWNER" --project "$PROJECT" --slot any --wait "$WAIT" --pid "$ME" \
  >"$TMPD/acq.out" 2>"$TMPD/acq.err" </dev/null &
APID=$!
wait "$APID"; rc=$?
APID=""
if [ "$rc" -ne 0 ]; then echo "ACQUIRE_FAILED=$rc"; exit 3; fi
SLOT="$(sed -n -E "s/^[[:space:]]*(export[[:space:]]+)?CI_SLOT=[\"']?([0-9]+)[\"']?[[:space:]]*;?[[:space:]]*\$/\2/p" "$TMPD/acq.out" | head -1)"
case "$SLOT" in
  1|2) ;;
  *) SLOT=""; echo "PARSE_FAILED"; exit 4 ;;
esac
echo "SLOT=$SLOT"
wait "$WPID"
HOLDER

warn_parse_failed() {
  if grep -q '^PARSE_FAILED' "$STATE/holder.out" 2>/dev/null && mkdir "$STATE/parse.warned" 2>/dev/null; then
    say "AVISO: o holder não entendeu a saída do acquire (PARSE_FAILED); liberou a vaga pela busca do pid no owner.json"
    printf '%s | %s\n' "$(ts)" "AVISO: PARSE_FAILED no acquire" >>"$OUT/eventos.txt"
  fi
}

holder_field() {
  awk -F= -v k="$1" '$1==k {print $2; exit}' "$STATE/holder.out" 2>/dev/null
}

start_holder() {
  local b64
  b64="$(printf '%s' "$HOLDER_SH" | base64 | tr -d '\n')"
  mkfifo "$STATE/holder.fifo"
  # shellcheck disable=SC2029  # expansão local intencional; ~ expande no remoto
  ssh -o BatchMode=yes -o ConnectTimeout=15 -o ServerAliveInterval=30 -o ServerAliveCountMax=4 \
    "$AIOPS114_SSH_HOST" \
    "bash -c \"\$(printf %s $b64 | base64 -D)\" aiops114-holder $CI_SLOT_CMD $OWNER $PROJECT $ACQUIRE_WAIT_S $CI_SLOT_BASE_R" \
    <"$STATE/holder.fifo" >"$STATE/holder.out" 2>"$STATE/holder.err" &
  HOLDER_PID=$!
  exec 7>"$STATE/holder.fifo"
}

stop_holder() {
  [ -n "$HOLDER_PID" ] || return 0
  mkdir "$STATE/holder.stopped" 2>/dev/null || return 0
  exec 7>&- 2>/dev/null || true
  local i=0
  while kill -0 "$HOLDER_PID" 2>/dev/null && [ "$i" -lt 30 ]; do sleep 1; i=$((i + 1)); done
  if kill -0 "$HOLDER_PID" 2>/dev/null; then kill -TERM "$HOLDER_PID" 2>/dev/null || true; fi
  wait "$HOLDER_PID" 2>/dev/null || true
  REMOTE_HOLDER_PID="$(holder_field HOLDER_PID)"
  warn_parse_failed
  local rel
  rel="$(holder_field RELEASED)"
  case "$rel" in
    1|2) say "vaga liberada pelo holder (RELEASED=$rel)"; return 0 ;;
    none) say "holder não achou vaga sua para liberar (RELEASED=none)" ;;
    "") say "holder saiu sem confirmar o release" ;;
  esac
  if grep -q '^RELEASE_FAILED=' "$STATE/holder.out" 2>/dev/null; then
    say "aviso: o release do holder falhou (RELEASE_FAILED); tento a reserva"
  fi
  [ -n "$SLOT_NUM" ] || { say "holder sem confirmação e sem vaga conhecida; nada a liberar"; return 0; }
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
  # Idempotente. Só nomes fixos aiops114-*. Sem "rm -f": stop e depois rm.
  if ! mkdir "$STATE/cleanup.lock" 2>/dev/null; then
    [ "${1:-}" = "watchdog" ] || return 0
  fi
  say "limpeza: removendo só containers e rede $PFX*"
  for c in $CONTAINERS; do
    case "$c" in "$PFX"*) ;; *) say "recusa: $c fora do prefixo"; continue ;; esac
    if docker container inspect "$c" >/dev/null 2>&1; then
      docker stop -t 10 "$c" >/dev/null 2>&1 || true
      docker rm "$c" >/dev/null 2>&1 || say "aviso: não consegui remover $c"
    fi
  done
  if docker network inspect "$NET" >/dev/null 2>&1; then
    docker network rm "$NET" >/dev/null 2>&1 || say "aviso: não consegui remover $NET"
  fi
  local left
  left="$(docker ps -a --filter "name=$PFX" --format '{{.Names}}' 2>/dev/null || echo '?')"
  say "conferência docker ps -a --filter name=$PFX: ${left:-<vazio>}"
  say "túnel: nenhum foi aberto neste job"
  stop_holder
  : >"$STATE/cleanup.done"
}

on_exit() {
  local rc=$?
  trap '' TERM INT HUP
  set +e
  cleanup
  if [ -n "$WATCHDOG_PID" ]; then
    kill -TERM "$WATCHDOG_PID" 2>/dev/null
    pkill -P "$WATCHDOG_PID" 2>/dev/null
    wait "$WATCHDOG_PID" 2>/dev/null
  fi
  [ -e "$STATE/watchdog.fired" ] && say "teto de ${CAP_S}s foi estourado; o job foi interrompido pelo watchdog"
  leak_check
  say "fim (rc=$rc)"
  rm -rf "$STATE"
}
trap on_exit EXIT
trap 'say "sinal recebido; encerrando"; exit 143' TERM INT HUP

# ---------------------------------------------------------------- vaga
say "AIOPS-114 export do 109, SHA $SHA. Sem LLM, sem Grafana, sem agente."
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

# ---------------------------------------------------------------- watchdog
(
  trap - EXIT
  trap '' INT HUP
  trap 'exit 0' TERM
  sleep "$CAP_S" &
  wait $!
  [ -e "$STATE/cleanup.done" ] && exit 0
  : >"$STATE/watchdog.fired"
  say "WATCHDOG: teto de ${CAP_S}s estourado; matando o job"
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

# ---------------------------------------------------------------- staging
export COPYFILE_DISABLE=1
tar_c() { tar --no-xattrs --no-mac-metadata -cf - "$@"; }
STG="$STATE/stage"
mkdir -p "$STG/toy"
cp "$TOY_SRC" "$STG/toy/toy_service.py"
{
  echo "sha=$SHA"
  for img in "$IMG_LOKI" "$IMG_PY"; do
    echo "image $img $(docker image inspect "$img" --format '{{.Id}}')"
  done
  echo "toy_sha256 $(shasum -a 256 "$TOY_SRC" | cut -d' ' -f1)"
  echo "toy_duration_s $TOY_DURATION_S"
} >"$OUT/meta.txt"

# ---------------------------------------------------------------- Loki + exportador
docker network create --internal "$NET" >/dev/null
ev "rede $NET criada (--internal, sem saída externa)"
docker run -d --pull never --name "$C_LOKI" --network "$NET" --memory 512m "$IMG_LOKI" >/dev/null
ev "$C_LOKI no ar"
# Exportador: só fica parado esperando "docker exec" (stdlib, sem código do repo).
docker run -d --pull never --name "$C_EXP" --network "$NET" --memory 128m \
  --entrypoint python3 "$IMG_PY" -c "import time; time.sleep($CAP_S)" >/dev/null
ev "$C_EXP no ar"

i=0
until docker exec "$C_EXP" python3 -c "import urllib.request; urllib.request.urlopen('http://$C_LOKI:3100/ready', timeout=3).read()" >/dev/null 2>&1; do
  sleep 3; i=$((i + 3))
  [ "$i" -lt 120 ] || die "Loki não ficou pronto em 120s"
done
ev "Loki pronto"

# Paginado (direction=forward), sem perder linhas com o mesmo ns na borda da página.
EXPORT_PY='import json,sys,time,urllib.parse,urllib.request
svc,rnd,page=sys.argv[1],sys.argv[2],int(sys.argv[3])
q="{service=\"%s\",round=\"%s\"}"%(svc,rnd)
end=time.time_ns()+10**9; start=end-3600*10**9
seen=set(); rows=[]
while True:
    u="http://LOKI:3100/loki/api/v1/query_range?"+urllib.parse.urlencode({"query":q,"start":start,"end":end,"limit":page,"direction":"forward"})
    d=json.load(urllib.request.urlopen(u,timeout=30))
    batch=[(int(v[0]),r["stream"],v[1]) for r in d["data"]["result"] for v in r["values"]]
    new=0
    for t,s,l in batch:
        k=(t,json.dumps(s,sort_keys=True),l)
        if k in seen: continue
        seen.add(k); rows.append((t,s,l)); new+=1
    if len(batch)<page or new==0: break
    start=max(t for t,_,_ in batch)
rows.sort(key=lambda x:x[0])
for t,s,l in rows: print(json.dumps({"ts":str(t),"stream":s,"line":l}))
lv={}
for _,s,_ in rows: lv[s.get("level")]=lv.get(s.get("level"),0)+1
err=[t for t,s,_ in rows if s.get("level")=="ERROR"]
first=rows[0][0] if rows else 0
print("export %s: %d linhas %s; 1o ERROR +%.1fs"%(rnd,len(rows),lv,(err[0]-first)/1e9 if err else -1),file=sys.stderr)'
EXPORT_PY="${EXPORT_PY//LOKI/$C_LOKI}"

# ---------------------------------------------------------------- 3 toys, um por vez
for r in r1 r2 r3; do
  c="${PFX}toy-$r"
  extra=()
  [ "$r" = r3 ] && extra=(--ulimit nofile=256:256)
  docker create --pull never --name "$c" --network "$NET" --memory 256m ${extra[@]+"${extra[@]}"} \
    --entrypoint python3 \
    -e BUG="$r" -e LOKI_URL="http://$C_LOKI:3100" -e DURATION_S="$TOY_DURATION_S" \
    "$IMG_PY" /toy/toy_service.py >/dev/null
  tar_c -C "$STG" toy | docker cp - "$c:/"
  docker start "$c" >/dev/null
  ev "$c começou (toy do 109 sem mudança, BUG=$r, ${TOY_DURATION_S}s)"
  i=0
  while [ "$(docker inspect -f '{{.State.Running}}' "$c" 2>/dev/null || echo false)" = true ]; do
    sleep 5; i=$((i + 5))
    if [ "$i" -ge $((TOY_DURATION_S + ROUND_GRACE_S)) ]; then
      say "aviso: $c passou de $((TOY_DURATION_S + ROUND_GRACE_S))s; parando"
      docker stop -t 5 "$c" >/dev/null 2>&1 || true
      break
    fi
  done
  ev "$c terminou (exit $(docker inspect -f '{{.State.ExitCode}}' "$c" 2>/dev/null || echo '?'))"
  docker logs "$c" 2>&1 | wc -l | awk -v r="$r" '{print "stdout do toy " r ": " $1 " linhas"}' | tee -a "$OUT/eventos.txt"
  sleep 3
  case "$r" in r1) svc=toy-ledger ;; r2) svc=toy-checkout ;; r3) svc=toy-reports ;; esac
  docker exec "$C_EXP" python3 -c "$EXPORT_PY" "$svc" "$r" "$EXPORT_PAGE" \
    >"$OUT/$r.jsonl" 2>"$STATE/export-$r.err" \
    || { cat "$STATE/export-$r.err"; die "export do Loki falhou ($r)"; }
  tee -a "$OUT/eventos.txt" <"$STATE/export-$r.err"
  [ -s "$OUT/$r.jsonl" ] || die "export vazio ($r)"
  docker rm "$c" >/dev/null 2>&1 || say "aviso: não consegui remover $c"
done

ev "exports brutos salvos em $OUT/r1.jsonl r2.jsonl r3.jsonl; limpeza a seguir (trap)"
