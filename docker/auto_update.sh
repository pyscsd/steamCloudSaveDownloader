#!/bin/sh

if [ "${AUTO_UPDATE:-false}" != true ]; then
    exit 0
fi

package=scsd
if command -v scsd-web > /dev/null 2>&1; then
    package=scsd-web
fi

exec pipx upgrade --global "$package"
