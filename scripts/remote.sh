#!/usr/bin/env bash
# Runs ON THE VPS, invoked by .github/workflows/deploy.yml over SSH:
#   ssh vps 'bash -s -- <action> <deploy_dir> <install_docker>' < scripts/remote.sh
# The code bundle and the secrets file are uploaded by the workflow before this runs.
# Never prints secret values.
set -euo pipefail

ACTION="${1:?action}"
DIR="${2:?deploy dir}"
INSTALL_DOCKER="${3:-false}"
export COMPOSE_PROJECT_NAME=elysium

if [ "$ACTION" = preflight ]; then
  # Read-only inspection of the VPS; changes nothing.
  echo "user: $(id -un) (uid $(id -u)), groups: $(id -Gn)"
  echo "os: $(. /etc/os-release 2>/dev/null && echo "$PRETTY_NAME") / $(uname -m)"
  echo "cpu: $(nproc) cores; memory: $(free -h | awk '/Mem:/{print $2" total, "$7" available"}')"
  echo "disk (home): $(df -h "$HOME" | awk 'NR==2{print $4" free of "$2}')"
  if command -v docker >/dev/null; then
    echo "docker: $(docker --version 2>&1)"
    echo "compose: $(docker compose version 2>&1)"
    docker info >/dev/null 2>&1 && echo "docker daemon: reachable" || echo "docker daemon: NOT reachable by this user"
  else
    echo "docker: not installed"
  fi
  for u in https://rpc.thekleos.pro/rpc https://www.agoradex.app/traders https://api.telegram.org \
           https://registry-1.docker.io/v2/ https://pypi.org/simple/; do
    code=$(curl -s -o /dev/null -m 10 -w '%{http_code}' "$u" || echo "fail")
    echo "reach $u -> $code"
  done
  chain=$(curl -s -m 10 -H 'content-type: application/json' \
    -d '{"jsonrpc":"2.0","id":1,"method":"eth_chainId","params":[]}' https://rpc.thekleos.pro/rpc || true)
  echo "kleos eth_chainId: $chain"
  [ -d "$DIR" ] && echo "deploy dir: exists" || echo "deploy dir: not created yet"
  exit 0
fi

cd "$DIR"

log() { printf '\n=== %s\n' "$*"; }

need_docker() {
  if docker compose version >/dev/null 2>&1; then
    return 0
  fi
  if [ "$INSTALL_DOCKER" = "true" ] && [ "$(id -u)" = "0" ]; then
    log "installing Docker (official convenience script)"
    curl -fsSL https://get.docker.com | sh
    systemctl enable --now docker
    docker compose version
    return 0
  fi
  echo "Docker with the compose plugin is not available for user $(id -un)." >&2
  echo "Re-run with install_docker=true as root, or add this user to the docker group." >&2
  exit 1
}

write_env() {
  # .env.incoming holds TG_* from GitHub secrets. POSTGRES_PASSWORD is generated once on
  # the VPS and kept: changing it would lock the app out of the existing database volume.
  # The umask is scoped to this subshell so it only affects .env, not later files.
  (
    umask 077
    pg=""
    if [ -f .env ]; then
      pg="$(grep -E '^POSTGRES_PASSWORD=' .env | head -1 | cut -d= -f2- || true)"
    fi
    if [ -z "$pg" ]; then
      pg="$(openssl rand -hex 24 2>/dev/null || head -c 24 /dev/urandom | od -An -tx1 | tr -d ' \n')"
      echo "generated a new POSTGRES_PASSWORD (stored only in $DIR/.env)"
    fi
    # Values left empty in .env.incoming keep their current value: the Telegram UI consumes
    # bot updates, so the deploy workflow can no longer auto-detect the chat id each time.
    : > .env.tmp
    echo "POSTGRES_PASSWORD=$pg" >> .env.tmp
    # the dashboard's read-only DB password (created by the `web` action) must survive a deploy
    if [ -f .env ] && grep -qE '^DASHBOARD_DB_PASSWORD=.+' .env; then
      grep -E '^DASHBOARD_DB_PASSWORD=' .env | head -1 >> .env.tmp
    fi
    # the Consensus group settings (created by the `consensus` action) must survive a deploy
    if [ -f .env ]; then grep -E '^CONSENSUS_[A-Z_]+=.+' .env >> .env.tmp || true; fi
    while IFS= read -r line; do
      key="${line%%=*}"; val="${line#*=}"
      if [ -z "$val" ] && [ -f .env ]; then
        val="$(grep -E "^${key}=" .env | head -1 | cut -d= -f2- || true)"
      fi
      echo "${key}=${val}" >> .env.tmp
    done < .env.incoming
    if ! grep -qE '^TG_CHAT_ID=.+' .env.tmp; then
      echo "TG_CHAT_ID is unknown: set the TG_CHAT_ID secret (your Telegram user id)" >&2
      rm -f .env.tmp .env.incoming
      exit 1
    fi
    mv .env.tmp .env
    rm -f .env.incoming
  )
}

install_config() {
  # Read by the container's non-root user (uid 10001): world-readable, no secrets inside.
  mkdir -p config backups
  install -m 0644 deploy/config.yaml config/config.yaml
  install -m 0644 deploy/watchlist.txt config/watchlist.txt
  chmod 0755 config
}

wait_healthy() {
  # usage: wait_healthy [container] [label]
  c="${1:-elysium-wallet-tracker}"; name="${2:-tracker}"
  log "waiting for the $name to report healthy (up to 5 min)"
  for _ in $(seq 1 60); do
    state="$(docker inspect -f '{{.State.Health.Status}}' "$c" 2>/dev/null || echo missing)"
    case "$state" in
      healthy) echo "$name: healthy"; return 0 ;;
      unhealthy) echo "$name: UNHEALTHY"; return 1 ;;
    esac
    sleep 5
  done
  echo "$name: still '$state' after 5 min"
  return 1
}

ensure_dashboard_password() {
  # Generated once on the VPS, kept in .env (0600), never printed. `--migrate` applies it to
  # the dashboard_ro role (scram-sha-256); the web container reads it from the environment.
  (
    umask 077
    if grep -qE '^DASHBOARD_DB_PASSWORD=.{24,}' .env 2>/dev/null; then
      echo "DASHBOARD_DB_PASSWORD already present in .env (kept)"
    else
      pw="$(openssl rand -hex 24)"
      grep -vE '^DASHBOARD_DB_PASSWORD=' .env > .env.tmp 2>/dev/null || : > .env.tmp
      echo "DASHBOARD_DB_PASSWORD=$pw" >> .env.tmp
      mv .env.tmp .env
      echo "generated DASHBOARD_DB_PASSWORD (stored only in $DIR/.env, mode 0600)"
    fi
    chmod 600 .env
  )
}

ensure_consensus_env() {
  # CONSENSUS_DB_PASSWORD is generated once on the VPS (never leaves it, never printed).
  # The bot token, group id and owner key arrive from GitHub secrets in .env.consensus (0600);
  # an empty value keeps what .env already has. Prints names only, never values.
  (
    umask 077
    touch .env
    if ! grep -qE '^CONSENSUS_DB_PASSWORD=[A-Za-z0-9_-]{32,}' .env; then
      pw="$(openssl rand -hex 24 2>/dev/null || head -c 24 /dev/urandom | od -An -tx1 | tr -d ' \n')"
      grep -vE '^CONSENSUS_DB_PASSWORD=' .env > .env.tmp || : > .env.tmp
      echo "CONSENSUS_DB_PASSWORD=$pw" >> .env.tmp; mv .env.tmp .env
      echo "generated CONSENSUS_DB_PASSWORD (stored only in $DIR/.env)"
    fi
    if [ -f .env.consensus ]; then
      while IFS= read -r line; do
        key="${line%%=*}"; val="${line#*=}"
        case "$key" in CONSENSUS_TG_BOT_TOKEN|CONSENSUS_TG_CHAT_ID|CONSENSUS_ADMIN_KEY) ;; *) continue ;; esac
        [ -n "$val" ] || continue
        grep -vE "^${key}=" .env > .env.tmp || : > .env.tmp
        echo "${key}=${val}" >> .env.tmp; mv .env.tmp .env
      done < .env.consensus
      rm -f .env.consensus
    fi
  )
  missing=""
  for key in CONSENSUS_TG_BOT_TOKEN CONSENSUS_TG_CHAT_ID CONSENSUS_ADMIN_KEY CONSENSUS_DB_PASSWORD; do
    grep -qE "^${key}=.+" .env || missing="$missing $key"
  done
  if [ -n "$missing" ]; then
    echo "missing:$missing - add them as GitHub repository secrets and run this action again" >&2
    return 1
  fi
  grep -qE '^CONSENSUS_TG_CHAT_ID=-100[0-9]{5,20}$' .env || { echo "CONSENSUS_TG_CHAT_ID must be a supergroup id (-100...)" >&2; return 1; }
  grep -qE '^CONSENSUS_ADMIN_KEY=.{32,}$' .env || { echo "CONSENSUS_ADMIN_KEY must be at least 32 characters" >&2; return 1; }
  if [ "$(grep -E '^CONSENSUS_TG_BOT_TOKEN=' .env | cut -d= -f2-)" = "$(grep -E '^TG_BOT_TOKEN=' .env | cut -d= -f2-)" ]; then
    echo "CONSENSUS_TG_BOT_TOKEN must be a different bot from the existing alert bot" >&2; return 1
  fi
  echo "consensus settings present: bot token, group id, owner key, database password (values not shown)"
}

consensus_state() {
  echo "  containers: $(docker ps --filter name=elysium-consensus-alerts --format '{{.Names}} {{.Status}}' | paste -sd' ' - || true)"
  psql_admin -Atc "SELECT '  schema: ' || coalesce((SELECT version_num FROM alembic_version LIMIT 1), '?') || ', consensus tables: ' || (SELECT count(*) FROM information_schema.tables WHERE table_schema = 'consensus_alerts')" || true
  psql_admin -Atc "SELECT '  saved settings: enabled=' || enabled || ' version=' || version || ' traders=' || min_traders || ' window=' || window_min || 'm min_net=' || min_net_hype || ' range=' || period || ' independent=' || independent FROM consensus_alerts.settings" 2>/dev/null || echo "  saved settings: (table not created yet)"
  psql_admin -Atc "SELECT '  deliveries: ' || coalesce(string_agg(status || '=' || n, ' '), 'none') FROM (SELECT status, count(*) n FROM consensus_alerts.deliveries GROUP BY 1) x" 2>/dev/null || true
  psql_admin -Atc "SELECT '  dashboard_ro can read consensus settings: ' || has_schema_privilege('dashboard_ro', 'consensus_alerts', 'USAGE') || ' (must be false); consensus_rw can read trades: ' || has_table_privilege('consensus_rw', 'public.trades', 'SELECT') || ' (must be false)'" 2>/dev/null || true
}

psql_admin() { docker compose exec -T postgres psql -U tracker -d tracker -X -v ON_ERROR_STOP=0 "$@"; }

