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
    # Read-only research: Yutori 0x5ebd8efb and the Elysium tokens that passed $100K+ (DB in
    # read-only transactions, public APIs, chain RPC). Runs in a throwaway tracker container.
    need_docker
    rm -rf /tmp/elysium-probe && mkdir -p /tmp/elysium-probe
    cat > /tmp/elysium-probe/run.py <<'PY_YUTORI'
"""Read-only research probe 2: Yutori launch-bundle tree and the 30-day runner study (SQL-side
aggregation; the tracker container has 256 MB). No keys, no signing, no writes."""
import collections
import os
import statistics as st
import time
from datetime import datetime, timezone

import requests
import sqlalchemy as sa

from agora_tracker.config import load_config
from agora_tracker.dburl import resolve_database_url
from agora_tracker.rpc import RpcClient

T = "0x5ebd8efb0ff0387702365ec0baccda20621f54eb"
CHAIN = 99901
ZERO = "0x" + "0" * 40
TRANSFER = "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"
LAUNCH_BLOCK = 11845082
CREATOR = "0x05f13441f87aad4e386f0c9aa08ae8067122fc0a"
FEE_RECIPIENT = "0xc962f8253a367cf78082b41f813677c2b15e3d50"
T0 = time.time()
cfg = load_config("/config/config.yaml")
eng = sa.create_engine(resolve_database_url(),
                       connect_args={"options": "-c default_transaction_read_only=on"})
rpc = RpcClient(cfg.chain.rpc_urls, timeout=20, max_retries=3)
http = requests.Session()
http.headers.update({"user-agent": "elysium-wallet-tracker research probe", "accept": "application/json"})
MUTED = set(os.environ.get("TRACKING_MUTED_WALLETS", "").split())
BLOCKED = set(os.environ.get("TRACKING_BLOCKED_WALLETS", "").split())


def out(tag, *a):
    print(f"{tag}|" + " ".join(str(x) for x in a), flush=True)


def q(sql, **p):
    with eng.connect() as c:
        return [dict(r) for r in c.execute(sa.text(sql), p).mappings()]


def ts(x):
    return datetime.fromtimestamp(x, timezone.utc).strftime("%m-%d %H:%M:%S") if x else "-"


def code_kind(a):
    try:
        c = rpc.call("eth_getCode", [a, "latest"])
    except Exception:  # noqa: BLE001
        return "?"
    if c in ("0x", "0x0", None):
        return "EOA"
    if c.startswith("0xef0100"):
        return "EOA+7702->" + "0x" + c[8:48]
    return f"contract({(len(c) - 2) // 2}B)"


# ---------------------------------------------------------------- A. launch bundle tree
head = int(rpc.call("eth_blockNumber", []), 16)
end = LAUNCH_BLOCK + 4 * 28_500                     # ~4 h at ~7.9 blocks/s
logs, b, span = [], LAUNCH_BLOCK, 10000
while b <= end:
    e = min(end, b + span - 1)
    try:
        logs += rpc.call("eth_getLogs", [{"address": T, "topics": [TRANSFER], "fromBlock": hex(b), "toBlock": hex(e)}])
    except Exception as ex:  # noqa: BLE001
        if span > 1000:
            span = 1000
            continue
        out("LOGERR", b, str(ex)[:80])
    b = e + 1
tr = []
for lg in logs:
    if len(lg["topics"]) < 3:
        continue
    tr.append((int(lg["blockNumber"], 16), int(lg["logIndex"], 16), lg["transactionHash"],
               "0x" + lg["topics"][1][-40:], "0x" + lg["topics"][2][-40:], int(lg["data"], 16) / 1e18))
tr.sort()
out("LOGS4H", len(tr), f"blocks {LAUNCH_BLOCK}-{end}")
bt_cache = {}


def btime(n):
    if n not in bt_cache:
        bt_cache[n] = int(rpc.call("eth_getBlockByNumber", [hex(n), False])["timestamp"], 16)
    return bt_cache[n]


# block -> time by interpolation from a few anchors
anchors = [LAUNCH_BLOCK + i * 14_250 for i in range(0, 9)]
ats = [(a, btime(a)) for a in anchors]


