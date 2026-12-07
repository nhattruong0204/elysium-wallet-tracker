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
import base64
import hashlib
import hmac
import json
import os
import statistics
import time
import traceback
import zlib
from collections import defaultdict

import sqlalchemy as sa

from agora_tracker.dburl import resolve_database_url

DAYS = 7
started = time.time()
notes = []


def out(tag, **kw):
    print(f"WP_{tag}|" + " ".join(f"{k}={v}" for k, v in kw.items())[:690], flush=True)


def f(x):
    return None if x is None else float(x)


def seal(obj):
    """zlib + sha256-stream cipher + HMAC; key wrapped with the session's RSA-3072 public key."""
    payload = zlib.compress(json.dumps(obj, default=str, separators=(",", ":")).encode(), 9)
    k = os.urandom(32)
    ks = b"".join(hashlib.sha256(k + i.to_bytes(8, "big")).digest() for i in range(len(payload) // 32 + 1))
    ct = bytes(x ^ y for x, y in zip(payload, ks))
    mac = hmac.new(k, ct, hashlib.sha256).hexdigest()
    n_ = int("3805630052189872239206132158859705699249971788444366087542124143470241167325553674273953333583780430214904373633736377380843073295532192389527742454330857343187468532048893522134571835662939405584194709080621938381693339197670035617847579895602820195384970346405301288350682678753905987789154047894146471796625949134898836491902906110121361123115677862235044616755911956607238103054051951930076612347597528647829273526833844167159523378540794895077758445761931506679434161136152582525483824480387958453154348497018254756636446415702609620235625291725035860350570123060498812009484742474392412479486797461352949705661387892104473035655949182255463064686160436865338702366538343870559426819859187812943159467268726814363079933573958650659698795683410358876268709537363561598899013626936836865702282098833304848008529339223303119856066160731018243604955097418524208345913045086402409721919881844384392280028883484180006944915377")
    ek = pow(int.from_bytes(os.urandom(300) + k, "big"), 65537, n_)
    return base64.b64encode(ek.to_bytes(384, "big") + bytes.fromhex(mac) + ct).decode()


try:
    from agora_tracker.config import load_config
    from agora_tracker.market import AgoraMarket
    cfg = load_config("/config/config.yaml")
    mk = AgoraMarket(cfg.market)
    hype_now = mk.hype_usd()
    eng = sa.create_engine(resolve_database_url(),
                           connect_args={"options": "-c default_transaction_read_only=on -c statement_timeout=120000"})
    span = f"{DAYS} days"
    with eng.connect() as c:
        q = lambda sql_, **p: c.execute(sa.text(sql_), p).all()  # noqa: E731
        rate_day = {r[0].isoformat(): r[1] for r in q(
            "SELECT date_trunc('day', observed_at)::date, avg(hype_usd)::float FROM hype_usd_rates "
            "WHERE observed_at > now() - CAST(:sp AS interval) - interval '1 day' GROUP BY 1", sp=span)}
        days = sorted(rate_day)[-(DAYS + 1):]

        # ---------- launch clusters (serial launchers) ----------
        lf = q("""SELECT value->>'token', lower(value->>'creator'), lower(value->>'funder'), value->>'kind',
                         (value->>'service') IS NOT NULL, (value->>'launched_at')::float, (value->>'funded_at')::float
                  FROM service_state WHERE key LIKE 'launchfund:%' AND value->>'token' IS NOT NULL""")
        by_key = defaultdict(list)
        for tok, cr, fu, kind, svc, at, fat in lf:
            rec = {"token": tok.lower(), "creator": cr, "funder": fu, "kind": kind, "at": at, "funded_at": fat}
            if cr:
                by_key[("creator", cr)].append(rec)
            if fu and kind == "transfer" and not svc:
                by_key[("funder", fu)].append(rec)
        since_ts = time.time() - DAYS * 86400
        clusters, taken = [], set()
        for (kind, key), recs in sorted(by_key.items(), key=lambda kv: -len(kv[1])):
            recs = [r for r in recs if r["token"] not in taken]
            if len(recs) < 3 or not any((r["at"] or 0) >= since_ts for r in recs):
                continue
            taken |= {r["token"] for r in recs}
            clusters.append({"key": key, "by": kind, "recs": recs})
        out("CLUSTERS", launchfund=len(lf), serial_active=len(clusters), tokens=len(taken))

        launcher_wallets = set()
        for cl in clusters:
            launcher_wallets.add(cl["key"])
            launcher_wallets |= {r["creator"] for r in cl["recs"] if r["creator"]}

        # token market state for all cluster tokens: latest + peak (montra source preferred)
        toks = sorted(taken)
        mkt = {}
        for i in range(0, len(toks), 400):
            chunk = toks[i:i + 400]
            for tok, now_m, peak_m, last_at in q("""
                WITH s AS (SELECT token, source, mcap_hype::float m, captured_at FROM token_market_snapshots
                           WHERE token = ANY(CAST(:t AS text[])) AND mcap_hype > 0),
                     pick AS (SELECT token, CASE WHEN bool_or(source='montra') THEN 'montra' ELSE min(source) END src
                              FROM s GROUP BY token)
                SELECT s.token, (array_agg(s.m ORDER BY s.captured_at DESC))[1], max(s.m), max(s.captured_at)
                FROM s JOIN pick p ON p.token=s.token AND p.src=s.source GROUP BY s.token""", t=chunk):
                mkt[tok] = {"now": now_m, "peak": peak_m, "last": last_at}
        prof = {}
        for i in range(0, len(toks), 400):
            for a, sym, lp in q("SELECT address, symbol, launchpad FROM token_profiles WHERE address = ANY(CAST(:t AS text[]))",
                                t=toks[i:i + 400]):
                prof[a] = (sym, lp)
        # tracked wallets' realized PnL and flow on each cluster token (are smart wallets feeding them?)
        tflow = {}
        for i in range(0, len(toks), 400):
            for tok, buyers, buy_h, sell_h, pnl in q("""
                SELECT t.token, count(DISTINCT t.wallet) FILTER (WHERE t.kind='BUY'),
                       coalesce(sum(t.hype_wei) FILTER (WHERE t.kind='BUY'),0)::float/1e18,
                       coalesce(sum(t.hype_wei) FILTER (WHERE t.kind='SELL'),0)::float/1e18,
                       (SELECT coalesce(sum(r.pnl_wei),0)::float/1e18 FROM realized_pnl r WHERE r.token=t.token AND r.status='measured')
                FROM trades t WHERE t.token = ANY(CAST(:t AS text[])) GROUP BY t.token""", t=toks[i:i + 400]):
                tflow[tok] = {"buyers": buyers, "buy": buy_h, "sell": sell_h, "pnl": pnl}

        # ---------- tracked wallets ----------
        tracked = {}
        for a, src, label in q("""SELECT address, 'leaderboard', NULL FROM wallet_enrollment WHERE status='active'
                                   UNION ALL SELECT address, source, label FROM wallet_watchlist
                                   WHERE removed_at IS NULL AND status='active'"""):
            w = tracked.setdefault(a.lower(), {"sources": set(), "label": None})
            w["sources"].add(src)
            w["label"] = w["label"] or label
        snap_now = q("SELECT id, captured_at FROM leaderboard_snapshots WHERE status IN ('ok','imported') ORDER BY captured_at DESC LIMIT 1")
        snap_then = q("""SELECT id, captured_at FROM leaderboard_snapshots WHERE status IN ('ok','imported')
                         AND captured_at <= now() - CAST(:sp AS interval) ORDER BY captured_at DESC LIMIT 1""", sp=span) or \
            q("""SELECT id, captured_at FROM leaderboard_snapshots WHERE status IN ('ok','imported')
                 AND captured_at >= now() - CAST(:sp AS interval) ORDER BY captured_at LIMIT 1""", sp=span)
        lb_now = {r[0]: r[1:] for r in q("SELECT address, rank, pnl_usd::float, worth_usd::float, volume_usd::float, trades "
                                          "FROM leaderboard_snapshot_entries WHERE snapshot_id=:s", s=snap_now[0][0])} if snap_now else {}
        lb_then = {r[0]: r[1:] for r in q("SELECT address, rank, pnl_usd::float, volume_usd::float FROM leaderboard_snapshot_entries "
                                           "WHERE snapshot_id=:s", s=snap_then[0][0])} if snap_then else {}
        enr = {r[0]: r[1:] for r in q("SELECT address, best_rank, last_rank, in_top, first_top_at FROM wallet_enrollment")}
        trade = {r[0]: r[1:] for r in q("""
            SELECT wallet, count(*) FILTER (WHERE kind='BUY'), count(*) FILTER (WHERE kind='SELL'),
                   coalesce(sum(hype_wei) FILTER (WHERE kind='BUY'),0)::float/1e18,
                   coalesce(sum(hype_wei) FILTER (WHERE kind='SELL'),0)::float/1e18,
                   count(DISTINCT token), max(block_time)
            FROM trades WHERE block_time > now() - CAST(:sp AS interval) GROUP BY wallet""", sp=span)}
        snipes = {r[0]: r[1] for r in q("""
            WITH fb AS (SELECT wallet, token, min(block_time) t FROM trades WHERE kind='BUY'
                        AND block_time > now() - CAST(:sp AS interval) GROUP BY wallet, token)
            SELECT fb.wallet, count(*) FILTER (WHERE fb.t < p.launched_at + interval '60 seconds')
            FROM fb JOIN token_profiles p ON p.address=fb.token WHERE p.launched_at IS NOT NULL GROUP BY fb.wallet""", sp=span)}
        real_daily = defaultdict(dict)
        real = {}
        for w, d, n, wins, pnl, est, pnl_est in q("""
            SELECT r.wallet, date_trunc('day', t.block_time)::date,
                   count(*) FILTER (WHERE r.status='measured'), count(*) FILTER (WHERE r.status='measured' AND r.pnl_wei > 0),
                   coalesce(sum(r.pnl_wei) FILTER (WHERE r.status='measured'),0)::float/1e18,
                   count(*) FILTER (WHERE r.status='estimated'),
                   coalesce(sum(r.pnl_wei) FILTER (WHERE r.status='estimated'),0)::float/1e18
            FROM realized_pnl r JOIN trades t ON t.id=r.trade_id
            WHERE t.block_time > now() - CAST(:sp AS interval) GROUP BY 1,2""", sp=span):
            dd = d.isoformat()
            rate = rate_day.get(dd) or hype_now
            real_daily[w][dd] = pnl * rate
            agg = real.setdefault(w, {"closes": 0, "wins": 0, "pnl_hype": 0.0, "pnl_usd": 0.0, "est_n": 0, "est_hype": 0.0})
            agg["closes"] += n
            agg["wins"] += wins
            agg["pnl_hype"] += pnl
            agg["pnl_usd"] += pnl * rate
            agg["est_n"] += est
            agg["est_hype"] += pnl_est
        tok_pnl = defaultdict(list)
        for w, tok, pnl in q("""
            SELECT r.wallet, r.token, sum(r.pnl_wei)::float/1e18 FROM realized_pnl r JOIN trades t ON t.id=r.trade_id
            WHERE r.status='measured' AND t.block_time > now() - CAST(:sp AS interval) GROUP BY 1,2""", sp=span):
            tok_pnl[w].append((tok, pnl))
        # open book: qty * latest price (montra source preferred) vs remaining cost
        pos = q("""
            WITH p AS (SELECT wallet, token, qty, cost_wei, basis FROM wallet_positions WHERE qty > 0),
                 px AS (SELECT DISTINCT ON (token) token, price_hype::float pr, captured_at FROM token_market_snapshots
                        WHERE token IN (SELECT DISTINCT token FROM p) AND price_hype > 0
                        ORDER BY token, (source='montra') DESC, captured_at DESC)
            SELECT p.wallet, p.token, p.qty::float / power(10, coalesce(m.decimals, 18)), p.cost_wei::float/1e18, p.basis,
                   px.pr, px.captured_at > now() - interval '6 hours'
            FROM p LEFT JOIN px ON px.token=p.token LEFT JOIN token_metadata m ON m.address=p.token""")
        book = defaultdict(lambda: {"n": 0, "cost": 0.0, "value": 0.0, "stale": 0, "unpriced": 0, "est": 0,
                                    "cost_fresh": 0.0, "value_fresh": 0.0, "n_fresh": 0, "cost_stale": 0.0})
        for w, tok, qty, cost, basis, pr, fresh in pos:
            b = book[w]
            b["n"] += 1
            b["cost"] += cost or 0
            if basis != "known":
                b["est"] += 1
            if pr is None:
                b["unpriced"] += 1
                b["cost_stale"] += cost or 0
                continue
            b["value"] += qty * pr
            if fresh:
                b["n_fresh"] += 1
                b["cost_fresh"] += cost or 0
                b["value_fresh"] += qty * pr
            else:
                b["stale"] += 1
                b["cost_stale"] += cost or 0
        syms = {}
        need = {t for v in tok_pnl.values() for t, _ in v} | {t for _, t, *_ in pos}
        need = sorted(need)
        for i in range(0, len(need), 500):
            for a, s in q("SELECT address, symbol FROM token_profiles WHERE address = ANY(CAST(:t AS text[]))", t=need[i:i + 500]):
                syms[a] = s

    # ---------- assemble wallets ----------
    wallets = []
    for a, meta in tracked.items():
        tr = trade.get(a)
        rl = real.get(a) or {}
        bk = book.get(a) or {"n": 0, "cost": 0.0, "value": 0.0, "stale": 0, "unpriced": 0, "est": 0}
        ln, lt, e = lb_now.get(a), lb_then.get(a), enr.get(a)
        tp = sorted(tok_pnl.get(a) or [], key=lambda x: -x[1])
        wallets.append({
            "address": a, "label": meta["label"], "sources": sorted(meta["sources"]),
            "launcher": a in launcher_wallets,
            "rank": ln[0] if ln else None, "rank_then": lt[0] if lt else None,
            "best_rank": e[0] if e else None, "in_top": e[2] if e else None,
            "agora_pnl": ln[1] if ln else None, "agora_pnl_then": lt[1] if lt else None,
            "agora_pnl_7d": (ln[1] - lt[1]) if ln and lt and ln[1] is not None and lt[1] is not None else None,
            "agora_worth": ln[2] if ln else None, "agora_volume": ln[3] if ln else None,
            "agora_volume_7d": (ln[3] - lt[2]) if ln and lt and ln[3] is not None and lt[2] is not None else None,
            "buys": tr[0] if tr else 0, "sells": tr[1] if tr else 0,
            "hype_in": round(tr[2], 2) if tr else 0, "hype_out": round(tr[3], 2) if tr else 0,
            "tokens": tr[4] if tr else 0, "last_trade": tr[5] if tr else None,
            "snipes": snipes.get(a, 0),
            "closes": rl.get("closes", 0), "wins": rl.get("wins", 0),
            "realized_hype": round(rl.get("pnl_hype", 0), 2), "realized_usd": round(rl.get("pnl_usd", 0)),
            "est_closes": rl.get("est_n", 0), "est_realized_hype": round(rl.get("est_hype", 0), 2),
            "daily_usd": [round(real_daily[a].get(d, 0)) for d in days],
            "open_n": bk["n"], "open_cost_hype": round(bk["cost"], 2), "open_value_hype": round(bk["value"], 2),
            "unrealized_hype": round(bk["value"] - bk["cost"], 2), "open_stale": bk["stale"], "open_unpriced": bk["unpriced"],
            "open_est_basis": bk["est"], "open_n_fresh": bk.get("n_fresh", 0),
            "open_cost_fresh": round(bk.get("cost_fresh", 0), 2), "open_value_fresh": round(bk.get("value_fresh", 0), 2),
            "unrealized_fresh_hype": round(bk.get("value_fresh", 0) - bk.get("cost_fresh", 0), 2),
            "open_cost_stale": round(bk.get("cost_stale", 0), 2),
            "best": [{"token": t, "sym": syms.get(t), "pnl": round(p, 2)} for t, p in tp[:3] if p > 0],
            "worst": [{"token": t, "sym": syms.get(t), "pnl": round(p, 2)} for t, p in tp[::-1][:3] if p < 0],
        })

    # ---------- assemble launchers ----------
    montra = mk.montra
    card_calls, card_keys = 0, set()
    qpx = {}

    def quote_hype(qd):
        """HYPE per whole unit of a pool's quote asset (1 for HYPE), None when unknown."""
        sym = str(qd.get("symbol") or "").upper()
        if qd.get("native") or sym in ("HYPE", "WHYPE"):
            return 1.0
        addr = str(qd.get("address") or "").lower()
        key = addr or sym
        if key not in qpx:
            px = None
            try:
                if addr:
                    ti = mk.token(addr)
                    px = ti.price_hype if ti else None
                if px is None and sym == "MONTRA":
                    ti = mk.token("0x063f7cc5339f92a5fd7baf3d22233044fda1f327")
                    px = ti.price_hype if ti else None
            except Exception as e:  # noqa: BLE001
                notes.append(f"quote {type(e).__name__}")
            qpx[key] = px
        return qpx[key]
    launchers = []
    for cl in clusters:
        recs = sorted(cl["recs"], key=lambda r: r["at"] or 0)
        rows = []
        for r in recs:
            t = r["token"]
            sym, lp = prof.get(t, (None, None))
            m = mkt.get(t) or {}
            fee = None
            if montra is not None and (lp or "").lower() == "montra" and card_calls < 450:
                try:
                    cd = montra.card(t) or {}
                    card_calls += 1
                    st = cd.get("stats") or {}
                    card_keys |= set(st.keys())
                    qd = cd.get("quote") or {}
                    dec = int(qd.get("decimals") or 18)
                    qh = quote_hype(qd)
                    cf, cc, vol = f(st.get("creatorFees")), f(st.get("creatorClaimed")), f(st.get("volume"))
                    fee = {"quote": qd.get("symbol"), "quote_hype": qh,
                           "creator_fees_hype": cf / 10 ** dec * qh if cf is not None and qh else None,
                           "claimed_hype": cc / 10 ** dec * qh if cc is not None and qh else None,
                           "volume_hype": vol / 10 ** dec * qh if vol is not None and qh else None,
                           "claimed": f(st.get("creatorClaimed")), "pips": cd.get("totalFeePips"),
                           "rcpt": cd.get("recipientKind"), "holders": cd.get("holders"),
                           "stats": {k: v for k, v in st.items() if isinstance(v, (int, float, str)) and k.lower().find("fee") + k.lower().find("claim") > -2}}
                    time.sleep(0.2)
                except Exception as e:  # noqa: BLE001
                    notes.append(f"card {type(e).__name__}")
            fl = tflow.get(t) or {}
            rows.append({"token": t, "sym": sym, "lp": lp, "at": r["at"], "creator": r["creator"],
                         "funded_min": round((r["at"] - r["funded_at"]) / 60, 1) if r["at"] and r["funded_at"] else None,
                         "now_usd": round(m["now"] * hype_now) if m.get("now") else None,
                         "peak_usd": round(m["peak"] * hype_now) if m.get("peak") else None,
                         "fee": fee, "trk_buyers": fl.get("buyers", 0), "trk_buy": round(fl.get("buy", 0), 2),
                         "trk_sell": round(fl.get("sell", 0), 2), "trk_pnl": round(fl.get("pnl", 0), 2)})
        launchers.append({"key": cl["key"], "by": cl["by"], "creators": len({r["creator"] for r in recs if r["creator"]}),
                          "tracked": cl["key"] in tracked, "tokens": rows})
    out("CARDS", calls=card_calls, stat_keys=",".join(sorted(card_keys))[:400],
        quotes=",".join(f"{k[:8] if k.startswith('0x') else k}={v}" for k, v in qpx.items())[:300])

    doc = {"generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "days": DAYS, "hype_usd": hype_now,
           "day_labels": days, "lb_now": str(snap_now[0][1]) if snap_now else None,
           "lb_then": str(snap_then[0][1]) if snap_then else None, "wallets": wallets, "launchers": launchers,
           "notes": notes}
    out("PUBLIC", tracked=len(wallets), active_7d=sum(1 for w in wallets if w["buys"] or w["sells"]),
        with_agora_delta=sum(1 for w in wallets if w["agora_pnl_7d"] is not None),
        launchers=len(launchers), launcher_tokens=sum(len(x["tokens"]) for x in launchers), notes=len(notes))
    blob = seal(doc)
    for i in range(0, len(blob), 600):
        print(f"WP_ENC|{i // 600:04d}|{blob[i:i + 600]}", flush=True)
    out("DONE", secs=round(time.time() - started), chunks=len(blob) // 600 + 1)
except Exception:
    print("WP_ERR|" + traceback.format_exc().replace("\n", " ")[-650:])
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