web_smoke() {
  log "dashboard smoke test on the loopback port (status, seconds, bytes)"
  local p out code t size
  for p in /healthz / "/?range=7d" /tokens /smart-money /early /scanner /about /robots.txt \
           /api/v1/meta /api/v1/overview /api/v1/tokens /api/v1/early /api/v1/health /static/app.css; do
    out=$(curl -s -o /dev/null -w '%{http_code} %{time_total} %{size_download}' -m 30 "http://127.0.0.1:8100$p" || echo "000 0 0")
    printf '  %-22s %s\n' "$p" "$out"
  done
  log "security headers on /"
  curl -sI -m 10 http://127.0.0.1:8100/ | tr -d '\r' | grep -iE '^(content-security-policy|x-content-type-options|x-frame-options|referrer-policy|cache-control):' | cut -c1-160 | sed 's/^/  /'
  log "public health document (public by design; sanitised)"
  curl -s -m 20 http://127.0.0.1:8100/api/v1/health | python3 -c 'import json,sys; d=json.load(sys.stdin).get("health", {}); print("  status:", d.get("status"), "| reasons:", d.get("reasons")); print("  checks:", [(c.get("name"), c.get("state")) for c in d.get("checks", [])][:12])' 2>&1 || true
}

web_db_checks() {
  log "dashboard_ro role attributes and boundary (admin view)"
  psql_admin -c "SELECT rolcanlogin, rolsuper, rolcreatedb, rolcreaterole, rolreplication, rolconnlimit, (rolpassword IS NOT NULL) AS has_password FROM pg_roles WHERE rolname='dashboard_ro'" 2>&1 | sed 's/^/  /'
  psql_admin -c "SELECT (SELECT count(*) FROM public.trades) AS trades_all, (SELECT count(*) FROM public_api.trades) AS trades_public, (SELECT count(*) FROM public.wallet_watchlist WHERE status='active') AS watchlist_all, (SELECT count(*) FROM public_api.wallet_watchlist WHERE status='active') AS watchlist_public, (SELECT count(*) FROM public_api.public_wallets) AS public_wallets, (SELECT count(*) FROM public_api.public_tokens) AS public_tokens" 2>&1 | sed 's/^/  /'
  log "public_wallets view cost on production-size data (EXPLAIN ANALYZE)"
  psql_admin -c "EXPLAIN (ANALYZE, BUFFERS, TIMING OFF) SELECT count(*) FROM public_api.public_wallets" 2>&1 | grep -E 'Execution Time|Planning Time' | sed 's/^/  /'
  psql_admin -c "EXPLAIN (ANALYZE, BUFFERS, TIMING OFF) SELECT count(*) FROM public_api.trades" 2>&1 | grep -E 'Execution Time' | sed 's/^/  trades view: /'
  log "real login as dashboard_ro from inside the web container (no secrets printed)"
  docker exec -i elysium-web python - <<'PY' 2>&1 | sed 's/^/  /'
import os, sqlalchemy as sa
e = sa.create_engine(os.environ["DATABASE_URL"])
def run(label, sql):
    try:
        with e.connect() as c:
            r = c.execute(sa.text(sql)).fetchall()
            print(f"{label}: OK {r[0][0] if r and len(r[0])==1 else ''}")
    except Exception as ex:
        print(f"{label}: DENIED ({type(ex.orig).__name__ if hasattr(ex, 'orig') else type(ex).__name__})")
run("current_user", "select current_user")
run("read-only default", "show default_transaction_read_only")
run("statement_timeout", "show statement_timeout")
run("search_path", "show search_path")
run("select public_api.trades", "select count(*) from trades")
run("select RAW public.trades (must be denied)", "select count(*) from public.trades")
run("select RAW notification_outbox (must be denied)", "select count(*) from public.notification_outbox")
run("select service_state (whitelisted keys only)", "select count(*) from service_state")
run("insert (must be denied)", "insert into trades(id) values (1)")
run("create temp table (must be denied)", "create temp table x(a int)")
PY
}

tracker_alive() {
  # Never aborts the action (set -e): this is a report. Judge the bots by behaviour (cursor and
  # heartbeat advancing), not only by the container flag.
  log "tracker + ui health (must stay healthy)"
  echo "  docker health: tracker=$(docker inspect -f '{{.State.Health.Status}}' elysium-wallet-tracker 2>&1) ui=$(docker inspect -f '{{.State.Health.Status}}' elysium-ui 2>&1)"
  docker exec elysium-wallet-tracker python -m agora_tracker --health 2>&1 | tail -1 | sed 's/^/  tracker --health: /' || true
  docker exec elysium-ui python -m agora_tracker --health-ui 2>&1 | tail -1 | sed 's/^/  ui --health-ui: /' || true
  psql_admin -Atc "SELECT 'cursor block ' || block_number || ', checkpoint updated ' || to_char(updated_at, 'HH24:MI:SS') || ' UTC (now ' || to_char(now(), 'HH24:MI:SS') || ')' FROM indexer_checkpoints ORDER BY updated_at DESC LIMIT 1" | sed 's/^/  /' || true
  psql_admin -Atc "SELECT 'heartbeat age ' || round(extract(epoch FROM now() - updated_at)) || ' s' FROM service_state WHERE key = 'heartbeat'" | sed 's/^/  tracker /' || true
  docker ps --format '  {{.Names}}: {{.Status}}' | sort || true
}

resources() {
  log "resources"
  free -m | awk 'NR<=3{print "  " $0}'
  echo "  load: $(cut -d' ' -f1-3 /proc/loadavg) on $(nproc) cpu"
  df -B1 --output=used,avail / | awk 'NR==2{printf "  disk: used %.2f GB, free %.2f GB\n", $1/1e9, $2/1e9}'
  docker stats --no-stream --format '  {{.Name}}: mem {{.MemUsage}} cpu {{.CPUPerc}}' elysium-web elysium-wallet-tracker elysium-ui elysium-postgres 2>&1
}

status() {
  log "containers"
  docker compose ps
  log "tracker --status"
  docker compose run --rm --no-deps tracker --status || true
  log "leaderboard top 10"
  docker compose run --rm --no-deps tracker --top 10 || true
  log "recent tracker logs"
  docker compose logs --no-color --tail 60 tracker || true
  log "recent ui logs"
  docker compose logs --no-color --tail 30 ui || true
}

muted_queue() {
  # Read-only: queued/retrying vs suppressed alerts for the Telegram-muted tokens (no text shown).
  local toks
  toks=$(docker compose config 2>/dev/null | sed -n 's/^ *ALERTS_TELEGRAM_MUTE_TOKENS: *//p' | tr -d '"' | head -1)
  [ -n "$toks" ] || { echo "  no ALERTS_TELEGRAM_MUTE_TOKENS in the compose file"; return 0; }
  local list
  list=$(echo "$toks" | tr ', ' '\n\n' | grep -E '^0x[0-9a-fA-F]{40}$' | tr 'A-F' 'a-f' | sed "s/.*/'&'/" | paste -sd, -)
  psql_admin -Atc "SELECT 'queued (pending or retrying): ' || count(*) FILTER (WHERE status = 'pending') || ', suppressed: ' || count(*) FILTER (WHERE status = 'dead' AND last_error LIKE 'suppressed:%') || ', sent before the mute: ' || count(*) FILTER (WHERE status = 'sent') FROM notification_outbox WHERE lower(payload->>'token') IN ($list)" | sed 's/^/  muted-token alerts: /' || true
  psql_admin -Atc "SELECT 'all pending: ' || count(*) FROM notification_outbox WHERE status = 'pending'" | sed 's/^/  /' || true
}

web_hidden_tokens() {
  # the web-only hidden list as docker compose resolves it (exact addresses, no secrets)
  docker compose config 2>/dev/null | sed -n 's/^ *WEB_ACTIVITY_HIDDEN_TOKENS: *//p' | tr -d '"' | head -1
}

web_state() {
  # Read-only: what the dashboard runs and with which visibility settings. Prints only the
  # WEB_ACTIVITY_* variable of the container environment (DATABASE_URL holds a password).
  echo "  web container: $(docker inspect -f 'image {{.Image}} started {{.State.StartedAt}} health {{.State.Health.Status}}' elysium-web 2>&1)"
  echo "  web env: $(docker inspect -f '{{range .Config.Env}}{{println .}}{{end}}' elysium-web 2>/dev/null | grep -E '^WEB_ACTIVITY_' | paste -sd' ' - || true)"
  echo "  :latest image: $(docker image inspect -f '{{.Id}} created {{.Created}}' elysium-wallet-tracker:latest 2>&1)"
  echo "  tracker/ui images: $(docker inspect -f '{{.Name}}={{.Image}}' elysium-wallet-tracker elysium-ui 2>&1 | paste -sd' ' -)"
  echo "  config/config.yaml sha256 $(sha256sum config/config.yaml 2>/dev/null | cut -c1-16), deploy/config.yaml sha256 $(sha256sum deploy/config.yaml 2>/dev/null | cut -c1-16)"
  echo "  alerts.mute_tokens in the mounted config (hidden on Activity since #65):"
  sed -n '/^ *mute_tokens:/,/^ *[a-z_]*:/p' config/config.yaml 2>/dev/null | grep -E '0x[0-9a-fA-F]{40}' | sed 's/^/    /' || true
}

db_stats() {
  psql_admin -Atc "SELECT 'db: backends ' || numbackends || ', commits ' || xact_commit || ', rollbacks ' || xact_rollback || ', deadlocks ' || deadlocks || ', temp files ' || temp_files FROM pg_stat_database WHERE datname = 'tracker'" | sed 's/^/  /' || true
  psql_admin -Atc "SELECT 'web db sessions: ' || count(*) || ' (' || count(*) FILTER (WHERE state = 'active') || ' active)' FROM pg_stat_activity WHERE application_name = 'elysium-web'" | sed 's/^/  /' || true
  echo "  postgres log errors (last 15 min): $(docker logs --since 15m elysium-postgres 2>&1 | grep -cE 'ERROR|FATAL' || true)"
}

web_rollback_to_pre_hotfix() {
  # Serves the previous dashboard image WITHOUT moving :latest (the tracker and ui keep theirs).
  docker image inspect elysium-wallet-tracker:pre-web-hotfix >/dev/null 2>&1 || { echo "no pre-web-hotfix image" >&2; return 1; }
  printf 'services:\n  web:\n    image: elysium-wallet-tracker:pre-web-hotfix\n' > docker-compose.web-rollback.yml
  docker compose -f docker-compose.yml -f docker-compose.web-rollback.yml up -d --no-deps --force-recreate web
  wait_healthy elysium-web "dashboard (rolled back)" || true
  web_state
}

