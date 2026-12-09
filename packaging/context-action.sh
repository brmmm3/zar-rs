#!/bin/sh
set -eu

if [ "$#" -lt 4 ]; then
    echo "Usage: zarg-context ZARG ZARMOUNT ACTION PATH..." >&2
    exit 2
fi

zarg=$1
zarmount=$2
action=$3
shift 3

case "$action" in
    create)
        exec "$zarg" --context create -- "$@"
        ;;
    open|extract-here|extract-to|extract-to-folder|test|convert-to-zar|mount)
        ;;
    *)
        echo "Unknown ZAR context action: $action" >&2
        exit 2
        ;;
esac

pids=
for path do
    if [ "$action" = mount ]; then
        "$zarmount" --ask -- "$path" &
    else
        "$zarg" --context "$action" -- "$path" &
    fi
    pids="$pids $!"
done

status=0
for pid in $pids; do
    if ! wait "$pid"; then
        status=1
    fi
done
exit "$status"
