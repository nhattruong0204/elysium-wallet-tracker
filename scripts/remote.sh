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
CARD_REPORT_SRC = r"""
'''Card recap: every token that got a Telegram card in the last few hours, as one markdown table.

Runs on the VPS inside the tracker image. .github/workflows/card-report.yml uploads this file
every 4 hours, runs it with the image's own package and config, and commits the markdown it
prints to the `reports` branch. The database is opened in read-only transactions; nothing is
written, sent or signed. Only the markdown goes to stdout; diagnostics go to stderr.

    python card_report.py [--hours 4] [--until 2026-12-01T08:00:00Z | --until boundary]

`--until boundary` (the default) ends the window at the last 4-hour mark in UTC (00, 04, 08 ...),
so scheduled windows join up even when GitHub starts the job late.
'''
from __future__ import annotations

import argparse
import json
import logging
import sys
import time
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

import sqlalchemy as sa

log = logging.getLogger("card_report")
UTC = timezone.utc
LOCAL = timezone(timedelta(hours=7), "UTC+7")      # the owner's time zone (Bangkok)
STALE_S = 30 * 60                                   # a "now" snapshot older than this is marked
NEAR_S = 20 * 60                                    # card-time snapshot search radius
MONTRA = "https://montramarkets.xyz/token/{}"
JSON_MARK = "<!-- card-report-json -->"        # after the markdown: one line of JSON for the analyst
ALIAS = (0x1111 << 144) + 0x1111               # bridge address alias (funder = creator + ALIAS)
CARD_BUDGET_S = 90.0                           # Montra card reads per run


@dataclass
class Row:
    token: str
    symbol: str = "?"
    launchpad: str | None = None
    launched_at: datetime | None = None
    first_at: datetime | None = None
    first_label: str = ""
    cards: Counter = field(default_factory=Counter)
    mc_card_usd: float | None = None
    ath_usd: float | None = None
    now_usd: float | None = None
    now_age_s: float | None = None
    holding: int = 0
    bought: int = 0


def card_label(p: dict[str, Any]) -> str:
    '''BUY, SELL, CLUSTER, PAPER OPEN ... for one card payload.'''
    ty = str(p.get("type") or "card")
    if ty == "trade":
        return str(p.get("kind") or "TRADE").upper()
    if ty == "paper":
        return ("PAPER " + str(p.get("kind") or "")).strip().upper()
    if ty == "cluster":
        return "STRONG CLUSTER" if p.get("strong") else "CLUSTER"
    return ty.upper()


def fill_price_hype(p: dict[str, Any]) -> float | None:
    '''HYPE per whole token from a trade card's own fill, when it carries one.'''
    try:
        q, hw = int(p.get("qty") or 0), int(p.get("hype_wei") or 0)
        dec = int(p.get("decimals") if p.get("decimals") is not None else 18)
    except (TypeError, ValueError):
        return None
    if q <= 0 or hw <= 0:
        return None
    return (hw / 10**18) / (q / 10**dec)


def window_end(until: str | None, now: datetime) -> datetime:
    if until in (None, "", "boundary"):
        return now.replace(minute=0, second=0, microsecond=0, hour=now.hour - now.hour % 4)
    if until == "now":
        return now
    return datetime.fromisoformat(until.replace("Z", "+00:00")).astimezone(UTC)


def tracked_wallets(c: sa.Connection, chain_id: int, blocked: set[str]) -> set[str]:
    rows = c.execute(sa.text(
        "SELECT address FROM wallet_enrollment WHERE chain_id = :c AND status = 'active' "
        "UNION SELECT address FROM wallet_watchlist WHERE chain_id = :c AND removed_at IS NULL "
        "AND status = 'active'"), {"c": chain_id})
    return {r[0] for r in rows} - blocked


def collect(c: sa.Connection, chain_id: int, since: datetime, until: datetime,
            tracked: set[str]) -> list[Row]:
    '''One Row per token that got at least one delivered card in [since, until).'''
    rows: dict[str, Row] = {}
    firsts: dict[str, dict[str, Any]] = {}
    for when, p in c.execute(sa.text(
            "SELECT coalesce(sent_at, created_at), payload FROM notification_outbox "
            "WHERE status = 'sent' AND coalesce(last_error, '') NOT LIKE 'suppressed%' "
            "AND coalesce(sent_at, created_at) >= :s AND coalesce(sent_at, created_at) < :u "
            "AND payload ? 'token' ORDER BY coalesce(sent_at, created_at), id"),
            {"s": since, "u": until}):
        tok = str(p.get("token") or "").lower()
        if not tok.startswith("0x"):
            continue
        r = rows.setdefault(tok, Row(token=tok))
        lab = card_label(p)
        r.cards[lab] += 1
        if p.get("symbol"):
            r.symbol = str(p["symbol"])
        if r.first_at is None:
            r.first_at, r.first_label = when, lab
            firsts[tok] = p
    if not rows:
        return []
    toks = list(rows)
    q = lambda sql, **kw: c.execute(sa.text(sql), {"c": chain_id, "a": toks, **kw})  # noqa: E731
    for a, sym, pad, launched in q(
            "SELECT address, symbol, launchpad, launched_at FROM token_profiles "
            "WHERE chain_id = :c AND address = ANY(:a)"):
        r = rows[a]
        r.launchpad, r.launched_at = pad, launched
        if r.symbol == "?" and sym:
            r.symbol = sym
    rate_now = q("SELECT hype_usd::float FROM hype_usd_rates ORDER BY observed_at DESC LIMIT 1").scalar()
    # MONTRA-quoted pools: Agora's snapshots carry the market cap in MONTRA, not HYPE (seen on
    # SENDU and MONTRA itself, 2026-11-28), so a token with Montra snapshots uses only those.
    ms = [r[0] for r in q("SELECT DISTINCT token FROM token_market_snapshots WHERE chain_id = :c "
                          "AND token = ANY(:a) AND source = 'montra'")]
    src = "AND (source = 'montra' OR NOT (token = ANY(:ms)))"

    def rate_at(t: datetime) -> float | None:
        v = q("SELECT hype_usd::float FROM hype_usd_rates WHERE observed_at <= :t "
              "ORDER BY observed_at DESC LIMIT 1", t=t).scalar()
        return v if v is not None else rate_now

    # latest snapshot (now), and the supply ratio mcap / price from it
    for tok, m, p, at in q(
            "SELECT DISTINCT ON (token) token, mcap_hype::float, price_hype::float, captured_at "
            "FROM token_market_snapshots WHERE chain_id = :c AND token = ANY(:a) "
            f"AND mcap_hype > 0 {src} ORDER BY token, captured_at DESC", ms=ms):
        r = rows[tok]
        if rate_now:
            r.now_usd = m * rate_now
        r.now_age_s = (until - at).total_seconds() if at <= until else 0.0
        fp = fill_price_hype(firsts[tok])
        if fp and p:
            mc = fp * m / p
            rt = rate_at(r.first_at) if r.first_at else rate_now
            if rt:
                r.mc_card_usd = mc * rt
    # robust all-time high: the best level held for three snapshots in a row (about 30 min),
    # valued at the HYPE rate of its time. One or two bad prints cannot make it.
    for tok, m, at in q(
            "SELECT DISTINCT ON (token) token, held, captured_at FROM ("
            " SELECT token, captured_at, least(mcap_hype, lag(mcap_hype) OVER w, lead(mcap_hype) OVER w)::float held"
            " FROM token_market_snapshots WHERE chain_id = :c AND token = ANY(:a) AND mcap_hype > 0"
            f" {src} WINDOW w AS (PARTITION BY token ORDER BY captured_at)) x "
            "WHERE held IS NOT NULL ORDER BY token, held DESC", ms=ms):
        rt = rate_at(at)
        if rt:
            rows[tok].ath_usd = m * rt
    for r in rows.values():                 # the high is at least where it trades now
        if r.now_usd is not None and (r.ath_usd is None or r.ath_usd < r.now_usd):
            r.ath_usd = r.now_usd
    # market cap at the first card when it was not a fill (sells carry one too; clusters do not)
    for r in rows.values():
        if r.mc_card_usd is None and r.first_at is not None:
            s = q("SELECT mcap_hype::float, captured_at FROM token_market_snapshots "
                  "WHERE chain_id = :c AND token = :t AND mcap_hype > 0 "
                  "AND (source = 'montra' OR NOT (:t = ANY(:ms))) AND captured_at BETWEEN :f - make_interval(secs => :n) AND :f + make_interval(secs => :n) "
                  "ORDER BY abs(extract(epoch FROM captured_at - :f)) LIMIT 1",
                  t=r.token, f=r.first_at, n=NEAR_S, ms=ms).first()
            rt = rate_at(r.first_at)
            if s and rt:
                r.mc_card_usd = s[0] * rt
    # tracked wallets: still holding, out of those that ever bought or held it
    tl = sorted(tracked)
    held: dict[str, set[str]] = {}
    seen: dict[str, set[str]] = {}
    for tok, w in q("SELECT token, wallet FROM wallet_positions WHERE chain_id = :c "
                    "AND token = ANY(:a) AND qty > 0 AND wallet = ANY(:w)", w=tl):
        held.setdefault(tok, set()).add(w)
    for tok, w in q("SELECT DISTINCT token, wallet FROM trades WHERE chain_id = :c "
                    "AND token = ANY(:a) AND kind = 'BUY' AND wallet = ANY(:w)", w=tl):
        seen.setdefault(tok, set()).add(w)
    for tok, r in rows.items():
        r.holding = len(held.get(tok, ()))
        r.bought = len(held.get(tok, set()) | seen.get(tok, set()))
    return list(rows.values())


# ---------------------------------------------------------------- analyst sidecar (JSON)
def extras(c: sa.Connection, chain_id: int, since: datetime, until: datetime,
           tracked: set[str], rows: list[Row]) -> dict[str, dict[str, Any]]:
    '''Per-token facts for the 4-hourly analysis: tracked flows in the window, tracked buyers in
    the token's first hour (the strongest outcome signal in the 2026-12-01 study), market cap
    at the window's start, and the serial-launcher record.'''
    toks = [r.token for r in rows]
    out: dict[str, dict[str, Any]] = {t: {} for t in toks}
    if not toks:
        return out
    tl = sorted(tracked)
    q = lambda sql, **kw: c.execute(sa.text(sql), {"c": chain_id, "a": toks, "w": tl, **kw})  # noqa: E731
    for tok, kind, n, hype in q(
            "SELECT token, kind, count(DISTINCT wallet), coalesce(sum(hype_wei), 0)::float / 1e18 "
            "FROM trades WHERE chain_id = :c AND token = ANY(:a) AND wallet = ANY(:w) "
            "AND kind IN ('BUY', 'SELL') AND block_time >= :s AND block_time < :u GROUP BY token, kind",
            s=since, u=until):
        k = "buy" if kind == "BUY" else "sell"
        out[tok][f"tracked_{k}ers_window"] = n
        out[tok][f"tracked_{k}_hype_window"] = round(hype, 2)
    for tok, n in q(
            "SELECT t.token, count(DISTINCT t.wallet) FROM trades t JOIN token_profiles p "
            "ON p.chain_id = t.chain_id AND p.address = t.token WHERE t.chain_id = :c AND t.token = ANY(:a) "
            "AND t.wallet = ANY(:w) AND t.kind = 'BUY' AND p.launched_at IS NOT NULL "
            "AND t.block_time < p.launched_at + interval '1 hour' GROUP BY t.token"):
        out[tok]["tracked_buyers_first_hour"] = n
    ms = [r[0] for r in q("SELECT DISTINCT token FROM token_market_snapshots WHERE chain_id = :c "
                          "AND token = ANY(:a) AND source = 'montra'")]
    rate = q("SELECT hype_usd::float FROM hype_usd_rates WHERE observed_at <= :s "
             "ORDER BY observed_at DESC LIMIT 1", s=since).scalar()
    for tok, m in q(
            "SELECT DISTINCT ON (token) token, mcap_hype::float FROM token_market_snapshots "
            "WHERE chain_id = :c AND token = ANY(:a) AND mcap_hype > 0 "
            "AND (source = 'montra' OR NOT (token = ANY(:ms))) "
            "AND captured_at BETWEEN :s - interval '30 minutes' AND :s ORDER BY token, captured_at DESC",
            s=since, ms=ms):
        if rate:
            out[tok]["mc_window_start_usd"] = round(m * rate)
    recs = {k[len("launchfund:"):]: v for k, v in q(
        "SELECT key, value FROM service_state WHERE key = ANY(:k)", k=["launchfund:" + t for t in toks])}
    funders = sorted({v.get("funder") for v in recs.values() if isinstance(v, dict) and v.get("funder")})
    creators = sorted({v.get("creator") for v in recs.values() if isinstance(v, dict) and v.get("creator")})
    fn = dict(q("SELECT value->>'funder', count(*) FROM service_state WHERE key LIKE 'launchfund:%' "
                "AND value->>'kind' = 'transfer' AND coalesce((value->>'service')::boolean, false) = false "
                "AND value->>'funder' = ANY(:f) GROUP BY 1", f=funders).all()) if funders else {}
    cn = dict(q("SELECT value->>'creator', count(*) FROM service_state WHERE key LIKE 'launchfund:%' "
                "AND value->>'creator' = ANY(:f) GROUP BY 1", f=creators).all()) if creators else {}
    for tok, v in recs.items():
        if not isinstance(v, dict):
            continue
        f, cr = v.get("funder"), v.get("creator")
        alias = bool(f and cr and int(f, 16) - int(cr, 16) == ALIAS)
        delay = ((v["launched_at"] - v["funded_at"]) / 60
                 if v.get("launched_at") and v.get("funded_at") else None)
        out[tok]["launch_funding"] = {
            "kind": v.get("kind"), "funder": f, "creator": cr, "service_funder": bool(v.get("service")),
            "self_bridged": alias, "funded_min_before_launch": round(delay) if delay is not None else None,
            "funder_launches": 0 if (alias or v.get("service") or not f) else fn.get(f, 0),
            "creator_launches": cn.get(cr, 0) if cr else 0}
    return out


def montra_facts(cfg: Any, rows: list[Row], budget_s: float = CARD_BUDGET_S) -> dict[str, dict[str, Any]]:
    '''Launch setup from Montra's token card (fees, fee recipient, anti-snipe, graduation,
    links). Montra tokens only, within a time budget; a failure just leaves the facts out.'''
    out: dict[str, dict[str, Any]] = {}
    try:
        from agora_tracker.market import AgoraMarket
        montra = AgoraMarket(cfg.market).montra
    except Exception:  # noqa: BLE001
        log.warning("card report: no Montra client", exc_info=True)
        return out
    if montra is None:
        return out
    t0 = time.monotonic()
    for r in rows:
        if (r.launchpad or "").lower() != "montra":
            continue
        if time.monotonic() - t0 > budget_s:
            log.info("card report: Montra budget spent after %d cards", len(out))
            break
        try:
            card = montra.card(r.token)
        except Exception:  # noqa: BLE001
            card = None
        if not card:
            continue
        pool, meta = card.get("pool") or {}, card.get("metadata") or {}
        pips = pool.get("totalFeePips") or card.get("totalFeePips")
        out[r.token] = {
            "fee_pct": float(pips) / 10_000 if pips else None,
            "fee_recipient": str(card.get("recipientKind") or "").lower() or None,
            "anti_snipe": bool(pool.get("earlyBuyFeeStartPips")),
            "graduation": (card.get("graduation") or {}).get("stage"),
            "holders": card.get("holders"),
            "website": bool(str(meta.get("website") or "").strip()),
            "x": bool(str(meta.get("twitter") or "").strip()),
            "telegram": bool(str(meta.get("telegram") or "").strip()),
            "description": str(card.get("description") or meta.get("description") or "")[:240]}
        time.sleep(0.15)
    return out


def paper_state(c: sa.Connection, cfg: Any, since: datetime, until: datetime) -> dict[str, Any] | None:
    '''The simulated paper book: its rules, open positions and trades closed in the window.'''
    import dataclasses
    book_cfg = getattr(cfg, "paper", None)
    if book_cfg is None:
        return None
    raw = c.execute(sa.text("SELECT value FROM service_state WHERE key = :k"),
                    {"k": f"paper:{book_cfg.book}"}).scalar()
    try:
        book = json.loads(raw["v"]) if isinstance(raw, dict) and "v" in raw else (raw or None)
    except (TypeError, ValueError):
        book = None
    rules = {k: v for k, v in dataclasses.asdict(book_cfg).items()
             if not isinstance(v, (dict, list))} if dataclasses.is_dataclass(book_cfg) else {}
    if not isinstance(book, dict):
        return {"enabled": getattr(book_cfg, "enabled", False), "rules": rules, "book": None}
    s, u = since.timestamp(), until.timestamp()
    keep = ("id", "token", "symbol", "rank", "tier", "opened_at", "entry_px", "last_px", "peak_px",
            "cost", "cost_open", "realized", "tp_done", "mcap_usd", "warning")
    return {"enabled": getattr(book_cfg, "enabled", False), "rules": rules,
            "bankroll": book.get("bankroll"), "cash": book.get("cash"), "stats": book.get("stats"),
            "open": [{k: p.get(k) for k in keep} for p in (book.get("open") or {}).values()],
            "closed_in_window": [x for x in (book.get("closed") or [])
                                 if isinstance(x, dict) and s <= float(x.get("closed_at") or 0) < u],
            "opened_in_window": sum(1 for p in (book.get("open") or {}).values()
                                    if s <= float(p.get("opened_at") or 0) < u)}


def to_json(rows: list[Row], since: datetime, until: datetime, ext: dict[str, dict[str, Any]],
            mf: dict[str, dict[str, Any]], paper: dict[str, Any] | None) -> str:
    iso = lambda d: d.astimezone(UTC).isoformat() if d else None  # noqa: E731
    toks = []
    for r in sorted(rows, key=lambda r: (r.now_usd is None, -(r.now_usd or 0))):
        dd = (1 - r.now_usd / r.ath_usd) if (r.now_usd and r.ath_usd) else None
        toks.append({
            "token": r.token, "symbol": r.symbol, "launchpad": r.launchpad,
            "launched_at": iso(r.launched_at),
            "new_in_window": bool(r.launched_at and r.launched_at >= since),
            "first_card": {"at": iso(r.first_at), "type": r.first_label},
            "cards": dict(r.cards), "mc_card_usd": r.mc_card_usd and round(r.mc_card_usd),
            "ath_usd": r.ath_usd and round(r.ath_usd), "now_usd": r.now_usd and round(r.now_usd),
            "now_snapshot_age_min": None if r.now_age_s is None else round(r.now_age_s / 60),
            "drawdown_from_ath": None if dd is None else round(dd, 3),
            "tracked_holding": r.holding, "tracked_ever": r.bought,
            **ext.get(r.token, {}), "montra": mf.get(r.token)})
    return json.dumps({"window": {"since": iso(since), "until": iso(until)}, "tokens": toks,
                       "paper": paper}, separators=(",", ":"), default=str)


# ---------------------------------------------------------------- rendering
def usd(v: float | None) -> str:
    if v is None:
        return "–"
    for d, s in ((1e6, "M"), (1e3, "K")):
        if v >= d:
            x = v / d
            return f"${x:.1f}{s}" if x < 100 else f"${x:.0f}{s}"
    return f"${v:.0f}"


def age(launched: datetime | None, until: datetime) -> str:
    if launched is None:
        return "–"
    s = (until - launched).total_seconds()
    if s < 3600:
        return f"{max(s, 0) / 60:.0f} m"
    if s < 2 * 86400:
        return f"{s / 3600:.0f} h"
    return f"{s / 86400:.0f} d"


def token_cell(r: Row) -> str:
    sym = r.symbol.replace("|", "/").replace("[", "(").replace("]", ")")[:16] or "?"
    short = f"`{r.token[:6]}…{r.token[-4:]}`"
    if (r.launchpad or "").lower() == "montra":
        return f"[{sym}]({MONTRA.format(r.token)}) {short}"
    return f"{sym} {short}"


def cards_cell(c: Counter) -> str:
    b, s = c.get("BUY", 0), c.get("SELL", 0)
    other = sum(c.values()) - b - s
    return f"{b} / {s}" + (f" (+{other})" if other else "")


def render(rows: list[Row], since: datetime, until: datetime) -> str:
    hours = (until - since).total_seconds() / 3600
    lt = lambda d: d.astimezone(LOCAL)  # noqa: E731
    end = f"{lt(until):%H:%M}" if lt(until).date() == lt(since).date() else f"{lt(until):%d %b %H:%M}"
    head = f"# Card recap · {lt(since):%d %b %Y %H:%M}–{end} (UTC+7)\n"
    # Hidden on GitHub; the workflow names the file after the window's end.
    marker = f"<!-- window-end {lt(until):%Y-%m-%d/%H%M} -->\n"
    if not rows:
        return head + "\nNo card was sent in this window.\n" + marker
    total = Counter()
    for r in rows:
        total.update(r.cards)
    b, s = total.get("BUY", 0), total.get("SELL", 0)
    new = sum(1 for r in rows if r.launched_at and r.launched_at >= since)
    rows = sorted(rows, key=lambda r: (r.now_usd is None, -(r.now_usd or 0)))
    out = [head,
           f"**{len(rows)} tokens** got **{sum(total.values())} cards**: {b} BUY, {s} SELL, "
           f"{sum(total.values()) - b - s} other. {new} of the tokens launched inside the window.\n",
           f"| Token | Age | First card in last {hours:g} hours | Market cap at the card | ATH | Now "
           "| Wallets still holding | Cards: buy / sell |",
           "|---|---|---|---|---|---|---|---|"]
    for r in rows:
        first = f"{lt(r.first_at):%H:%M} {r.first_label}" if r.first_at else "–"
        now = usd(r.now_usd)
        if r.now_usd is not None and (r.now_age_s or 0) > STALE_S:
            now += f" ({(r.now_age_s or 0) / 3600:.0f} h old)"
        hold = f"{r.holding} of {r.bought}" if r.bought else str(r.holding)
        new_mark = " · new" if r.launched_at and r.launched_at >= since else ""
        out.append(f"| {token_cell(r)} | {age(r.launched_at, until)}{new_mark} | {first} | "
                   f"{usd(r.mc_card_usd)} | {usd(r.ath_usd)} | {now} | {hold} | {cards_cell(r.cards)} |")
    out.append("")
    out.append("Times are UTC+7. **Market cap at the card** comes from the card's own fill (else the "
               "nearest snapshot within 20 min). **ATH** is the highest market cap that held for three "
               "snapshots in a row (about 30 min; bad prints cannot make it), and never below now. **Now** is the latest snapshot at the end of the "
               "window. **Wallets still holding** counts tracked wallets with a balance, out of the tracked "
               "wallets that ever bought or held the token. **Cards** counts BUY / SELL cards in the window; "
               "other card types are in brackets.")
    return "\n".join(out) + "\n" + marker


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--hours", type=float, default=4.0)
    ap.add_argument("--until", default="boundary", help="boundary (default), now, or an ISO time")
    ap.add_argument("--config", default="/config/config.yaml")
    ap.add_argument("--no-json", action="store_true", help="markdown only (no analyst sidecar)")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, stream=sys.stderr, format="%(levelname)s %(message)s")
    if not 0 < args.hours <= 72:
        ap.error("--hours must be in (0, 72]")

    from agora_tracker.config import load_config
    from agora_tracker.dburl import resolve_database_url

    cfg = load_config(args.config)
    until = window_end(args.until, datetime.now(UTC))
    since = until - timedelta(hours=args.hours)
    eng = sa.create_engine(resolve_database_url(), pool_size=1, max_overflow=0,
                           connect_args={"options": "-c default_transaction_read_only=on",
                                         "application_name": "card-report"})
    with eng.connect() as c:
        tracked = tracked_wallets(c, cfg.chain.chain_id, set(cfg.tracking.blocked_wallets))
        rows = collect(c, cfg.chain.chain_id, since, until, tracked)
        if not args.no_json:
            ext = extras(c, cfg.chain.chain_id, since, until, tracked, rows)
            paper = paper_state(c, cfg, since, until)
    log.info("card report: %d tokens, %s to %s", len(rows), since.isoformat(), until.isoformat())
    sys.stdout.write(render(rows, since, until))
    if not args.no_json:
        mf = montra_facts(cfg, rows)
        sys.stdout.write(JSON_MARK + "\n" + to_json(rows, since, until, ext, mf, paper) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
"""
# Read-only dry run of the card report's analyst sidecar: prints a summary, not the data.
import io, json, sys, time, types
mod = types.ModuleType("card_report"); sys.modules["card_report"] = mod
exec(compile(CARD_REPORT_SRC, "card_report.py", "exec"), mod.__dict__)
buf = io.StringIO(); real = sys.stdout; sys.stdout = buf
t0 = time.time()
try:
    mod.main(["--hours", "4", "--until", "boundary"])