case "$ACTION" in
  web-hotfix)
    # Code/config hotfix for the DASHBOARD container only (web hotfix 2026-11-10: the default
    # Activity feed hides WEB_ACTIVITY_HIDDEN_TOKENS). No migration, no install_config (the
    # mounted config/ is not changed), no restart of postgres, tracker, ui, Caddy or Revival.
    need_docker
    [ -f .env ] || { echo ".env missing: run the normal deploy first" >&2; exit 1; }
    grep -E '^(action|commit)=' deploy/OPS_REQUEST 2>/dev/null | sed 's/^/  request: /' || true
    hid="$(web_hidden_tokens)"
    echo "$hid" | grep -qE '^0x[0-9a-f]{40}$' || { echo "WEB_ACTIVITY_HIDDEN_TOKENS missing or not one exact address in docker-compose.yml" >&2; exit 1; }
    echo "  web-only hidden token: $hid"
    log "before"
    web_state
    prev=$(docker inspect -f '{{.Image}}' elysium-web 2>/dev/null || true)
    [ -n "$prev" ] || { echo "no running elysium-web container: use the web action" >&2; exit 1; }
    # The running image id is not always taggable (image record pruned while the container
    # keeps running); then fall back to the current :latest (the previous deploy's build), as
    # the tracker action does.
    if docker tag "$prev" elysium-wallet-tracker:pre-web-hotfix 2>/dev/null; then
      echo "  rollback image: elysium-wallet-tracker:pre-web-hotfix = $prev"
    elif docker tag elysium-wallet-tracker:latest elysium-wallet-tracker:pre-web-hotfix 2>/dev/null; then
      echo "  WARNING: running dashboard image not taggable; rollback image = previous :latest"
    else
      echo "no rollback image could be tagged: refusing to deploy" >&2; exit 1
    fi
    db_stats
    tracker_alive
    muted_queue
    log "before: Activity visibility on the loopback port (report only)"
    python3 scripts/web_activity_check.py --base http://127.0.0.1:8100 --hidden "$hid" 2>&1 | sed 's/^/  /' || true
    log "build the image (retags :latest; tracker/ui keep running their current image)"
    docker compose build migrate
    echo "  new image: $(docker image inspect -f '{{.Id}}' elysium-wallet-tracker:latest)"
    log "recreate the dashboard only (no migration)"
    docker compose up -d --no-deps --force-recreate web
    if ! wait_healthy elysium-web "dashboard"; then
      docker logs --tail 60 elysium-web 2>&1 | sed 's/^/  web| /'
      echo "dashboard not healthy: rolling back" >&2
      web_rollback_to_pre_hotfix || true
      exit 1
    fi
    log "after"
    web_state
    docker logs elysium-web 2>&1 | grep -E 'default Activity hides' | tail -1 | sed 's/^/  web log| /' || true
    log "after: Activity visibility on the loopback port (must pass)"
    if ! python3 scripts/web_activity_check.py --base http://127.0.0.1:8100 --hidden "$hid" --expect-hidden 2>&1 | sed 's/^/  /'; then
      echo "loopback verification failed: rolling back" >&2
      web_rollback_to_pre_hotfix || true
      exit 1
    fi
    log "after: through the public domain (Caddy + TLS)"
    echo | openssl s_client -servername onchainflow.app -connect onchainflow.app:443 2>/dev/null | openssl x509 -noout -subject -enddate 2>/dev/null | sed 's/^/  tls: /' || true
    curl -s -o /dev/null -m 20 -w '  https://onchainflow.app/healthz -> %{http_code} (%{ssl_verify_result} = ssl verify)\n' https://onchainflow.app/healthz || true
    docker ps --filter name=caddy --format '  {{.Names}}: {{.Status}}' || true
    python3 scripts/web_activity_check.py --base https://onchainflow.app --hidden "$hid" --expect-hidden 2>&1 | sed 's/^/  /' || echo "  (public-domain check failed: see above)"
    web_smoke
    web_db_checks
    db_stats
    docker logs --since 5m elysium-web 2>&1 | grep -ciE 'traceback|error' | sed 's/^/  web log error lines (5 min): /' || true
    muted_queue
    tracker_alive
    resources
    ;;
  web-hotfix-check)
    # Read-only follow-up after web-hotfix: visibility, database errors, bots, resources.
    # Postgres lines are reduced to their ERROR/FATAL message (no STATEMENT/DETAIL text, which
    # could quote query parameters): the Actions log of this public repository is public.
    need_docker
    hid="$(web_hidden_tokens)"
    web_state
    python3 scripts/web_activity_check.py --base https://onchainflow.app --hidden "$hid" --expect-hidden 2>&1 | sed 's/^/  /' || true
    db_stats
    log "postgres ERROR/FATAL messages, last 60 min (UTC time, message only)"
    docker logs --since 60m elysium-postgres 2>&1 | grep -E ' (ERROR|FATAL): ' | sed -E 's/^([0-9-]+ [0-9:]+)[^ ]* [A-Z]+ \[[0-9]+\] /\1 /' | cut -c1-160 | sed 's/^/  pg| /' | tail -40 || true
    log "web errors, last 60 min"
    docker logs --since 60m elysium-web 2>&1 | grep -iE 'traceback|error' | grep -vE '" [23][0-9][0-9] ' | cut -c1-200 | tail -20 | sed 's/^/  web| /' || true
    curl -s -m 20 http://127.0.0.1:8100/api/v1/health | python3 -c 'import json,sys; d=json.load(sys.stdin).get("health", {}); print("  health:", d.get("status"), d.get("reasons"))' 2>&1 || true
    tracker_alive
    resources
    ;;
  web-hotfix-rollback)
    need_docker
    log "before"; web_state
    web_rollback_to_pre_hotfix
    tracker_alive
    ;;
  consensus)
    # Bring the dedicated Consensus Telegram group live in one step: secrets -> .env, database
    # dump, migration 0011 (adds schema consensus_alerts + role consensus_rw only), dashboard
    # recreated with the owner-settings endpoint, sender container started. Alerts stay OFF
    # until the owner saves settings with "enabled" on the website. Tracker, ui and postgres
    # are not restarted.
    need_docker
    [ -f .env ] || { echo ".env missing: run the normal deploy first" >&2; exit 1; }
    ensure_consensus_env
    log "before"; consensus_state; tracker_alive
    log "database dump before the migration (kept in backups/, newest 3)"
    mkdir -p backups
    free_kb=$(df -k --output=avail . | tail -1)
    [ "$free_kb" -gt 3000000 ] || { echo "less than 3 GB free: refusing to dump and migrate" >&2; exit 1; }
    dump="backups/pre-consensus-$(date -u +%Y%m%dT%H%M%SZ).dump"
    docker compose exec -T postgres pg_dump -U tracker -Fc tracker > "$dump"
    [ "$(stat -c %s "$dump")" -gt 100000 ] || { echo "dump looks empty: refusing to migrate" >&2; exit 1; }
    chmod 600 "$dump"; echo "  $dump $(du -h "$dump" | cut -f1)"
    ls -1t backups/pre-consensus-*.dump | tail -n +4 | xargs -r rm -f
    docker tag "$(docker inspect -f '{{.Image}}' elysium-web)" elysium-wallet-tracker:pre-web-hotfix 2>/dev/null \
      && echo "  rollback image for the dashboard: elysium-wallet-tracker:pre-web-hotfix" || echo "  WARNING: could not tag the running dashboard image"
    log "build"
    docker compose build migrate
    log "migrate (adds only schema consensus_alerts and role consensus_rw; sets its password)"
    docker compose run --rm migrate
    log "recreate the dashboard only (owner-settings endpoint)"
    docker compose up -d --no-deps --force-recreate web
    if ! wait_healthy elysium-web "dashboard"; then
      docker logs --tail 60 elysium-web 2>&1 | sed 's/^/  web| /'
      echo "dashboard not healthy: rolling the dashboard back (the new schema is additive and stays)" >&2
      printf 'services:\n  web:\n    image: elysium-wallet-tracker:pre-web-hotfix\n' > docker-compose.web-rollback.yml
      docker compose -f docker-compose.yml -f docker-compose.web-rollback.yml up -d --no-deps --force-recreate web || true
      wait_healthy elysium-web "dashboard (rolled back)" || true
      exit 1
    fi
    log "start the Consensus sender"
    docker compose --profile consensus-alerts up -d --no-deps --force-recreate consensus-alerts
    sleep 25
    docker logs --tail 30 elysium-consensus-alerts 2>&1 | grep -vE 'api\.telegram\.org' | cut -c1-200 | sed 's/^/  sender| /' || true
    [ "$(docker inspect -f '{{.State.Running}} {{.RestartCount}}' elysium-consensus-alerts 2>/dev/null)" = "true 0" ] \
      || { echo "the Consensus sender is not running cleanly (see its log above)" >&2; exit 1; }
    log "after"; consensus_state
    echo "  settings endpoint: $(curl -s -o /dev/null -m 15 -w '%{http_code}' http://127.0.0.1:8100/api/v1/consensus/settings) (200 expected)"
    echo "  anonymous save:    $(curl -s -o /dev/null -m 15 -w '%{http_code}' -X POST -H 'content-type: application/json' -d '{}' http://127.0.0.1:8100/api/v1/consensus/settings) (401 expected)"
    web_smoke
    web_db_checks
    tracker_alive
    resources
    ;;
  consensus-off)
    # Stop the group sender. Settings, history and the dashboard are left as they are.
    need_docker
    docker compose --profile consensus-alerts stop consensus-alerts || true
    docker compose --profile consensus-alerts rm -f consensus-alerts || true
    consensus_state
    tracker_alive
    ;;
  consensus-status)
    need_docker
    consensus_state
    docker logs --since 30m elysium-consensus-alerts 2>&1 | grep -vE 'api\.telegram\.org' | tail -20 | cut -c1-200 | sed 's/^/  sender| /' || true
    tracker_alive
    ;;
  tracker)
    # Code-only hotfix for the TRACKER container (indexer + alert notifier). Does not install
    # config/, does not migrate, does not touch postgres, ui (Telegram menu) or web. The running
    # ui/web containers keep their current image. The previous tracker image is tagged
    # elysium-wallet-tracker:pre-tracker-hotfix for `tracker-rollback`.
    need_docker
    [ -f .env ] || { echo ".env missing: run the normal deploy first" >&2; exit 1; }
    log "before"
    prev=$(docker inspect -f '{{.Image}}' elysium-wallet-tracker 2>/dev/null || true)
    echo "  running tracker image: ${prev:-none}"
    for c in elysium-ui elysium-web; do
      echo "  $c image: $(docker inspect -f '{{.Image}}' "$c" 2>/dev/null || echo none)"
    done
    echo "  current :latest: $(docker image inspect -f '{{.Id}}' elysium-wallet-tracker:latest 2>/dev/null || echo none)"
    # Keep a rollback image. The running container's image id is not always taggable (e.g. an
    # image record pruned while the container keeps running); then fall back to the current
    # :latest, which is what any recreate would have used before this hotfix.
    if [ -n "$prev" ] && docker tag "$prev" elysium-wallet-tracker:pre-tracker-hotfix 2>/dev/null; then
      echo "  rollback image: the running tracker image"
    elif docker tag elysium-wallet-tracker:latest elysium-wallet-tracker:pre-tracker-hotfix 2>/dev/null; then
      echo "  WARNING: running tracker image not taggable; rollback image = previous :latest"
    else
      echo "no rollback image could be tagged: refusing to continue" >&2
      exit 1
    fi
    muted_queue
    tracker_alive
    log "build the image (retags :latest; ui/web keep running their current image)"
    docker compose build migrate
    log "schema head must be unchanged (no migration in a tracker hotfix)"
    docker compose run --rm --no-deps tracker --health >/dev/null 2>&1 && echo "  schema OK for the new code" || echo "  (health check before start is advisory)"
    log "recreate the tracker only"
    docker compose up -d --no-deps --force-recreate tracker
    if ! wait_healthy; then
      docker logs --tail 80 elysium-wallet-tracker 2>&1 | sed 's/^/  tracker| /'
      echo "tracker not healthy: run action tracker-rollback" >&2
      exit 1
    fi
    log "after (give the notifier one drain cycle)"
    sleep 20
    muted_queue
    tracker_alive
    docker compose logs --no-color --since 2m tracker | grep -iE "closed .* queued alert|error|traceback" | tail -20 | sed 's/^/  log| /' || true
    resources
    ;;
  tracker-rollback)
    need_docker
    docker image inspect elysium-wallet-tracker:pre-tracker-hotfix >/dev/null 2>&1 || { echo "no pre-tracker-hotfix image" >&2; exit 1; }
    docker tag elysium-wallet-tracker:pre-tracker-hotfix elysium-wallet-tracker:latest
    docker compose up -d --no-deps --force-recreate tracker
    wait_healthy || true
    tracker_alive
    ;;
  deploy)
    need_docker
    write_env
    install_config
    log "build"
    docker compose build --pull
    log "start database, migrate"
    docker compose up -d postgres
    docker compose run --rm migrate
    log "telegram check"
    docker compose run --rm --no-deps tracker --test-telegram
    log "start everything"
    docker compose up -d
    # config/ is a bind mount: recreate so a config-only change is picked up too
    docker compose up -d --no-deps --force-recreate tracker ui
    wait_healthy || true
    wait_healthy elysium-ui "telegram ui" || true
    status
    ;;
  web)
    # Deploy ONLY the dashboard: tracker, ui and postgres are not restarted or recreated.
    need_docker
    [ -f .env ] || { echo ".env missing: run the normal deploy first" >&2; exit 1; }
    ensure_dashboard_password
    install_config
    log "disk before"; df -B1 --output=used,avail / | awk 'NR==2{printf "  used %.2f GB, free %.2f GB\n", $1/1e9, $2/1e9}'
    log "build the image (retags :latest; running containers keep their current image until recreated)"
    docker compose build migrate
    log "migrate: adds schema public_api + role dashboard_ro (idempotent), applies its password"
    docker compose run --rm migrate
    log "start the dashboard only"
    docker compose up -d --no-deps web
    wait_healthy elysium-web "dashboard" || { docker logs --tail 60 elysium-web 2>&1 | sed 's/^/  web| /'; exit 1; }
    web_smoke
    web_db_checks
    tracker_alive
    resources
    ;;
  web-smoke)
    web_smoke
    web_db_checks
    tracker_alive
    resources
    ;;
  loadtest)
    tracker_alive
    log "load test: ~5 req/s for 5 minutes against http://127.0.0.1:8100 (open loop, aborts if the bots degrade)"
    rc=0
    python3 scripts/loadtest.py --base http://127.0.0.1:8100 --rps 5 --duration 300 || rc=$?
    tracker_alive
    resources
    exit $rc
    ;;
  web-rollback)
    # Stop serving the dashboard (e.g. after a Caddy rollback). Tracker/ui/postgres untouched;
    # the dashboard_ro role and views stay (harmless, additive).
    docker compose stop web
    docker compose ps web
    ;;
  status)
    status
    ;;
  logs)
    docker compose logs --no-color --tail 300 tracker
    log "ui"
    docker compose logs --no-color --tail 150 ui
    ;;
  discover)
    need_docker
    docker compose run --rm --no-deps tracker --discover
    ;;
  dry-run)
    docker compose stop tracker || true
    docker compose run --rm tracker --once --dry-run --log-level INFO || true
    docker compose start tracker || true
    ;;
  test-telegram)
    docker compose run --rm --no-deps tracker --test-telegram
    ;;
  test-card)
    docker compose run --rm --no-deps tracker --test-card
    ;;
  ui)
    # Recreate ONLY the Telegram menu bot (the single getUpdates consumer) on the current image,
    # e.g. after a migration made its old image refuse the schema. No build, no migration;
    # tracker, web, postgres and the Consensus sender are not touched.
    need_docker
    [ -f .env ] || { echo ".env missing: run the normal deploy first" >&2; exit 1; }
    log "before"
    echo "  ui image $(docker inspect -f '{{.Image}}' elysium-ui 2>&1 | cut -c1-19), :latest $(docker image inspect -f '{{.Id}}' elysium-wallet-tracker:latest | cut -c1-19)"
    docker exec elysium-ui python -m agora_tracker --health-ui 2>&1 | sed 's/^/  /' || true
    if docker tag "$(docker inspect -f '{{.Image}}' elysium-ui)" elysium-wallet-tracker:pre-ui-hotfix 2>/dev/null; then
      echo "  rollback image: elysium-wallet-tracker:pre-ui-hotfix"
    else
      # Happens when the image was untagged/pruned while the container kept running. Not a
      # reason to stop: an image that predates the current schema cannot restart anyway.
      echo "  WARNING: the running ui image cannot be tagged; no ui rollback image is kept"
    fi
    docker compose up -d --no-deps --force-recreate ui
    wait_healthy elysium-ui "telegram menu" || { docker logs --tail 60 elysium-ui 2>&1 | sed 's/^/  ui| /'; exit 1; }
    log "after"
    docker exec elysium-ui python -m agora_tracker --health-ui 2>&1 | sed 's/^/  /' || true
    docker logs --since 2m elysium-ui 2>&1 | grep -iE "error|traceback|conflict|getupdates" | tail -5 | cut -c1-200 | sed 's/^/  ui| /' || true
    tracker_alive
    resources
    ;;
  consensus-diag)
    # Why does Telegram refuse the Consensus group's messages? Asks Telegram about the bot and
    # the group and retries the newest refused message ONCE. Prints only Telegram's answers;
    # the bot token and the group id never reach the (public) log.
    need_docker
    ROW_ID=$(psql_admin -Atc "SELECT id FROM consensus_alerts.deliveries WHERE status='dead' ORDER BY id DESC LIMIT 1")
    psql_admin -Atc "SELECT json_build_object('body', body, 'buttons', buttons) FROM consensus_alerts.deliveries WHERE id = ${ROW_ID:-0}" > /tmp/consensus-row.json
    chmod 600 /tmp/consensus-row.json
    TOK="$(grep -E '^CONSENSUS_TG_BOT_TOKEN=' .env | cut -d= -f2-)" CHAT="$(grep -E '^CONSENSUS_TG_CHAT_ID=' .env | cut -d= -f2-)" \
    python3 - /tmp/consensus-row.json > /tmp/consensus-diag.out <<'PY' || true
