#!/usr/bin/env bash
# Controlled production release helper. It is inert unless --execute is given.
set -Eeuo pipefail
umask 077

usage() {
  cat <<'EOF'
Usage: deploy.sh --release-file PATH --authorization-id ID --authorize-release SHA [--execute]
The release file is root-owned, mode 0600, outside Git. Secrets remain in a
separate runtime env file. Without --execute, only local validation is run.
EOF
}

release_file=''; authorization_id=''; authorized_sha=''; execute=false
while (($#)); do
  case "$1" in
    --release-file) release_file=${2:?}; shift 2 ;;
    --authorization-id) authorization_id=${2:?}; shift 2 ;;
    --authorize-release) authorized_sha=${2:?}; shift 2 ;;
    --execute) execute=true; shift ;;
    -h|--help) usage; exit 0 ;;
    *) printf 'unknown argument: %s\n' "$1" >&2; exit 64 ;;
  esac
done
[[ -n "$release_file" && -n "$authorization_id" && "$authorized_sha" =~ ^[0-9a-f]{40}$ ]] || { printf '%s\n' 'release file, authorization ID, and 40-character SHA required' >&2; exit 64; }
[[ -f "$release_file" && ! -L "$release_file" ]] || { printf '%s\n' 'release file must be regular' >&2; exit 65; }
[[ $(stat -c '%a' "$release_file") == 600 && $(stat -c '%U' "$release_file") == root ]] || { printf '%s\n' 'release file must be root-owned mode 0600' >&2; exit 65; }

