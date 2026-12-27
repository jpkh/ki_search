#!/usr/bin/env bash
# Run as the intended non-root service account (e.g. jpkh), not root.
set -euo pipefail
umask 077
here="$(cd "$(dirname "$BASH_SOURCE")" && pwd)"
source_db=""; dir=""; bind="127.0.0.1"; port="18766"; allow=(); write=()
install_python=0; install_service=0
while (($#)); do
    case "$1" in
        --source) source_db="${2:?}"; shift 2;;
        --install-dir) dir="${2:?}"; shift 2;;
        --bind) bind="${2:?}"; shift 2;;
        --port) port="${2:?}"; shift 2;;
        --allow-private-http) allow=(--allow-private-http); shift;;
        --enable-write) write=(--enable-write); shift;;
        --install-python-if-missing) install_python=1; shift;;
        --install-service) install_service=1; shift;;
        *) echo "Unknown argument: $1" >&2; exit 2;;
    esac
done
[[ -n "$source_db" && -f "$source_db" && -n "$dir" && "$dir" = /* && ! -e "$dir" ]] || {
    echo 'Specify an existing --source database and a fresh absolute --install-dir.' >&2; exit 2; }
# Restrict generated systemd path syntax.
[[ "$dir" =~ ^/[a-zA-Z0-9._/-]+$ && "$dir" != / ]] || { echo 'Use a simple absolute install path.' >&2; exit 2; }
user="$(id -un)"
[[ "$user" != root && "$user" =~ ^[a-zA-Z0-9_-]+$ ]] || { echo 'Run as intended non-root service account.' >&2; exit 2; }
if ! command -v python3 >/dev/null || ! python3 -c 'import sys; assert sys.version_info >= (3,10)' >/dev/null 2>&1; then
    [[ "$install_python" == 1 ]] || { echo 'Python 3.10+ needed; use --install-python-if-missing.' >&2; exit 2; }
    if command -v apt-get >/dev/null; then sudo apt-get update; sudo apt-get install -y python3
    elif command -v dnf >/dev/null; then sudo dnf install -y python3
    else echo 'Install Python 3.10+ using your OS package manager.' >&2; exit 2; fi
fi
python="$(command -v python3)"
"$python" -c 'import sys,sqlite3; assert sys.version_info >= (3,10)'
[[ "$python" =~ ^/[a-zA-Z0-9._/-]+$ ]] || { echo 'Use a system Python path without spaces.' >&2; exit 2; }
if [[ "$install_service" == 1 ]]; then
    command -v systemctl >/dev/null
    [[ ! -e /etc/systemd/system/ki-search-inventory.service ]] || { echo 'Service unit already exists; stop and review.' >&2; exit 2; }
fi
runtime="$here/runtime"
[[ -d "$runtime" ]] || runtime="$here/../plugins"
mkdir -p "$dir/app/runtime"
chmod 700 "$dir" "$dir/app" "$dir/app/runtime"
for f in inventory_server.py write_api.py windows_service.py; do cp "$here/$f" "$dir/app/$f"; done
for f in inventory_backend.py part_metadata.py footprint_aliases.py csv_ingest.py qrscan_core.py package_codes.py config.py client_config.py; do cp "$runtime/$f" "$dir/app/runtime/$f"; done
"$python" -B "$dir/app/inventory_server.py" init --source "$source_db" --data-dir "$dir/data" \
    --bind "$bind" --port "$port" "${allow[@]}" "${write[@]}"
"$python" -B "$dir/app/inventory_server.py" check --data-dir "$dir/data"
if [[ "$install_service" == 1 ]]; then
    unit="$(mktemp)"; trap 'rm -f -- "$unit"' EXIT
    cat > "$unit" <<EOF
[Unit]
Description=KI-Search Inventory Server
Wants=network-online.target
After=network-online.target

[Service]
Type=simple
User=$user
WorkingDirectory=$dir/app
ExecStart=$python -B $dir/app/inventory_server.py serve --data-dir $dir/data
Restart=on-failure
RestartSec=5
NoNewPrivileges=yes
PrivateTmp=yes
ProtectSystem=strict
ReadWritePaths=$dir/data
UMask=0077

[Install]
WantedBy=multi-user.target
EOF
    sudo install -m 0644 "$unit" /etc/systemd/system/ki-search-inventory.service
    sudo systemctl daemon-reload
    sudo systemctl enable --now ki-search-inventory.service
    echo 'Service installed. No firewall rules added.'
else
    echo "Prepared only. Run: $python -B $dir/app/inventory_server.py serve --data-dir $dir/data"
fi
echo "Tokens in $dir/data/read-token.txt (write-token.txt only if --enable-write)."
echo 'No dependency packages beyond Python standard library.'