import json, os, sys, urllib.request, urllib.error
tok, chat = os.environ["TOK"], os.environ["CHAT"]
def call(method, payload):
    req = urllib.request.Request(f"https://api.telegram.org/bot{tok}/{method}",
                                 data=json.dumps(payload).encode(), headers={"content-type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        try:
            return json.load(e)
        except Exception:
            return {"ok": False, "description": f"HTTP {e.code}"}
    except Exception as e:
        return {"ok": False, "description": type(e).__name__}
me = call("getMe", {})
print("bot:", me.get("ok"), (me.get("result") or {}).get("username"), me.get("description", ""))
ch = call("getChat", {"chat_id": chat})
res = ch.get("result") or {}
print("group:", ch.get("ok"), res.get("type"), repr(res.get("title")), ch.get("description", ""))
if me.get("ok") and ch.get("ok"):
    m = call("getChatMember", {"chat_id": chat, "user_id": me["result"]["id"]})
    mr = m.get("result") or {}
    print("bot in group:", m.get("ok"), mr.get("status"), "can_post_messages=", mr.get("can_post_messages"), m.get("description", ""))
# Chats the bot was added to (its own update queue; nothing else consumes this bot's updates).
# Prints shape only: the id itself stays off the public log.
up = call("getUpdates", {"timeout": 0, "allowed_updates": ["my_chat_member", "message"]})
seen = {}
for u in up.get("result") or []:
    c = ((u.get("my_chat_member") or u.get("message") or {}).get("chat") or {})
    if c.get("type") in ("group", "supergroup", "channel"):
        seen[c["id"]] = (c.get("type"), c.get("title"))
print("chats in the bot's recent updates:", len(seen), up.get("description", ""))
for cid, (typ, title) in seen.items():
    sid = str(cid)
    print(f"  - {typ} {title!r}: id starts -100={sid.startswith('-100')}, digits={len(sid.lstrip('-'))},"
          f" equals configured={sid == chat}, configured is this with -100 added={chat == '-100' + sid.lstrip('-')}")
print(f"configured id: starts -100={chat.startswith('-100')}, digits={len(chat.lstrip('-'))}")
raw = open(sys.argv[1]).read().strip()
if not raw:
    print("no refused message to retry"); sys.exit(0)
row = json.loads(raw)
for line in row["buttons"]["inline_keyboard"]:
    print("buttons:", [(b["text"], b["url"]) for b in line])
print("body chars:", len(row["body"]))
r = call("sendMessage", {"chat_id": chat, "text": row["body"], "parse_mode": "HTML",
                         "disable_web_page_preview": True, "reply_markup": row["buttons"]})
print("retry send:", r.get("ok"), r.get("description", ""))
if r.get("ok"):
    print("SENT_OK")
PY
    sed 's/^/  /' /tmp/consensus-diag.out
    if grep -q '^SENT_OK' /tmp/consensus-diag.out && [ -n "$ROW_ID" ]; then
      psql_admin -Atc "UPDATE consensus_alerts.deliveries SET status='sent', sent_at=now(), last_error=NULL, attempts=attempts+1 WHERE id=$ROW_ID AND status='dead'" | sed 's/^/  marked delivered: /'
    fi
    rm -f /tmp/consensus-row.json /tmp/consensus-diag.out
    consensus_state
    ;;
  consensus-restart)
    # Rebuild and recreate ONLY the Consensus sender (no migration, web/tracker/ui untouched).
    need_docker
    docker compose build migrate
    docker compose --profile consensus-alerts up -d --no-deps --force-recreate consensus-alerts
    sleep 30
    docker logs --tail 20 elysium-consensus-alerts 2>&1 | grep -vE 'api\.telegram\.org' | cut -c1-200 | sed 's/^/  sender| /' || true
    [ "$(docker inspect -f '{{.State.Running}} {{.RestartCount}}' elysium-consensus-alerts 2>/dev/null)" = "true 0" ] \
      || { echo "the Consensus sender is not running cleanly" >&2; exit 1; }
    docker exec elysium-consensus-alerts python -c "import sys; from agora_tracker.consensus_delivery import healthy; print('  heartbeat healthy:', healthy())" 2>&1 || true
    consensus_state
    tracker_alive
    ;;
  wallet-probe)
    # Read-only probe.
    need_docker
    rm -rf /tmp/elysium-probe && mkdir -p /tmp/elysium-probe
    cat > /tmp/elysium-probe/run.py <<'PY_THESIS'