read_value() {
  local key=$1 value
  value=$(sed -n "s/^${key}=//p" "$release_file")
  [[ $(printf '%s\n' "$value" | wc -l) -eq 1 && -n "$value" ]] || { printf 'missing or duplicate %s\n' "$key" >&2; exit 65; }
  printf '%s' "$value"
}
validate_digest_image() { [[ $1 =~ ^ghcr\.io/[a-z0-9._/-]+@sha256:[0-9a-f]{64}$ ]] || { printf 'non-immutable GHCR image: %s\n' "$1" >&2; exit 65; }; }
validate_absolute_directory() { [[ $1 == /* && -d $1 && ! -L $1 ]] || { printf 'unsafe or absent directory: %s\n' "$1" >&2; exit 65; }; }
require_inactive() { ! systemctl is-active --quiet "$1" || { printf 'native service still active: %s\n' "$1" >&2; exit 75; }; }
require_not_enabled() { ! systemctl is-enabled --quiet "$1" || { printf 'native service remains enabled: %s\n' "$1" >&2; exit 75; }; }

export SGI_API_IMAGE=$(read_value SGI_API_IMAGE)
export SGI_WORKER_IMAGE=$(read_value SGI_WORKER_IMAGE)
export SGI_MIGRATIONS_IMAGE=$(read_value SGI_MIGRATIONS_IMAGE)
export SGI_FRONTEND_IMAGE=$(read_value SGI_FRONTEND_IMAGE)
export SGI_CERTIFICATE_DATA_DIR=$(read_value SGI_CERTIFICATE_DATA_DIR)
export SGI_REPORT_DATA_DIR=$(read_value SGI_REPORT_DATA_DIR)
export SGI_RUNTIME_ENV_FILE=$(read_value SGI_RUNTIME_ENV_FILE)
export SGI_BACKUP_DIR=$(read_value SGI_BACKUP_DIR)
export SGI_DATABASE_NAME=$(read_value SGI_DATABASE_NAME)
export SGI_NGINX_CONFIG=$(read_value SGI_NGINX_CONFIG)
export SGI_NGINX_ACTIVE_LINK=$(read_value SGI_NGINX_ACTIVE_LINK)
for image in "$SGI_API_IMAGE" "$SGI_WORKER_IMAGE" "$SGI_MIGRATIONS_IMAGE" "$SGI_FRONTEND_IMAGE"; do validate_digest_image "$image"; done
for directory in "$SGI_CERTIFICATE_DATA_DIR" "$SGI_REPORT_DATA_DIR" "$SGI_BACKUP_DIR"; do validate_absolute_directory "$directory"; done
[[ -f "$SGI_RUNTIME_ENV_FILE" && ! -L "$SGI_RUNTIME_ENV_FILE" && $(stat -c '%a' "$SGI_RUNTIME_ENV_FILE") == 600 && $(stat -c '%U' "$SGI_RUNTIME_ENV_FILE") == root ]] || { printf '%s\n' 'runtime env must be root-owned mode 0600' >&2; exit 65; }
[[ -f "$SGI_NGINX_CONFIG" && ! -L "$SGI_NGINX_CONFIG" && $(stat -c '%U' "$SGI_NGINX_CONFIG") == root ]] || { printf '%s\n' 'nginx candidate must be a root-owned regular file' >&2; exit 65; }
[[ -L "$SGI_NGINX_ACTIVE_LINK" ]] || { printf '%s\n' 'nginx active path must be an existing symbolic link' >&2; exit 65; }
[[ $SGI_DATABASE_NAME =~ ^[a-zA-Z_][a-zA-Z0-9_]*$ ]] || { printf '%s\n' 'invalid database name' >&2; exit 65; }

root=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd -P)
compose_file="$root/deployment/production/compose.yaml"
exec 9>/var/lock/sgi-production-release.lock
flock -n 9 || { printf '%s\n' 'another SGI release is active' >&2; exit 75; }
docker compose -f "$compose_file" --env-file "$release_file" config --quiet
printf '%s\n' 'dry-run validates Compose and pulls the four immutable images; it acquires the release lock but changes no service, database, Nginx, firewall, or persistent data'
docker compose -f "$compose_file" --env-file "$release_file" pull
for image in "$SGI_API_IMAGE" "$SGI_WORKER_IMAGE" "$SGI_MIGRATIONS_IMAGE" "$SGI_FRONTEND_IMAGE"; do
  docker image inspect "$image" --format '{{index .RepoDigests 0}}' | grep -F '@sha256:' >/dev/null
done
printf 'release=%s authorization=%s images=verified compose=valid\n' "$authorized_sha" "$authorization_id"
if [[ $execute != true ]]; then
  printf '%s\n' 'dry-run complete; no service, database, Nginx, firewall, or persistent data changed'
  exit 0
fi

available_kb=$(df --output=avail -k "$SGI_BACKUP_DIR" | tail -n1 | tr -d ' ')
[[ $available_kb -ge 5242880 ]] || { printf '%s\n' 'less than 5 GiB available for backup' >&2; exit 75; }
timestamp=$(date -u +%Y%m%dT%H%M%SZ); backup="$SGI_BACKUP_DIR/$timestamp"; mkdir -p "$backup"; chmod 700 "$backup"
systemctl stop sgi-worker.service sgi-api.service sgi-web.service
require_inactive sgi-worker.service; require_inactive sgi-api.service; require_inactive sgi-web.service
stage=backup
systemctl disable sgi-worker.service sgi-api.service sgi-web.service
require_not_enabled sgi-worker.service; require_not_enabled sgi-api.service; require_not_enabled sgi-web.service
safe_stop() { docker compose -f "$compose_file" --env-file "$release_file" stop api api-proxy worker frontend 2>/dev/null || true; }
on_error() {
  safe_stop
  if [[ $stage == backup ]]; then
    systemctl start sgi-api.service sgi-web.service sgi-worker.service || true
  else
    printf 'release stopped in safe state after migration boundary; do not restart native services or restore automatically\n' >&2
  fi
}
trap on_error ERR
# The shell (root) owns the redirected file; postgres only reads the database.
sudo -n -u postgres pg_dump --format=custom "$SGI_DATABASE_NAME" > "$backup/postgres.dump"
chmod 600 "$backup/postgres.dump"
pg_restore --list "$backup/postgres.dump" >/dev/null
tar --xattrs --acls -C / -czf "$backup/persistent-files.tar.gz" "${SGI_CERTIFICATE_DATA_DIR#/}" "${SGI_REPORT_DATA_DIR#/}"
(cd "$backup" && sha256sum postgres.dump persistent-files.tar.gz > SHA256SUMS)
cp "$release_file" "$backup/release-before.env"
docker compose -f "$compose_file" --env-file "$release_file" run --rm migrate -locations=filesystem:/flyway/sql validate
docker compose -f "$compose_file" --env-file "$release_file" run --rm migrate
stage=post-migration
docker compose -f "$compose_file" --env-file "$release_file" up -d --wait --no-deps api api-proxy worker frontend
docker compose -f "$compose_file" --env-file "$release_file" exec -T worker python -m backend.app.worker --once --worker-id production-validation
curl --fail --silent --show-error --max-time 10 http://127.0.0.1:13000/sgi/login >/dev/null
cp --preserve=mode,ownership "$SGI_NGINX_ACTIVE_LINK" "$backup/nginx-active-before.conf"
install -m 0644 -o root -g root "$SGI_NGINX_CONFIG" /etc/nginx/sites-available/sgi-container.conf
ln -sfn /etc/nginx/sites-available/sgi-container.conf "$SGI_NGINX_ACTIVE_LINK"
nginx -t && systemctl reload nginx
trap - ERR
printf 'release=%s backup=%s completed; native rollback is not automatic\n' "$authorized_sha" "$backup"

# Never automate Flyway undo, pg_restore, or file restoration. A human must
# assess schema/data compatibility and post-backup writes before rollback.
