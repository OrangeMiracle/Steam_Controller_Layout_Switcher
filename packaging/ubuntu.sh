#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
umask 022
# Keep checkout and dependency source paths out of embedded Rust diagnostics.
sep=$(printf '\037')
flags=${CARGO_ENCODED_RUSTFLAGS:-$(printf '%s' "${RUSTFLAGS:-}" | tr -s ' ' '\037')}
export CARGO_ENCODED_RUSTFLAGS="${flags:+$flags$sep}--remap-path-prefix=$PWD=/src${sep}--remap-path-prefix=${CARGO_HOME:-$HOME/.cargo}=/cargo"
cargo build --locked --release
cargo build --locked --release --manifest-path desktop/Cargo.toml

# Build entirely in a staging tree. No changes to /usr or Steam.
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
trap 'exit 1' HUP INT TERM
stage="$work/debian/scs"
install -d -m755 "$stage" "$stage/DEBIAN"
install -Dm755 target/release/scs "$stage/usr/bin/scs"
install -Dm755 desktop/target/release/scs-desktop "$stage/usr/bin/scs-desktop"
install -Dm644 packaging/scs.desktop "$stage/usr/share/applications/org.steamcontrollerswitcher.Desktop.desktop"
install -Dm644 LICENSE "$stage/usr/share/doc/scs/copyright"
arch=$(dpkg --print-architecture)
version=$(sed -n 's/^version = "\(.*\)"/\1/p' Cargo.toml | head -1 | tr -d '\r')
# Local builds use a reserved, non-deliverable address unless the packager supplies one.
maintainer="Steam Controller Switcher contributors <${DEBEMAIL:-scs@localhost.invalid}>"
cat > "$work/debian/control" <<EOF
Source: scs
Maintainer: $maintainer

Package: scs
Architecture: any
Description: Steam Input layout switcher and offline library browser
EOF
shlibs=$(cd "$work" && dpkg-shlibdeps -O debian/scs/usr/bin/scs debian/scs/usr/bin/scs-desktop)
depends=${shlibs#shlibs:Depends=}
[ -n "$depends" ] && [ "$depends" != "$shlibs" ] || exit 1
cat > "$stage/DEBIAN/control" <<EOF
Package: scs
Version: $version
Architecture: $arch
Maintainer: $maintainer
Section: games
Priority: optional
Depends: $depends, xdg-utils, adwaita-icon-theme, librsvg2-common
Description: Steam Input layout switcher and offline library browser
EOF
artifact="scs_${version}_${arch}.deb"
dpkg-deb --root-owner-group --build "$stage" "$work/$artifact"
mkdir -p dist
mv "$work/$artifact" "dist/$artifact"
