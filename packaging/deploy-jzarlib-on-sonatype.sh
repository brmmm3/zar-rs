#!/bin/sh
set -eu

: "${GPG_KEY_ID:?GPG_KEY_ID is required}"
export MAVEN_OPTS="${MAVEN_OPTS:-} -Dgpg.keyname=$GPG_KEY_ID"

# The caller builds and stages all platform-native resources before deploying.
deploy_central() {
    pom=$1
    if [ -n "${GPG_PASSPHRASE:-}" ]; then
        mvn -Dgpg.passphrase="$GPG_PASSPHRASE" -f "$pom" -Pcentral deploy
    else
        mvn -f "$pom" -Pcentral deploy
    fi
}

deploy_central bindings/jzarlib-ffm/pom.xml
deploy_central bindings/jzarlib-jni/pom.xml