finally:
    sys.stdout = real
raw = buf.getvalue()
md, _, js = raw.partition(mod.JSON_MARK + "\n")
print(f"SIDE|md_bytes={len(md)}|json_bytes={len(js)}|secs={time.time()-t0:.0f}")
d = json.loads(js)
toks = d["tokens"]
keys = {}
for t in toks:
    for k, v in t.items():
        if v not in (None, {}, []): keys[k] = keys.get(k, 0) + 1
print(f"SIDE|window={d['window']}|tokens={len(toks)}|montra_cards={sum(1 for t in toks if t.get('montra'))}")
print("SIDE|fields|" + ",".join(f"{k}:{n}" for k, n in sorted(keys.items())))
for t in toks[:3]:
    s = {k: t.get(k) for k in ("symbol", "now_usd", "mc_window_start_usd", "tracked_buyers_first_hour", "tracked_buyers_window", "tracked_sellers_window", "launch_funding")}
    print("SIDE|tok|" + json.dumps(s)[:600])
p = d["paper"] or {}
print("SIDE|paper|" + json.dumps({k: p.get(k) for k in ("enabled", "bankroll", "cash", "stats", "opened_in_window")})[:400] + f"|open={len(p.get('open') or [])}|closed_w={len(p.get('closed_in_window') or [])}|rules={sorted((p.get('rules') or {}).keys())[:30]}")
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