def time_of(blk):
    for (a1, t1), (a2, t2) in zip(ats, ats[1:]):
        if a1 <= blk <= a2:
            return t1 + (t2 - t1) * (blk - a1) / (a2 - a1)
    return ats[-1][1]


for addr in (CREATOR, FEE_RECIPIENT, "0xe2e105d3f7209a9da11f83ccf3e7398a753823f1", "0x836b336fca26913176efc45a5a6e5e72cd7bd13b",
             "0x871751aa324b9a148961302a4c1316084862c0b7", "0xc39f7e7ea5f6b65a384e76cc6225f9b5a872fbc5",
             "0x6b1216a40b65c83e9c9e18a562c446697b8cf8ec", "0xfa7e0e2781d69db75cd49260e9b582464448bb9f",
             "0x17d104bb5dd6901192dc68cef4f17c0e1768963d", "0xb1000000096bd2f8ca9b6883182eccaf31e7c3fd"):
    out("CODE", addr, code_kind(addr))
# what the launch tx did, leg by leg
for x in tr:
    if x[2] == "0x0b6bcc14ed6dea863afa3aa1dba425984d8754cc10a880258078039cd036b464":
        out("LAUNCHTX", f"li={x[1]}", f"{x[3][:10]}->{x[4]}", f"{x[5] / 1e7:.2f}% supply")
# The pool side: addresses that both send to many and receive from many (PoolManager / routers)
send_n = collections.Counter(x[3] for x in tr)
recv_n = collections.Counter(x[4] for x in tr)
pools = {a for a, n in send_n.most_common(8) if n >= 50 and recv_n[a] >= 50}
out("POOLSIDE", sorted(pools), [(a[:10], send_n[a], recv_n[a]) for a in pools])
# tree: start from the launch-tx recipients; add any wallet that got tokens from a tree wallet
# directly (not via the pool side), or in a transaction the tree wallet itself sent
launch_rcpt = {x[4] for x in tr if x[0] == LAUNCH_BLOCK and x[4] not in pools and x[4] != ZERO}
tree = set(launch_rcpt) | {CREATOR}
txfrom = {}


def sender(txh):
    if txh not in txfrom:
        txfrom[txh] = (rpc.call("eth_getTransactionByHash", [txh]) or {}).get("from", "").lower()
    return txfrom[txh]


changed = True
while changed:
    changed = False
    for x in tr:
        f, t = x[3], x[4]
        if t in tree or t in pools or t == ZERO:
            continue
        if f in tree or (f in pools and x[0] <= LAUNCH_BLOCK + 2000 and sender(x[2]) in tree):
            tree.add(t)
            changed = True
out("TREE", len(tree), "wallets in the launch bundle tree")
got = collections.defaultdict(float)
sold = collections.defaultdict(float)
sold_at = collections.defaultdict(list)
for x in tr:
    if x[4] in tree:
        got[x[4]] += x[5]
    if x[3] in tree and x[4] in pools:
        sold[x[3]] += x[5]
        sold_at[x[3]].append((x[0], x[5]))
total_sold = sum(sold.values())
out("TREE_SOLD", f"{total_sold / 1e7:.2f}% of supply sold into the pool side within 4 h")
# price at sale: nearest stored snapshot price (HYPE per token)
snaps = q("SELECT extract(epoch FROM captured_at)::float AS t, price_hype::float AS p FROM token_market_snapshots "
          "WHERE chain_id = :c AND token = :t AND captured_at < to_timestamp(:e) ORDER BY captured_at", c=CHAIN, t=T,
          e=time_of(end) + 3600)
