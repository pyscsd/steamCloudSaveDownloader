#!/bin/sh

if [ "${AUTO_UPDATE:-false}" != true ]; then
    exit 0
fi

exec pipx upgrade --global scsd
