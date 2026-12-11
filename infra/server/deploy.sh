#!/usr/bin/env bash
# Deploy commit hiện tại (đã commit) lên server tự host. Chạy từ máy dev bằng Git Bash:
#   infra/server/deploy.sh [user@host] [git-ref]
# Không cần quyền GitHub trên server: gửi bản `git archive` qua SSH rồi build tại chỗ.
set -euo pipefail

TARGET="${1:-${ADSOS_DEPLOY_TARGET:-thang30401@192.168.8.40}}"
REF="${2:-HEAD}"
REMOTE_DIR="${ADSOS_DEPLOY_DIR:-/opt/vextech/ads-business-os}"
ROOT="$(git rev-parse --show-toplevel)"
SHA="$(git -C "$ROOT" rev-parse --short "$REF")"

echo "Deploy $SHA → $TARGET:$REMOTE_DIR"
ssh -o BatchMode=yes "$TARGET" "test -f '$REMOTE_DIR/infra/server/.env'" \
  || { echo "Thiếu $REMOTE_DIR/infra/server/.env trên server (xem infra/server/env.example)." >&2; exit 1; }

# Giải nén đè mã nguồn; .env và dữ liệu Postgres (volume Docker) không nằm trong archive nên được giữ nguyên.
git -C "$ROOT" archive --format=tar "$REF" | ssh -o BatchMode=yes "$TARGET" \
  "mkdir -p '$REMOTE_DIR' && tar -x -C '$REMOTE_DIR' && echo '$SHA' > '$REMOTE_DIR/DEPLOYED_COMMIT'"

ssh -o BatchMode=yes "$TARGET" "cd '$REMOTE_DIR/infra/server' && docker compose --env-file .env up -d --build --remove-orphans && docker compose ps"

for i in $(seq 1 30); do
  if ssh -o BatchMode=yes "$TARGET" "curl -fsS http://127.0.0.1:8000/health >/dev/null && curl -fsS -o /dev/null http://127.0.0.1:3100/login"; then
    echo "OK: API và web phản hồi ($SHA)"; exit 0
  fi
  sleep 5
done
echo "API/web chưa phản hồi sau 150s — xem: ssh $TARGET 'cd $REMOTE_DIR/infra/server && docker compose logs --tail 100'" >&2
exit 1