hype_est = 0.0
by_hour = collections.defaultdict(float)
for w, lst in sold_at.items():
    for blk, amt in lst:
        tt = time_of(blk)
        near = min(snaps, key=lambda s: abs(s["t"] - tt)) if snaps else None
        if near:
            hype_est += amt * near["p"]
        by_hour[int((tt - time_of(LAUNCH_BLOCK)) // 1800) * 30] += amt
out("TREE_HYPE_EST", f"~{hype_est:.0f} HYPE at the nearest snapshot price (upper bound; ignores price impact)")
out("TREE_SELL_TIMING", [(f"+{k}m", f"{v / 1e7:.2f}%") for k, v in sorted(by_hour.items())])
out("FIRST_SNAPSHOT", ts(snaps[0]["t"]) if snaps else "-", snaps[0]["p"] if snaps else "")
for w in sorted(tree, key=lambda a: -got[a])[:30]:
    first = next((x[0] for x in tr if x[4] == w), None)
    out("TW", w, f"got={got[w] / 1e7:.2f}%", f"sold={sold[w] / 1e7:.2f}%", f"first=+{(first or 0) - LAUNCH_BLOCK}blk",
        "muted" if w in MUTED else "blocked" if w in BLOCKED else "")
# are today's top holders connected to the tree (received YTR straight from a tree wallet)?
bal = collections.defaultdict(float)
for x in tr:
    bal[x[3]] -= x[5]
    bal[x[4]] += x[5]
direct = collections.defaultdict(float)
for x in tr:
    if x[3] in tree and x[4] not in tree and x[4] not in pools and x[4] != ZERO:
        direct[x[4]] += x[5]
out("DIRECT_FROM_TREE", len(direct), "non-tree wallets got YTR straight from a tree wallet in 4 h",
    [(a[:10], f"{v / 1e7:.2f}%") for a, v in sorted(direct.items(), key=lambda kv: -kv[1])[:10]])
out("FEE_RECIPIENT_IN_TREE", FEE_RECIPIENT in tree, f"got={got.get(FEE_RECIPIENT, 0) / 1e7:.3f}%")
# who sends the periodic small transfers to 0x91db3c43 (tracked; 33 TRANSFER_INs)?
for w in ("0x91db3c4396966e0d768689cf75f31d60e0422101", "0x246730c82b24ebe75c285c84b734e7415a0c8d7e"):
    rows = q("SELECT tx_hash FROM trades WHERE chain_id = :c AND token = :t AND wallet = :w ORDER BY block_number LIMIT 3",
             c=CHAIN, t=T, w=w)
    for r in rows[:2]:
        txn = rpc.call("eth_getTransactionByHash", [r["tx_hash"]]) or {}
        out("PERIODIC", w[:10], r["tx_hash"][:12], "from", txn.get("from"), "to", txn.get("to"),
            f"value={int(txn.get('value', '0x0'), 16) / 1e18:.3f}", "input", (txn.get("input") or "")[:10])
out("PART_A_DONE", f"{time.time() - T0:.0f}s")

# ---------------------------------------------------------------- B. runner study (SQL-side)
HUSD = q("SELECT hype_usd::float AS u FROM hype_usd_rates ORDER BY observed_at DESC LIMIT 1")[0]["u"]
study = q("""
WITH r AS (SELECT date_trunc('hour', observed_at) AS h, avg(hype_usd)::float AS u FROM hype_usd_rates
           WHERE observed_at > now() - interval '32 days' GROUP BY 1),
s AS (SELECT s.token, s.captured_at AS t, s.price_hype::float AS p, s.mcap_hype::float * coalesce(r.u, :hu) AS usd
      FROM token_market_snapshots s LEFT JOIN r ON r.h = date_trunc('hour', s.captured_at)
      WHERE s.chain_id = :c AND s.captured_at > now() - interval '30 days' AND s.mcap_hype > 0 AND s.price_hype > 0),
k AS (SELECT token, min(t) FILTER (WHERE usd >= 50000) AS t50 FROM s GROUP BY token HAVING max(usd) >= 50000),
j AS (SELECT s.*, k.t50 FROM s JOIN k USING (token))
SELECT j.token, extract(epoch FROM j.t50)::bigint AS t50,
       (array_agg(j.p ORDER BY j.t) FILTER (WHERE j.t >= j.t50))[1] AS p50,
       max(j.p) FILTER (WHERE j.t >= j.t50) AS pmax,
       (array_agg(j.p ORDER BY j.t) FILTER (WHERE j.t >= j.t50 + interval '24 hours'))[1] AS p24,
       (array_agg(j.p ORDER BY j.t) FILTER (WHERE j.t >= j.t50 + interval '6 hours'))[1] AS p6,
       max(j.usd) AS peak, (array_agg(j.usd ORDER BY j.t DESC))[1] AS last_usd,
       extract(epoch FROM max(j.t))::bigint AS last_t,
       extract(epoch FROM min(j.t) FILTER (WHERE j.usd >= 100000))::bigint AS t100,
       extract(epoch FROM min(j.t) FILTER (WHERE j.usd >= 500000))::bigint AS t500,
       extract(epoch FROM min(j.t) FILTER (WHERE j.usd >= 1000000))::bigint AS t1m,
       p.symbol, p.launchpad, extract(epoch FROM p.launched_at)::bigint AS launch
FROM j LEFT JOIN token_profiles p ON p.chain_id = :c AND p.address = j.token
GROUP BY j.token, j.t50, p.symbol, p.launchpad, p.launched_at""", c=CHAIN, hu=HUSD)
out("STUDY", len(study), "tokens reached $50K in 30 days", f"hype_usd={HUSD}")
toks = [s["token"] for s in study]
early = collections.defaultdict(dict)        # token -> wallet -> (first buy ts, hype)
if toks:
    for r in q("""SELECT t.token, t.wallet, extract(epoch FROM min(t.block_time))::bigint AS f,
                         sum(coalesce(t.hype_wei, 0))::float / 1e18 AS h
                  FROM trades t WHERE t.chain_id = :c AND t.kind = 'BUY' AND t.token = ANY(:toks)
                  GROUP BY t.token, t.wallet""", c=CHAIN, toks=toks):
        early[r["token"]][r["wallet"]] = (r["f"], r["h"])
for s in study:
    launch = s["launch"] or s["t50"]
    s["age50"] = (s["t50"] - launch) / 60
    ew = early.get(s["token"], {})
    s["indep"] = {w for w, (f, h) in ew.items() if f <= s["t50"] and f - launch > 60 and w not in MUTED and w not in BLOCKED}
    s["snip"] = {w for w, (f, h) in ew.items() if f - launch <= 60}
    s["late"] = {w for w, (f, h) in ew.items() if f > s["t50"] and w not in MUTED and w not in BLOCKED}
    s["peak_x"] = (s["pmax"] / s["p50"]) if s["p50"] else None
    s["x24"] = (s["p24"] / s["p50"]) if s["p24"] and s["p50"] else None
    s["x6"] = (s["p6"] / s["p50"]) if s["p6"] and s["p50"] else None
# socials for the study set (Agora detail), and Montra fee / creator / bundle facts for Montra tokens
for s in study:
    try:
        j = http.get(f"https://api.agoradex.app/api/tokens/{s['token']}", timeout=12).json()
    except Exception:  # noqa: BLE001
        j = {}
    links = (j or {}).get("links") or {}
    s["x"] = bool(links.get("x") or links.get("twitter"))
    s["tg"] = bool(links.get("telegram"))
    s["web"] = bool(links.get("website"))
    s["creator"] = (j or {}).get("creator")
    s["holders"] = (j or {}).get("holders")
    time.sleep(0.1)


def cls(s):
    return "1M+" if s["peak"] >= 1e6 else "500K-1M" if s["peak"] >= 5e5 else "100K-500K" if s["peak"] >= 1e5 else "50K-100K"


def med(v, f="{:.1f}"):
    v = [x for x in v if x is not None]
    return f.format(st.median(v)) if v else "-"


groups = collections.defaultdict(list)
for s in study:
    groups[cls(s)].append(s)
for g in ("1M+", "500K-1M", "100K-500K", "50K-100K"):
    ss = groups.get(g, [])
    if not ss:
        out("GROUP", g, 0)
        continue
    n = len(ss)
    out("GROUP", g, n, f"pads={collections.Counter(s['launchpad'] for s in ss).most_common(4)}",
        f"age_at_50K_min_median={med([s['age50'] for s in ss])}",
        f"indep_tracked_before_50K_median={med([len(s['indep']) for s in ss])}",
        f"snipers_median={med([len(s['snip']) for s in ss])}",
        f"X={sum(s['x'] for s in ss)}/{n} TG={sum(s['tg'] for s in ss)}/{n} web={sum(s['web'] for s in ss)}/{n}",
        f"x6h_from_50K={med([s['x6'] for s in ss], '{:.2f}')}", f"x24h_from_50K={med([s['x24'] for s in ss], '{:.2f}')}",
        f"peak_x_from_50K={med([s['peak_x'] for s in ss], '{:.2f}')}",
        f"now_vs_peak={med([s['last_usd'] / s['peak'] for s in ss], '{:.2f}')}",
        f"holders_now_median={med([s['holders'] for s in ss], '{:.0f}')}")
# continuation odds from the $50K checkpoint, by feature
reached = lambda s, th: s["peak"] >= th  # noqa: E731
for name, f in (("all", lambda s: True), ("montra", lambda s: s["launchpad"] == "montra"),
                ("eleos", lambda s: s["launchpad"] == "eleos"),
                ("X+web", lambda s: s["x"] and s["web"]), ("no X", lambda s: not s["x"]),
                ("age50<60m", lambda s: s["age50"] < 60), ("age50 1-6h", lambda s: 60 <= s["age50"] < 360),
                ("age50>6h", lambda s: s["age50"] >= 360),
                ("indep>=3", lambda s: len(s["indep"]) >= 3), ("indep=0", lambda s: len(s["indep"]) == 0),
                ("montra+X+web+indep>=2", lambda s: s["launchpad"] == "montra" and s["x"] and s["web"] and len(s["indep"]) >= 2)):
    ss = [s for s in study if f(s)]
    if not ss:
        continue
    out("ODDS", name, f"n={len(ss)}", f"to100K={sum(reached(s, 1e5) for s in ss) / len(ss):.0%}",
        f"to250K={sum(reached(s, 2.5e5) for s in ss) / len(ss):.0%}", f"to500K={sum(reached(s, 5e5) for s in ss) / len(ss):.0%}",
        f"to1M={sum(reached(s, 1e6) for s in ss) / len(ss):.0%}",
        f"x24_median={med([s['x24'] for s in ss], '{:.2f}')}", f"x24>1={sum(1 for s in ss if s['x24'] and s['x24'] > 1)}/{sum(1 for s in ss if s['x24'])}")
for s in sorted(study, key=lambda s: -s["peak"])[:40]:
    out("RUNNER", s["token"], (s["symbol"] or "")[:12], s["launchpad"], f"peak=${s['peak']:,.0f}", f"now=${s['last_usd']:,.0f}",
        f"age50={s['age50']:.0f}m", f"to100K={(s['t100'] - (s['launch'] or s['t50'])) / 3600:.1f}h" if s["t100"] else "",
        f"indep={len(s['indep'])}", f"snip={len(s['snip'])}", f"X={int(s['x'])}W={int(s['web'])}TG={int(s['tg'])}",
        f"holders={s['holders']}", f"x24={s['x24']:.2f}" if s["x24"] else "x24=-", f"peakx={s['peak_x']:.1f}" if s["peak_x"] else "",
        f"creator={(s['creator'] or '')[:10]}")
# wallets early (before $50K, not in the first minute) in many winners vs losers
hits, seen = collections.Counter(), collections.Counter()
for s in study:
    for w in s["indep"]:
        seen[w] += 1
        if s["peak"] >= 250_000:
            hits[w] += 1
rank = {r["address"]: r["rank"] for r in q(
    "SELECT e.address, e.rank FROM leaderboard_snapshot_entries e WHERE e.snapshot_id = "
    "(SELECT max(id) FROM leaderboard_snapshots WHERE chain_id = :c AND complete AND row_count > 50)", c=CHAIN)}
for w, n in sorted(seen.items(), key=lambda kv: (-hits[kv[0]], -kv[1]))[:25]:
    out("EARLYW", w, f"early_in_250K+={hits[w]}", f"early_in_any_50K+={n}", f"hit={hits[w] / n:.0%}", f"rank={rank.get(w)}")
# creators that launched more than one study token
cr = collections.Counter(s["creator"] for s in study if s["creator"])
out("REPEAT_CREATORS", [(c[:10], n) for c, n in cr.most_common(8) if n > 1])
out("DONE", f"{time.time() - T0:.0f}s")
PY_YUTORI
    timeout 1500 docker compose run -T --rm --no-deps -e PYTHONPATH=/app -v /tmp/elysium-probe:/probe:ro --entrypoint python tracker /probe/run.py 2>&1 | cut -c1-420 || true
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