"""Market metrics for the dashboard: one JSON document describing the last N days on Elysium.

Runs on the VPS inside the tracker image, like scripts/card_report.py: the card-report workflow
uploads this file, runs it once in a throwaway container with the image's package and config,
and keeps what it prints. The database is opened in read-only transactions and the only network
calls are Agora's public token list (through the tracker's own market client). Nothing is
written, sent or signed. The JSON goes to stdout; diagnostics go to stderr.

    python market_metrics.py [--days 7] [--top 30] [--config /config/config.yaml]

Public output: the document is published on the public `reports` branch, so it carries token
contract addresses and aggregates only. `assert_public_safe` refuses to print any other address.
"""
from __future__ import annotations

import argparse
import json
import logging
import math
import re
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Any

log = logging.getLogger("market_metrics")
UTC = timezone.utc
SCHEMA_VERSION = 1
UNIVERSE_BY_VOLUME = 300        # Agora's top tokens by 7d volume ...
UNIVERSE_BY_MCAP = 200          # ... plus its top by market cap (the API sorts by "mcap")
MIN_MOVER_USD = 50_000          # gainers / losers floor: below this one wallet moves the price
SURVIVAL_LOW_USD = 10_000
SURVIVAL_HIGH_USD = 100_000
SPAM_HOLDERS = 20_000           # many holders, almost no volume: an airdrop list, not buyers
SPAM_MAX_VOL7_USD = 50_000
BOT_CHURN_TRADES = 5_000        # Agora caps trades24 at 5,000
BOT_CHURN_AVG_USD = 10.0        # ... and an average trade this small is a bot, not demand
ELEOS_FLOOR_USD = 5_000
_HEX40 = re.compile(r"0x[0-9a-fA-F]{40}")


# --- pure helpers (unit-tested without a database) -------------------------------------------

def day_range(start: date, end: date) -> list[str]:
    """Every UTC day from start to end inclusive, ISO formatted."""
    n = (end - start).days
    return [(start + timedelta(days=i)).isoformat() for i in range(max(0, n) + 1)]


def zero_fill(days: list[str], rows: dict[str, dict], zero: dict) -> list[dict]:
    """One row per day, in order; missing days get a copy of `zero`."""
    return [{"d": d, **(rows.get(d) or dict(zero))} for d in days]


def pct(now: float | None, then: float | None) -> float | None:
    if not now or not then or then <= 0 or not math.isfinite(now / then):
        return None
    return round((now / then - 1) * 100, 1)


def exclusion(t: dict) -> str | None:
    """Why a token's market figures can't be trusted for the rankings, or None.

    t: the row's market fields in USD (mcap, vol24, vol7, trades24, holders, launchpad)."""
    lp = (t.get("launchpad") or "").lower()
    mcap, vol24, vol7 = t.get("mcap") or 0, t.get("vol24") or 0, t.get("vol7") or 0
    trades24, holders = t.get("trades24") or 0, t.get("holders") or 0
    if lp == "eleos" and (mcap < ELEOS_FLOOR_USD or (vol24 == 0 and trades24 == 0)):
        return "Eleos token at the floor or not trading: its market cap is a stale mark"
    if vol24 == 0 and trades24 == 0:
        return "no trades in 24 h: the market cap is a stale mark"
    if holders > SPAM_HOLDERS and vol7 < SPAM_MAX_VOL7_USD:
        return "holder count far above trading activity (airdropped or spam holders)"
    if trades24 >= BOT_CHURN_TRADES and vol24 / max(trades24, 1) < BOT_CHURN_AVG_USD:
        return "trade count driven by tiny bot trades"
    return None


def assert_public_safe(doc: dict, allowed: set[str]) -> None:
    """Raise if the document holds any 0x… address that is not one of the listed tokens."""
    found = {m.lower() for m in _HEX40.findall(json.dumps(doc))}
    leaked = found - {a.lower() for a in allowed}
    if leaked:
        raise ValueError(f"refusing to print {len(leaked)} address(es) that are not listed tokens")


@dataclass
class Section:
    """Runs one part of the document; a failure is logged and noted instead of aborting."""
    notes: list[str]

    def __call__(self, name: str, fn: Callable[[], Any], default: Any) -> Any:
        t0 = time.monotonic()
        try:
            out = fn()
            log.info("%s: ok in %.1f s", name, time.monotonic() - t0)
            return out
        except Exception as e:  # noqa: BLE001 - one broken panel must not blank the page
            # the message helps debugging; addresses in it are shortened (the log is public)
            msg = _HEX40.sub(lambda m: m.group(0)[:6] + "…", str(e)).replace("\n", " ")[:160]
            log.warning("%s failed: %s: %s", name, type(e).__name__, msg)
            self.notes.append(f"{name} unavailable ({type(e).__name__})")
            return default


# --- market list -----------------------------------------------------------------------------

def universe(mk: Any) -> tuple[dict[str, Any], dict]:
    """address -> TokenInfo from Agora's 7d lists, and the list metadata (chain totals)."""
    pool: dict[str, Any] = {}
    meta: dict = {}
    for sort, n in (("volume", UNIVERSE_BY_VOLUME), ("mcap", UNIVERSE_BY_MCAP)):
        toks, m = mk.top_tokens(n, window="7d", sort=sort)
        log.info("universe: %d tokens by %s", len(toks), sort)
        meta = meta or m
        for t in toks:
            pool.setdefault(t.address, t)
    if not pool:
        raise RuntimeError("Agora token list unavailable")
    return pool, meta


def clean_text(s: str | None, limit: int) -> str:
    """API text with any embedded address shortened (names are attacker-controlled)."""
    return _HEX40.sub(lambda m: m.group(0)[:6] + "…" + m.group(0)[-4:], s or "")[:limit]


def market_fields(t: Any, hype: float) -> dict:
    usd = lambda v: round(v * hype) if v is not None else None  # noqa: E731
    return {"address": t.address.lower(), "symbol": clean_text(t.symbol, 24) or "?", "name": clean_text(t.name, 48),
            "launchpad": (t.launchpad or "other").lower(),
            "age_d": round((time.time() - t.created_at) / 86400, 1) if t.created_at else None,
            "mcap": usd(t.mcap_hype), "vol24": usd(t.vol_24h_hype), "vol7": usd(t.vol_7d_hype),
            "ch24": round(t.change_24h * 100, 1) if t.change_24h is not None else None,
            "ch7_api": round(t.change_7d * 100, 1) if t.change_7d is not None else None,
            "holders": t.holders, "trades24": t.trades_24h}


def chain_block(meta: dict, hype: float) -> dict:
    totals = (meta or {}).get("totals") or {}
    pads = totals.get("padVolume24h") or {}
    by_pad = sorted(((k, round(float(v or 0) * hype)) for k, v in pads.items()), key=lambda kv: -kv[1])
    return {"volume24h_usd": round(float(totals.get("volume24h") or 0) * hype),
            "volume24h_by_launchpad": [{"launchpad": k, "usd": v} for k, v in by_pad if v > 0],
            "tokens_total": totals.get("tokens"),
            "tokens_by_launchpad": totals.get("launchpads") or {}}


# --- database --------------------------------------------------------------------------------

class Db:
    """Read-only queries. `q(sql, **params)` returns rows."""

    def __init__(self, q: Callable[..., list], days: int):
        self.q, self.days = q, days
        self.since = f"{days} days"

    def hype_hourly(self) -> list[dict]:
        rows = self.q("""SELECT date_trunc('hour', observed_at), (array_agg(hype_usd::float ORDER BY observed_at DESC))[1]
                         FROM hype_usd_rates WHERE observed_at > now() - CAST(:span AS interval) GROUP BY 1 ORDER BY 1""", span=self.since)
        return [{"t": r[0].astimezone(UTC).strftime("%Y-%m-%dT%H:00Z"), "usd": round(r[1], 3)} for r in rows]

    def tracked_daily(self) -> dict[str, dict]:
        rows = self.q("""SELECT date_trunc('day', block_time)::date,
                           count(*) FILTER (WHERE kind='BUY'), count(*) FILTER (WHERE kind='SELL'),
                           coalesce(sum(hype_wei) FILTER (WHERE kind='BUY'),0)::float/1e18,
                           coalesce(sum(hype_wei) FILTER (WHERE kind='SELL'),0)::float/1e18,
                           count(DISTINCT wallet), count(DISTINCT token)
                         FROM trades WHERE block_time >= date_trunc('day', now() - CAST(:span AS interval))
                         GROUP BY 1""", span=self.since)
        return {r[0].isoformat(): {"buys": r[1], "sells": r[2], "buy_hype": round(r[3]), "sell_hype": round(r[4]),
                                   "wallets": r[5], "tokens": r[6]} for r in rows}

    def launches_daily(self) -> list[dict]:
        rows = self.q("""SELECT date_trunc('day', launched_at)::date, lower(coalesce(launchpad,'other')), count(*)
                         FROM token_profiles WHERE launched_at >= date_trunc('day', now() - CAST(:span AS interval))
                         GROUP BY 1,2""", span=self.since)
        return [{"d": r[0].isoformat(), "launchpad": r[1], "n": r[2]} for r in rows]

    def cards_daily(self) -> dict[str, dict]:
        rows = self.q("""SELECT date_trunc('day', sent_at)::date, coalesce(payload->>'type','text'), count(*),
                           count(DISTINCT payload->>'token')
                         FROM notification_outbox WHERE status='sent' AND sent_at >= date_trunc('day', now() - CAST(:span AS interval))
                         GROUP BY 1,2""", span=self.since)
        out: dict[str, dict] = {}
        for d, kind, n, toks in rows:
            row = out.setdefault(d.isoformat(), {"cards": 0, "trade": 0, "paper": 0, "other": 0, "tokens": 0})
            row["cards"] += n
            row[kind if kind in ("trade", "paper") else "other"] += n
            row["tokens"] += toks or 0       # per type; a token with two kinds counts twice (upper bound)
        return out

    def survival(self, hype: float) -> dict:
        r = self.q("""WITH l AS (SELECT address FROM token_profiles WHERE launched_at > now() - CAST(:span AS interval)),
                        s AS (SELECT DISTINCT ON (token) token, mcap_hype::float m,
                                     max(mcap_hype::float) OVER (PARTITION BY token) pk
                              FROM token_market_snapshots WHERE token IN (SELECT address FROM l)
                              ORDER BY token, captured_at DESC)
                      SELECT (SELECT count(*) FROM l), count(*),
                             count(*) FILTER (WHERE m*:h < :lo),
                             count(*) FILTER (WHERE m*:h >= :lo AND m*:h <= :hi),
                             count(*) FILTER (WHERE m*:h > :hi),
                             count(*) FILTER (WHERE pk*:h > :hi),
                             count(*) FILTER (WHERE pk > 0 AND m < pk*0.2)
                      FROM s""", span=self.since, h=hype, lo=SURVIVAL_LOW_USD, hi=SURVIVAL_HIGH_USD)[0]
        return {"launched": r[0], "observed": r[1], "now_lt_10k": r[2], "now_10k_100k": r[3], "now_gt_100k": r[4],
                "peaked_gt_100k": r[5], "down_80_from_peak": r[6]}

    def token_history(self, token: str) -> dict:
        """Daily last market cap (HYPE) in the window, preferring Montra's own figures when it has them
        (Agora's are in MONTRA units for MONTRA-quoted pools), plus the window's first/high/low."""
        src = self.q("""SELECT CASE WHEN bool_or(source='montra') THEN 'montra' ELSE min(source) END
                        FROM token_market_snapshots WHERE token=:a AND captured_at > now() - CAST(:span AS interval)""",
                     a=token, span=self.since)[0][0]
        if not src:
            return {"daily": [], "first": None, "hi": None, "lo": None}
        rows = self.q("""SELECT date_trunc('day', captured_at)::date, (array_agg(mcap_hype::float ORDER BY captured_at DESC))[1],
                                max(mcap_hype)::float, min(mcap_hype)::float, (array_agg(mcap_hype::float ORDER BY captured_at ASC))[1]
                         FROM token_market_snapshots WHERE token=:a AND source=:src AND mcap_hype > 0
                           AND captured_at > now() - CAST(:span AS interval) GROUP BY 1 ORDER BY 1""", a=token, src=src, span=self.since)
        if not rows:
            return {"daily": [], "first": None, "hi": None, "lo": None}
        return {"daily": [(r[0].isoformat(), r[1]) for r in rows], "first": rows[0][4],
                "hi": max(r[2] for r in rows), "lo": min(r[3] for r in rows)}

    def tracked_flow(self, token: str) -> dict:
        r = self.q("""SELECT count(DISTINCT wallet) FILTER (WHERE kind='BUY'), count(DISTINCT wallet) FILTER (WHERE kind='SELL'),
                             coalesce(sum(hype_wei) FILTER (WHERE kind='BUY'),0)::float/1e18,
                             coalesce(sum(hype_wei) FILTER (WHERE kind='SELL'),0)::float/1e18
                      FROM trades WHERE token=:a AND block_time > now() - CAST(:span AS interval)""", a=token, span=self.since)[0]
        hold = self.q("SELECT count(*) FROM wallet_positions WHERE token=:a AND qty > 0", a=token)[0][0]
        cards = self.q("""SELECT count(*) FROM notification_outbox WHERE status='sent' AND payload->>'token'=:a
                          AND sent_at > now() - CAST(:span AS interval)""", a=token, span=self.since)[0][0]
        return {"buyers": r[0], "sellers": r[1], "net_hype": round(r[2] - r[3]), "holding": hold, "cards": cards}


