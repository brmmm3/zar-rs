#!/bin/sh
set -eu

# The caller builds and stages all platform-native resources before deploying.
mvn -f bindings/jzarlib-ffm/pom.xml deploy
mvn -f bindings/jzarlib-jni/pom.xml deploy
