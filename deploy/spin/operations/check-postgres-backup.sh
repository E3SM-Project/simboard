#!/bin/sh
set -eu

if [ "$#" -ne 1 ]; then
    echo "Usage: $0 <daily-backup-directory>" >&2
    exit 2
fi

slot=$(date -u +%F)
base="$1/simboard-dev-$slot"
if [ ! -f "$base.ok" ] || [ ! -f "$base.dump" ] || [ ! -s "$base.dump" ]; then
    echo "No completed SimBoard dev PostgreSQL backup for $slot (UTC)" >&2
    exit 1
fi

echo "SimBoard dev PostgreSQL backup completed for $slot (UTC)"