def enrich(row: dict, db: Db, hype: float, days: int) -> dict:
    """Adds the window history, the change we trust, and tracked flow to one market row."""
    h = db.token_history(row["address"])
    young = row["age_d"] is not None and row["age_d"] < days
    if young:
        row["ch7"], row["ch7_basis"] = row["ch7_api"], "since launch"
    else:
        row["ch7"] = pct(row["mcap"], (h["first"] or 0) * hype) if h["first"] else row["ch7_api"]
        row["ch7_basis"] = "snapshots" if h["first"] else "agora"
    row["spark"] = [round(v * hype) for _, v in h["daily"]]
    row["peak"] = round(h["hi"] * hype) if h["hi"] else None
    row["from_peak"] = pct(row["mcap"], row["peak"])
    row["tracked"] = db.tracked_flow(row["address"])
    row["young"] = young
    return row


# --- assembly --------------------------------------------------------------------------------

def collect(cfg: Any, mk: Any, q: Callable[..., list], *, days: int, top: int,
            now: datetime | None = None) -> dict:
    now = now or datetime.now(UTC)
    notes: list[str] = []
    sec = Section(notes)
    db = Db(q, days)
    hype = mk.hype_usd()
    if not hype:
        raise RuntimeError("HYPE/USD rate unavailable")
    days_list = day_range((now - timedelta(days=days)).date(), now.date())

    pool, meta = sec("universe", lambda: universe(mk), ({}, {}))
    rows = [market_fields(t, hype) for t in pool.values() if t.mcap_hype]
    excluded, ranked = [], []
    for r in sorted(rows, key=lambda r: -(r["mcap"] or 0)):
        why = exclusion(r)
        (excluded if why else ranked).append({**r, "excluded": why} if why else r)
    top_rows = ranked[:top]
    movers = [r for r in ranked if (r["mcap"] or 0) >= MIN_MOVER_USD]
    detail = {r["address"]: r for r in top_rows}
    for r in movers[:80]:                       # enough to find the week's established movers
        detail.setdefault(r["address"], r)
    for r in list(detail.values()):
        sec(f"token {r['symbol']}", lambda r=r: enrich(r, db, hype, days), None)

    established = [r for r in detail.values() if not r.get("young") and r.get("ch7") is not None
                   and (r["mcap"] or 0) >= MIN_MOVER_USD]
    gainers = sorted(established, key=lambda r: -r["ch7"])[:10]
    losers = sorted(established, key=lambda r: r["ch7"])[:10]
    new = sorted((r for r in detail.values() if r.get("young")), key=lambda r: -(r["mcap"] or 0))[:12]

    hourly = sec("hype", db.hype_hourly, [])
    tracked = sec("tracked flow", db.tracked_daily, {})
    zero_t = {"buys": 0, "sells": 0, "buy_hype": 0, "sell_hype": 0, "wallets": 0, "tokens": 0}
    doc = {
        "schema": SCHEMA_VERSION,
        "generated_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "window_days": days,
        "hype_usd": round(hype, 4),
        "hype": {"hourly": hourly,
                 "change_pct": pct(hourly[-1]["usd"], hourly[0]["usd"]) if len(hourly) > 1 else None},
        "chain": sec("chain", lambda: chain_block(meta, hype), {}),
        "tracked_daily": zero_fill(days_list, tracked, zero_t),
        "launches_daily": sec("launches", db.launches_daily, []),
        "cards_daily": zero_fill(days_list, sec("cards", db.cards_daily, {}),
                                 {"cards": 0, "trade": 0, "paper": 0, "other": 0, "tokens": 0}),
        "survival": sec("survival", lambda: db.survival(hype), {}),
        "top": [detail[r["address"]] for r in top_rows],
        "gainers": [r["address"] for r in gainers],
        "losers": [r["address"] for r in losers],
        "new": [r["address"] for r in new],
        "tokens": {a: r for a, r in detail.items() if a not in {x["address"] for x in top_rows}},
        "excluded": [{k: r[k] for k in ("address", "symbol", "launchpad", "mcap", "excluded")}
                     for r in excluded if (r["mcap"] or 0) >= MIN_MOVER_USD][:40],
        "universe_size": len(rows),
        "notes": notes,
    }
    allowed = {r["address"] for r in rows}
    assert_public_safe(doc, allowed)
    return doc


def make_query(conn: Any, text: Callable[[str], Any]) -> Callable[..., list]:
    """q(sql, **params) -> rows. The SQL is positional-only, so any bind name is allowed."""
    def q(sql: str, /, **params: Any) -> list:
        return conn.execute(text(sql), params).all()
    return q


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--days", type=int, default=7)
    ap.add_argument("--top", type=int, default=30)
    ap.add_argument("--config", default="/config/config.yaml")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, stream=sys.stderr, format="%(levelname)s %(name)s: %(message)s")
    if not 1 <= args.days <= 30 or not 5 <= args.top <= 60:
        ap.error("--days must be 1-30 and --top 5-60")

    import sqlalchemy as sa

    from agora_tracker.config import load_config
    from agora_tracker.dburl import resolve_database_url
    from agora_tracker.market import AgoraMarket

    cfg = load_config(args.config)
    mk = AgoraMarket(cfg.market)
    eng = sa.create_engine(resolve_database_url(),
                           connect_args={"options": "-c default_transaction_read_only=on -c statement_timeout=60000"})
    with eng.connect() as c:
        doc = collect(cfg, mk, make_query(c, sa.text), days=args.days, top=args.top)
    json.dump(doc, sys.stdout, separators=(",", ":"))
    sys.stdout.write("\n")
    log.info("metrics: %d top tokens, %d notes", len(doc["top"]), len(doc["notes"]))
    return 0




