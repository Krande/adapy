#!/bin/sh
# `run` step of the adacpp release-watch (deputy.toml). deputy rewrites the LOWER bound of the
# `ada-cpp = ">=X,<Y"  # release-watch: adacpp` pins in pixi.toml; this moves the upper bound
# with it -- the next minor for a 0.x release, the next major from 1.0 -- so a new minor of
# adacpp does not leave a pin like ">=0.59.0,<0.59" that nothing satisfies. pixi lock runs next.
set -eu
v="${DEPUTY_VERSION_ADACPP:?DEPUTY_VERSION_ADACPP is set by deputy release-watch}"
major="${v%%.*}"
rest="${v#*.}"
minor="${rest%%.*}"
if [ "$major" = 0 ]; then
  upper="0.$((minor + 1))"
else
  upper="$((major + 1))"
fi
v_re="$(printf '%s' "$v" | sed 's/\./\\./g')"
sed -i -E "s/^(ada-cpp = \">=${v_re},<)[0-9.]+(\"  # release-watch: adacpp)\$/\1${upper}\2/" pixi.toml
n="$(grep -c "^ada-cpp = \">=${v_re},<${upper}\"  # release-watch: adacpp\$" pixi.toml || true)"
if [ "$n" -lt 1 ]; then
  echo "adacpp_pin_upper_bound: no ada-cpp pin at >=${v},<${upper} in pixi.toml" >&2
  exit 1
fi
echo "ada-cpp pins: >=${v},<${upper} (${n})"
