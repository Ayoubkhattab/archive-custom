#!/bin/bash
set -e

echo "Starting Paperless Celery Worker..."

cd /usr/src/paperless/src

echo "Waiting for database..."
until pg_isready -h "${PAPERLESS_DBHOST:-postgres}" -p "${PAPERLESS_DBPORT:-5432}" -U "${PAPERLESS_DBUSER:-paperless}" > /dev/null 2>&1; do
  sleep 1
done
echo "Database is ready."

echo "Waiting for Redis..."
until python -c "
import os, redis
redis.Redis.from_url(os.environ.get('PAPERLESS_REDIS', 'redis://broker:6379/0')).ping()
" 2>/dev/null; do
  sleep 1
done
echo "Redis is ready."

# Same flags as the upstream image: mingle/gossip only add broker chatter and
# startup delay for a single worker node.
#
# Lower CPU priority than the AI model: OCR and Ollama share the host's cores,
# and at equal priority a batch of documents being processed makes every chat
# answer crawl. With nice 10 background work still uses every idle core but
# yields them the moment a question is being answered. (Raising niceness needs
# no privileges, so this works under no-new-privileges.)
#
# Three workers (see src/documents/routing.py):
#   main   scans, and whatever else waits when it has a free slot
#   fast   files that need no text recognition, so they never wait for a book;
#          after them pictures, until it is known whether they have text
#   index  the AI index, which can only be changed by one task at a time
start_worker() {
  local name=$1 queues=$2
  shift 2
  nice -n "${CELERY_NICE:-10}" \
    celery -A paperless worker --hostname "${name}@%h" --queues "$queues" \
      --loglevel=info --without-mingle --without-gossip "$@" &
}

# Files that need no text recognition: by the cores, unless a number is set.
fast_workers="${PAPERLESS_FAST_TASK_WORKERS:-auto}"
if [ "$fast_workers" = auto ]; then
  fast_workers=$(($(nproc) / 6))
  [ "$fast_workers" -lt 2 ] && fast_workers=2
  [ "$fast_workers" -gt 8 ] && fast_workers=8
fi

start_worker main urgent,fast,pictures,celery
start_worker fast fast,pictures --concurrency "$fast_workers"
# Keeps the language model in memory while it runs, so not for longer than needed.
start_worker index index --concurrency 1 --max-tasks-per-child 1

# "docker stop" reaches only this shell: pass it on, so that the workers can
# finish or give back what they hold.
stopping=0
stop_workers() {
  stopping=1
  kill -TERM $(jobs -p) 2>/dev/null || true
}
trap stop_workers TERM INT

# If one of them ends, end the container: Docker restarts it with all three.
set +e
wait -n
code=$?
[ "$stopping" = 1 ] && code=0 || echo "A Celery worker ended (code $code), restarting."
kill -TERM $(jobs -p) 2>/dev/null
wait
exit "$code"