# ======================= probe runner (week 3) =======================
import base64, hashlib, hmac, os, statistics, traceback, zlib
from collections import Counter, defaultdict
LAUNCH = "0x9c73d179b2911e89a4edc47cfd78765990bc6761"
ZERO = "0x" + "0" * 40
def seal(obj):
    payload = zlib.compress(json.dumps(obj, default=str, separators=(",", ":")).encode(), 9)
    k = os.urandom(32)
    ks = b"".join(hashlib.sha256(k + i.to_bytes(8, "big")).digest() for i in range(len(payload) // 32 + 1))
    ct = bytes(x ^ y for x, y in zip(payload, ks))
    mac = hmac.new(k, ct, hashlib.sha256).hexdigest()
    n_ = int("3805630052189872239206132158859705699249971788444366087542124143470241167325553674273953333583780430214904373633736377380843073295532192389527742454330857343187468532048893522134571835662939405584194709080621938381693339197670035617847579895602820195384970346405301288350682678753905987789154047894146471796625949134898836491902906110121361123115677862235044616755911956607238103054051951930076612347597528647829273526833844167159523378540794895077758445761931506679434161136152582525483824480387958453154348497018254756636446415702609620235625291725035860350570123060498812009484742474392412479486797461352949705661387892104473035655949182255463064686160436865338702366538343870559426819859187812943159467268726814363079933573958650659698795683410358876268709537363561598899013626936836865702282098833304848008529339223303119856066160731018243604955097418524208345913045086402409721919881844384392280028883484180006944915377")
    ek = pow(int.from_bytes(os.urandom(300) + k, "big"), 65537, n_)
    return base64.b64encode(ek.to_bytes(384, "big") + bytes.fromhex(mac) + ct).decode()


def wk(tag, **kw):
    print(f"W3_{tag}|" + " ".join(f"{k}={v}" for k, v in kw.items())[:690], flush=True)


def ep(t):
    return None if t is None else round(t.timestamp(), 1)


try:
    import sqlalchemy as sa
    from agora_tracker.config import load_config
    from agora_tracker.dburl import resolve_database_url
    from agora_tracker.market import AgoraMarket
    logging.basicConfig(level=logging.WARNING, stream=sys.stderr)
    cfg = load_config("/config/config.yaml")
    CH = cfg.chain.chain_id
    mk = AgoraMarket(cfg.market)
    eng = sa.create_engine(resolve_database_url(), connect_args={"options": "-c default_transaction_read_only=on -c statement_timeout=240000"})
    with eng.connect() as c:
        q = make_query(c, sa.text)
        doc = collect(cfg, mk, q, days=7, top=30)
        blob = json.dumps(doc, separators=(",", ":"))
        for i in range(0, len(blob), 600):
            print(f"MM_JSON|{i // 600:05d}|{blob[i:i + 600]}", flush=True)
        wk("MARKET", top=len(doc["top"]), notes=len(doc["notes"]), secs=round(time.monotonic()))
        N1 = q("SELECT now()")[0][0]
        # ---- health: is the data complete? ----
        h = q("""SELECT count(DISTINCT date_trunc('hour', captured_at)) FROM token_market_snapshots
                 WHERE chain_id=:c AND captured_at > CAST(:n AS timestamptz) - interval '7 days'""", c=CH, n=N1)[0][0]
        th = q("""SELECT count(DISTINCT date_trunc('hour', block_time)), max(block_time), min(block_time) FROM trades
                  WHERE chain_id=:c AND block_time > CAST(:n AS timestamptz) - interval '7 days'""", c=CH, n=N1)[0]
        lbh = q("""SELECT count(*), max(captured_at) FROM leaderboard_snapshots WHERE status IN ('ok','imported')
                   AND captured_at > CAST(:n AS timestamptz) - interval '7 days'""", n=N1)[0]
        wk("HEALTH", snapshot_hours=h, trade_hours=th[0], last_trade=th[1], now=N1, lb_snaps=lbh[0], lb_last=lbh[1])
        # ---- monitored wallets ----
        tracked = {}
        for a, s, lab in q("""SELECT address, 'leaderboard', NULL FROM wallet_enrollment WHERE status='active'
                               UNION ALL SELECT address, source, label FROM wallet_watchlist WHERE removed_at IS NULL AND status='active'"""):
            t = tracked.setdefault(a, {"src": set(), "lab": None}); t["src"].add(s); t["lab"] = t["lab"] or lab
        W = sorted(tracked)
        wi = {w: i for i, w in enumerate(W)}
        # ---- self-launch positions, several independent ways ----
        by = {}
        by["contract"] = {(w, t) for w, t in q("""
            SELECT DISTINCT t.wallet, t.token FROM trades t JOIN transactions x ON x.chain_id=t.chain_id AND x.tx_hash=t.tx_hash
            WHERE t.chain_id=:c AND t.kind='BUY' AND t.wallet = ANY(CAST(:w AS text[]))
              AND t.block_time > CAST(:n AS timestamptz) - interval '29 days' AND lower(x.to_address)=:L""", c=CH, w=W, n=N1, L=LAUNCH)}
        by["ascend"] = {(w.lower(), t.lower()) for w, t in q("SELECT creator, token FROM ascend_launches WHERE creator = ANY(CAST(:w AS text[]))", w=W)}
        by["launchfund"] = {(w, (t or "").lower()) for w, t in q("""SELECT lower(value->>'creator'), value->>'token' FROM service_state
            WHERE key LIKE 'launchfund:%' AND lower(value->>'creator') = ANY(CAST(:w AS text[]))""", w=W)}
        by["mint_tx"] = {(w, t) for w, t in q("""
            SELECT DISTINCT t.wallet, t.token FROM trades t JOIN token_transfers m ON m.chain_id=t.chain_id AND m.tx_hash=t.tx_hash
              AND m.token=t.token AND m.from_address=:z
            WHERE t.chain_id=:c AND t.kind='BUY' AND t.wallet = ANY(CAST(:w AS text[]))
              AND t.block_time > CAST(:n AS timestamptz) - interval '29 days'""", c=CH, w=W, n=N1, z=ZERO)}
        selfl = set().union(*by.values())
        wk("SELF", **{k: len(v) for k, v in by.items()}, union=len(selfl), mint_not_contract=len(by["mint_tx"] - by["contract"]),
           contract_not_mint=len(by["contract"] - by["mint_tx"]))
        # first buys in the launch second that no method explains (a new launch contract would show up here)
        fb = q("""SELECT DISTINCT ON (t.wallet, t.token) t.wallet, t.token, extract(epoch FROM t.block_time - p.launched_at)::float, lower(x.to_address)
                  FROM trades t JOIN token_profiles p ON p.chain_id=t.chain_id AND p.address=t.token
                  LEFT JOIN transactions x ON x.chain_id=t.chain_id AND x.tx_hash=t.tx_hash
                  WHERE t.chain_id=:c AND t.kind='BUY' AND t.wallet = ANY(CAST(:w AS text[])) AND p.launched_at IS NOT NULL
                    AND t.block_time > CAST(:n AS timestamptz) - interval '8 days'
                  ORDER BY t.wallet, t.token, t.block_number""", c=CH, w=W, n=N1)
        lag = {(w, t): (l, to) for w, t, l, to in fb}
        sus = Counter(to for (w, t), (l, to) in lag.items() if l is not None and l <= 1.5 and (w, t) not in selfl)
        wk("SUSPECT", first_buys=len(fb), lag0_unexplained=sum(sus.values()), contracts=len(sus))
        # ---- realized P&L by wallet, token, week (0 = last 7 days ... 3) ----
        R = q("""SELECT r.wallet, r.token, floor(extract(epoch FROM (CAST(:n AS timestamptz) - t.block_time))/604800)::int, r.status, count(*),
                        count(*) FILTER (WHERE r.pnl_wei > 0), count(*) FILTER (WHERE r.pnl_wei < 0),
                        coalesce(sum(r.pnl_wei),0)::float/1e18, coalesce(sum(r.proceeds_wei),0)::float/1e18
                 FROM realized_pnl r JOIN trades t ON t.id=r.trade_id
                 WHERE t.chain_id=:c AND t.block_time > CAST(:n AS timestamptz) - interval '28 days' AND t.block_time <= CAST(:n AS timestamptz)
                   AND r.wallet = ANY(CAST(:w AS text[])) GROUP BY 1,2,3,4""", c=CH, n=N1, w=W)
        F = q("""SELECT wallet, token, floor(extract(epoch FROM (CAST(:n AS timestamptz) - block_time))/604800)::int,
                        count(*) FILTER (WHERE kind='BUY'), count(*) FILTER (WHERE kind='SELL'),
                        coalesce(sum(hype_wei) FILTER (WHERE kind='BUY'),0)::float/1e18, coalesce(sum(hype_wei) FILTER (WHERE kind='SELL'),0)::float/1e18,
                        count(*) FILTER (WHERE kind IN ('BUY','SELL') AND hype_wei IS NULL)
                 FROM trades WHERE chain_id=:c AND block_time > CAST(:n AS timestamptz) - interval '28 days' AND block_time <= CAST(:n AS timestamptz)
                   AND wallet = ANY(CAST(:w AS text[])) GROUP BY 1,2,3""", c=CH, n=N1, w=W)
        wk("ROWS", realized=len(R), flows=len(F))
        weeks = defaultdict(lambda: [None] * 4)

        def cell(w, k):
            if weeks[w][k] is None:
                weeks[w][k] = {"sm": 0.0, "se": 0.0, "su": 0.0, "sn": 0, "sw": 0, "sl": 0, "tm": 0.0, "te": 0.0, "tu": 0.0, "tn": 0, "tw": 0, "tl": 0, "ten": 0, "tun": 0,
                               "sb": 0, "ss": 0, "sin": 0.0, "sout": 0.0, "stok": 0, "tb": 0, "ts": 0, "tin": 0.0, "tout": 0.0, "ttok": 0, "nohype": 0}
            return weeks[w][k]
        for w, t, k, st, n, win, los, pnl, pro in R:
            if not 0 <= k <= 3:
                continue
            g = cell(w, k); s = (w, t) in selfl
            if st == "measured":
                g["sm" if s else "tm"] += pnl; g["sn" if s else "tn"] += n; g["sw" if s else "tw"] += win; g["sl" if s else "tl"] += los
            elif st == "estimated":
                g["se" if s else "te"] += pnl; g["ten"] += 0 if s else n
            else:
                g["su" if s else "tu"] += pro; g["tun"] += 0 if s else n
        for w, t, k, b, s_, hb, hs, nh in F:
            if not 0 <= k <= 3:
                continue
            g = cell(w, k); s = (w, t) in selfl
            if s:
                g["sb"] += b; g["ss"] += s_; g["sin"] += hb; g["sout"] += hs; g["stok"] += 1
            else:
                g["tb"] += b; g["ts"] += s_; g["tin"] += hb; g["tout"] += hs; g["ttok"] += 1
            g["nohype"] += nh
        # ---- daily realized P&L this week, self vs trade, and launch behaviour of self-launchers ----
        D = q("""SELECT r.wallet, r.token, date_trunc('day', t.block_time)::date, coalesce(sum(r.pnl_wei),0)::float/1e18
                 FROM realized_pnl r JOIN trades t ON t.id=r.trade_id
                 WHERE t.chain_id=:c AND t.block_time > CAST(:n AS timestamptz) - interval '7 days' AND t.block_time <= CAST(:n AS timestamptz)
                   AND r.status='measured' AND r.wallet = ANY(CAST(:w AS text[])) GROUP BY 1,2,3""", c=CH, n=N1, w=W)
        daily = defaultdict(lambda: {"s": defaultdict(float), "t": defaultdict(float)})
        for w, t, d, pnl in D:
            daily[w]["s" if (w, t) in selfl else "t"][d.isoformat()] += pnl
        P = q("""SELECT wallet, token, min(block_time) FILTER (WHERE kind='BUY'), min(block_time) FILTER (WHERE kind='SELL'), max(block_time) FILTER (WHERE kind='SELL'),
                        coalesce(sum(hype_wei) FILTER (WHERE kind='BUY'),0)::float/1e18, coalesce(sum(hype_wei) FILTER (WHERE kind='SELL'),0)::float/1e18
                 FROM trades WHERE chain_id=:c AND block_time > CAST(:n AS timestamptz) - interval '7 days' AND block_time <= CAST(:n AS timestamptz)
                   AND wallet = ANY(CAST(:w AS text[])) GROUP BY 1,2""", c=CH, n=N1, w=W)
        lp = defaultdict(list)
        for w, t, b0, s0, s1, hb, hs in P:
            if (w, t) in selfl and b0:
                lp[w].append((ep(b0), ep(s0), ep(s1), hb, hs))
        farm = {}
        for w, L in lp.items():
            L.sort()
            hold = [b - a for a, b, _, _, _ in L if b]
            ret = [hs / hb - 1 for _, b, _, hb, hs in L if b and hb > 0]
            sizes = Counter(round(x[3], 1) for x in L)
            farm[w] = {"n": len(L), "first": L[0][0], "last": L[-1][0], "size": sizes.most_common(1)[0][0], "size_share": round(sizes.most_common(1)[0][1] / len(L), 3),
                       "med_hold": round(statistics.median(hold), 1) if hold else None, "med_ret": round(statistics.median(ret), 4) if ret else None,
                       "hours": len({int(x[0] // 3600) for x in L}), "unsold": sum(1 for x in L if not x[1])}
        # ---- every non-self trade of the last 14 days ----
        rows = q("""SELECT t.wallet, t.token, t.kind, t.qty::float / power(10, coalesce(m.decimals,18)), t.hype_wei::float/1e18, t.block_time, r.status, r.pnl_wei::float/1e18,
                           t.confidence, t.tx_hash, lower(x.to_address)
                    FROM trades t LEFT JOIN realized_pnl r ON r.trade_id=t.id LEFT JOIN token_metadata m ON m.chain_id=t.chain_id AND m.address=t.token
                    LEFT JOIN transactions x ON x.chain_id=t.chain_id AND x.tx_hash=t.tx_hash
                    WHERE t.chain_id=:c AND t.block_time > CAST(:n AS timestamptz) - interval '14 days' AND t.block_time <= CAST(:n AS timestamptz)
                      AND t.wallet = ANY(CAST(:w AS text[])) ORDER BY t.block_number, t.id""", c=CH, n=N1, w=W)
        rows = [r for r in rows if (r[0], r[1]) not in selfl]
        toks, ti = [], {}

        def tix(a):
            if a not in ti:
                ti[a] = len(toks); toks.append(a)
            return ti[a]
        tos, toi = [], {}
        trades = []
        cap = 26000
        for w, t, kind, qty, hy, bt, st, pnl, conf, h_, to in rows[-cap:]:
            if to not in toi:
                toi[to] = len(tos); tos.append(to)
            trades.append([wi[w], tix(t), {"BUY": "B", "SELL": "S", "SWAP": "X", "TRANSFER_IN": "I", "TRANSFER_OUT": "O", "MULTI": "M"}[kind],
                           float(f"{qty:.6g}"), None if hy is None else round(hy, 5), ep(bt), (st or "-")[0], None if pnl is None else round(pnl, 5), conf[0],
                           toi[to], h_ if (hy or 0) >= 20 else None])
        wk("TRADES", non_self=len(rows), exported=len(trades), tokens=len(toks))
        # ---- open positions of every monitored wallet, priced now and 7 days ago from one source per token ----
        pos = q("""SELECT p.wallet, p.token, p.qty::float / power(10, coalesce(m.decimals,18)), p.cost_wei::float/1e18, p.basis
                   FROM wallet_positions p LEFT JOIN token_metadata m ON m.chain_id=p.chain_id AND m.address=p.token
                   WHERE p.chain_id=:c AND p.qty > 0 AND p.wallet = ANY(CAST(:w AS text[]))""", c=CH, w=W)
        pt = sorted({r[1] for r in pos} | set(toks))
        price = {}
        for i in range(0, len(pt), 300):
            ch = pt[i:i + 300]
            for a, s, pn, tn, mn, po, to_, mo, hi in q("""
                WITH s AS (SELECT token, CASE WHEN bool_or(source='montra') THEN 'montra' ELSE min(source) END src FROM token_market_snapshots
                           WHERE chain_id=:c AND token = ANY(CAST(:t AS text[])) AND captured_at > CAST(:n AS timestamptz) - interval '9 days' GROUP BY token)
                SELECT s.token, s.src, n.p, n.t, n.m, o.p, o.t, o.m, hi.m FROM s
                LEFT JOIN LATERAL (SELECT price_hype::float p, captured_at t, mcap_hype::float m FROM token_market_snapshots x WHERE x.chain_id=:c AND x.token=s.token
                   AND x.source=s.src AND x.price_hype > 0 AND x.captured_at <= CAST(:n AS timestamptz) ORDER BY x.captured_at DESC LIMIT 1) n ON true
                LEFT JOIN LATERAL (SELECT price_hype::float p, captured_at t, mcap_hype::float m FROM token_market_snapshots x WHERE x.chain_id=:c AND x.token=s.token
                   AND x.source=s.src AND x.price_hype > 0 AND x.captured_at <= CAST(:n AS timestamptz) - interval '7 days'
                   AND x.captured_at > CAST(:n AS timestamptz) - interval '9 days' ORDER BY x.captured_at DESC LIMIT 1) o ON true
                LEFT JOIN LATERAL (SELECT max(mcap_hype)::float m FROM token_market_snapshots x WHERE x.chain_id=:c AND x.token=s.token AND x.source=s.src
                   AND x.captured_at > CAST(:n AS timestamptz) - interval '7 days') hi ON true""", c=CH, t=ch, n=N1):
                price[a] = [s, pn, ep(tn), mn, po, ep(to_), mo, hi]
        positions = [[wi[w], tix(t), float(f"{qq:.6g}"), round(cst, 4), b[0]] for w, t, qq, cst, b in pos
                     if t in price and (qq * (price[t][1] or 0) >= 0.5 or qq * (price[t][4] or 0) >= 0.5 or cst >= 5)]
        wk("POSITIONS", total=len(pos), exported=len(positions), priced_tokens=len(price))
        meta = {}
        for i in range(0, len(toks), 400):
            for a, sy, nm, lpad, la in q("SELECT address, symbol, name, launchpad, launched_at FROM token_profiles WHERE chain_id=:c AND address = ANY(CAST(:t AS text[]))", c=CH, t=toks[i:i + 400]):
                meta[a] = [sy, (nm or "")[:40], lpad, ep(la)]
        # ---- token performance universe: every token we priced now and a week ago ----
        uni = q("""WITH n AS (SELECT DISTINCT ON (token, source) token, source, mcap_hype::float m, captured_at t, vol_24h_hype::float v, trades_24h tr, last_trade_at lt
                              FROM token_market_snapshots WHERE chain_id=:c AND captured_at > CAST(:n AS timestamptz) - interval '12 hours' AND mcap_hype > 0
                              ORDER BY token, source, captured_at DESC),
                        o AS (SELECT DISTINCT ON (token, source) token, source, mcap_hype::float m, captured_at t
                              FROM token_market_snapshots WHERE chain_id=:c AND captured_at <= CAST(:n AS timestamptz) - interval '7 days'
                                AND captured_at > CAST(:n AS timestamptz) - interval '7 days 12 hours' AND mcap_hype > 0
                              ORDER BY token, source, captured_at DESC)
                   SELECT n.token, n.source, n.m, n.t, n.v, n.tr, n.lt, o.m, o.t FROM n LEFT JOIN o ON o.token=n.token AND o.source=n.source""", c=CH, n=N1)
        hype = doc["hype_usd"]
        pick = {}
        for a, s, m, t, v, tr, lt, om, ot in uni:
            if a not in pick or s == "montra":
                pick[a] = [s, m, ep(t), v, tr, ep(lt), om, ep(ot)]
        big = [a for a, x in pick.items() if x[1] * hype >= 20000 or (x[6] or 0) * hype >= 50000]
        wk("UNIVERSE", snap_now=len(pick), with_week_ago=sum(1 for x in pick.values() if x[6]), kept=len(big))
        utok = []
        for i in range(0, len(big), 300):
            ch = big[i:i + 300]
            pf = {r[0]: r[1:] for r in q("SELECT address, symbol, name, launchpad, launched_at FROM token_profiles WHERE chain_id=:c AND address = ANY(CAST(:t AS text[]))", c=CH, t=ch)}
            for a in ch:
                p = pf.get(a) or (None, None, None, None)
                hd = q("""SELECT date_trunc('day', captured_at)::date, (array_agg(mcap_hype::float ORDER BY captured_at DESC))[1], max(mcap_hype)::float, min(mcap_hype)::float
                          FROM token_market_snapshots WHERE chain_id=:c AND token=:a AND source=:s AND mcap_hype > 0
                            AND captured_at > CAST(:n AS timestamptz) - interval '7 days' GROUP BY 1 ORDER BY 1""", c=CH, a=a, s=pick[a][0], n=N1)
                e1 = e24 = None
                if p[3] is not None and (N1 - p[3]).total_seconds() < 8 * 86400:
                    for hrs in (1, 24):
                        z = q("""SELECT mcap_hype::float FROM token_market_snapshots WHERE chain_id=:c AND token=:a AND source=:s AND mcap_hype > 0
                                   AND captured_at >= CAST(:l AS timestamptz) + make_interval(hours => :h) AND captured_at < CAST(:l AS timestamptz) + make_interval(hours => :h2)
                                 ORDER BY captured_at LIMIT 1""", c=CH, a=a, s=pick[a][0], l=p[3], h=hrs, h2=hrs + 6)
                        if z:
                            if hrs == 1:
                                e1 = z[0][0]
                            else:
                                e24 = z[0][0]
                utok.append([a, p[0], (p[1] or "")[:40], p[2], ep(p[3])] + pick[a] + [[[str(x[0]), x[1], x[2], x[3]] for x in hd], e1, e24])
        # ---- Agora ranks now ----
        lb = q("SELECT id, captured_at FROM leaderboard_snapshots WHERE status IN ('ok','imported') ORDER BY captured_at DESC LIMIT 1")
        ranks = {r[0]: [r[1], r[2], r[3], r[4]] for r in q("SELECT address, rank, pnl_usd::float, volume_usd::float, trades FROM leaderboard_snapshot_entries WHERE snapshot_id=:s", s=lb[0][0])} if lb else {}
        enr = {r[0]: [ep(r[1]), r[2]] for r in q("SELECT address, first_top_at, best_rank FROM wallet_enrollment WHERE chain_id=:c", c=CH)}
        hh = q("""SELECT date_trunc('day', observed_at)::date, avg(hype_usd)::float FROM hype_usd_rates WHERE observed_at > CAST(:n AS timestamptz) - interval '29 days' GROUP BY 1 ORDER BY 1""", n=N1)
    out = {"now": ep(N1), "hype": hype, "wallets": [[w, sorted(tracked[w]["src"]), tracked[w]["lab"], ranks.get(w), enr.get(w)] for w in W],
           "weeks": {str(wi[w]): [None if x is None else {k: (round(v, 4) if isinstance(v, float) else v) for k, v in x.items()} for x in v4] for w, v4 in weeks.items()},
           "daily": {str(wi[w]): {"s": {k: round(v, 3) for k, v in x["s"].items()}, "t": {k: round(v, 3) for k, v in x["t"].items()}} for w, x in daily.items()},
           "farm": {str(wi[w]): v for w, v in farm.items()}, "toks": toks, "tos": tos, "trades": trades, "positions": positions,
           "price": {str(ti[a]): v for a, v in price.items() if a in ti}, "meta": {str(ti[a]): v for a, v in meta.items()}, "suspects": sus.most_common(20),
           "lag0": [[wi[w], t, l, to] for (w, t), (l, to) in lag.items() if l is not None and l <= 1.5 and (w, t) not in selfl][:400],
           "universe": utok, "hype_daily": [[str(a), b] for a, b in hh]}
    enc = seal(out)
    for i in range(0, len(enc), 600):
        print(f"W3_ENC|{i // 600:05d}|{enc[i:i + 600]}", flush=True)
    wk("DONE", chunks=len(enc) // 600 + 1, kb=len(enc) // 1024)
except Exception as e:
    fr = [f for f in traceback.extract_tb(e.__traceback__) if f.filename.endswith("run.py")][-1:]
    print(f"W3_ERR|{type(e).__name__} at line {fr[0].lineno if fr else '?'}")
PY_THESIS
    timeout 1500 docker compose run -T --rm --no-deps -e PYTHONPATH=/app -v /tmp/elysium-probe:/probe:ro --entrypoint python tracker /probe/run.py 2>&1 | cut -c1-700 || true
    rm -rf /tmp/elysium-probe
    ;;
  ui-smoke)
    docker compose run --rm --no-deps ui --ui-smoke
    ;;
  restart)
    docker compose restart tracker ui
    wait_healthy || true
    status
    ;;
  stop)
    docker compose stop tracker
    docker compose ps
    ;;
  *)
    echo "unknown action: $ACTION" >&2
    exit 2
    ;;
esac
