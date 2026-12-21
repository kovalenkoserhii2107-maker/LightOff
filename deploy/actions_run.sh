#!/usr/bin/env bash
# Запуск бота в GitHub Actions однією «зміною».
# База (підписники) зберігається між змінами у гілці bot-state в ЗАШИФРОВАНОМУ вигляді
# (ключ — BOT_TOKEN), бо репозиторій публічний.
set -uo pipefail

DB="${DB_PATH:-data/bot.db}"
STATE_BRANCH="${STATE_BRANCH:-bot-state}"
STATE_DIR="$(mktemp -d)"
LAST_HASH=""

mkdir -p "$(dirname "$DB")"

db_hash() {
  python - "$1" <<'PY'
import hashlib, sqlite3, sys
db = sqlite3.connect(sys.argv[1]); h = hashlib.sha256()
for q in ("SELECT chat_id, region, grp FROM subscriptions ORDER BY 1,2,3",
          "SELECT region, grp, day, slots FROM schedules ORDER BY 1,2,3",
          "SELECT region FROM regions_state ORDER BY 1",
          "SELECT * FROM users ORDER BY 1",
          "SELECT * FROM admins ORDER BY 1",
          "SELECT * FROM meta ORDER BY 1"):
    try:
        for row in db.execute(q):
            h.update(repr(row).encode())
    except sqlite3.Error:
        h.update(q.encode())
print(h.hexdigest())
PY
}

restore() {
  if git fetch -q --depth=1 origin "$STATE_BRANCH" 2>/dev/null; then
    if git show FETCH_HEAD:bot.db.enc > "$STATE_DIR/bot.db.enc" 2>/dev/null &&
       openssl enc -d -aes-256-cbc -pbkdf2 -iter 200000 -pass env:BOT_TOKEN \
         -in "$STATE_DIR/bot.db.enc" -out "$DB" 2>/dev/null; then
      echo "Базу відновлено з гілки $STATE_BRANCH"
      LAST_HASH="$(db_hash "$DB")"
      return
    fi
    echo "::warning::Не вдалося розшифрувати збережену базу (змінився BOT_TOKEN?). Починаю з чистої."
    rm -f "$DB"
  else
    echo "Збереженої бази ще немає — перший запуск."
  fi
}

save() {
  [ -f "$DB" ] || return 0
  python - "$DB" "$STATE_DIR/snapshot.db" <<'PY'
import sqlite3, sys
src = sqlite3.connect(sys.argv[1]); dst = sqlite3.connect(sys.argv[2])
src.backup(dst); dst.close(); src.close()
PY
  # Хеш лише таблиць, що мають значення (кеш фото і час перевірки не рахуємо)
  local hash
  hash="$(db_hash "$STATE_DIR/snapshot.db")"
  if [ "$hash" = "$LAST_HASH" ]; then
    return 0
  fi
  openssl enc -aes-256-cbc -pbkdf2 -iter 200000 -salt -pass env:BOT_TOKEN \
    -in "$STATE_DIR/snapshot.db" -out "$STATE_DIR/bot.db.enc" || return 1
  local work="$STATE_DIR/push"
  rm -rf "$work" && mkdir -p "$work"
  (
    cd "$work" &&
    git init -q &&
    git checkout -q -b "$STATE_BRANCH" &&
    cp "$STATE_DIR/bot.db.enc" bot.db.enc &&
    printf 'Зашифрований стан бота (підписки). Не редагувати вручну.\n' > README.md &&
    git add bot.db.enc README.md &&
    git -c user.name="lightoff-bot" -c user.email="lightoff-bot@users.noreply.github.com" \
      commit -q -m "state $(date -u +%FT%TZ)" &&
    git push -q -f "$REPO_URL" "$STATE_BRANCH"
  ) && LAST_HASH="$hash" && echo "Стан збережено ($(date -u +%T))" || echo "::warning::Не вдалося зберегти стан"
}

# Чи з'явилася в main новіша версія коду — тоді завершуємо зміну, щоб одразу стартувала нова
new_version() {
  [ -n "${GITHUB_SHA:-}" ] || return 1
  local head
  head="$(git ls-remote "$REPO_URL" refs/heads/main 2>/dev/null | cut -f1)"
  [ -n "$head" ] && [ "$head" != "$GITHUB_SHA" ]
}

restore

DEADLINE=$(( $(date +%s) + ${MAX_RUNTIME:-20400} ))
STOP=0
BOT_PID=""
trap 'STOP=1; [ -n "$BOT_PID" ] && kill -TERM "$BOT_PID" 2>/dev/null' TERM INT

# Бот перезапускається, якщо впав (наприклад, тимчасово недоступний Telegram)
while [ "$STOP" = 0 ]; do
  LEFT=$(( DEADLINE - $(date +%s) ))
  [ "$LEFT" -gt 60 ] || break
  MAX_RUNTIME="$LEFT" python -m lightoff &
  BOT_PID=$!
  while kill -0 "$BOT_PID" 2>/dev/null; do
    for _ in $(seq 60); do
      kill -0 "$BOT_PID" 2>/dev/null || break
      # під час зупинки чекаємо коротко: після Cancel GitHub дає лише ~10 с, а треба ще зберегти стан
      if [ "$STOP" = 1 ]; then sleep 1; continue; fi
      sleep 10 &
      wait $! 2>/dev/null   # wait переривається сигналом одразу, а sleep — ні
      [ "$STOP" = 1 ] && break
    done
    save
    if [ "$STOP" = 0 ] && new_version; then
      echo "У main нова версія — завершую зміну, щоб її запустити"
      STOP=1
      kill -TERM "$BOT_PID" 2>/dev/null
    fi
  done
  wait "$BOT_PID"
  CODE=$?
  save
  [ "$CODE" = 0 ] && break
  [ "$STOP" = 1 ] && break
  echo "::warning::Бот завершився з кодом $CODE, перезапуск через 30 с"
  sleep 30 &
  wait $! 2>/dev/null
done
save
exit 0
