#!/bin/sh
# Instala engram-cli (Linux o macOS) desde el último release de GitHub, verificando su checksum.
# Uso: sh install.sh            (DESTINO=carpeta cambia ~/.local/bin; VERSION=v1.2.3 fija la versión)
set -eu
repo="${ENGRAM_CLI_REPO:-bleonbiserbox/engram-grupal}"
os="${ENGRAM_CLI_OS:-$(uname -s | tr '[:upper:]' '[:lower:]')}"
arch="${ENGRAM_CLI_ARCH:-$(uname -m)}"
case "$arch" in x86_64 | amd64) arch=amd64 ;; aarch64 | arm64) arch=arm64 ;; *) echo "arquitectura no soportada: $arch" >&2; exit 1 ;; esac
case "$os" in linux | darwin) ;; *) echo "sistema no soportado: $os (en Windows usa install.ps1)" >&2; exit 1 ;; esac
if [ -n "${VERSION:-}" ]; then base="https://github.com/$repo/releases/download/$VERSION"; else base="https://github.com/$repo/releases/latest/download"; fi
base="${ENGRAM_CLI_BASE:-$base}"
name="engram-cli_${os}_${arch}"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
curl -fsSL "$base/$name" -o "$tmp/$name"
curl -fsSL "$base/checksums.txt" -o "$tmp/checksums.txt"
want="$(grep -E "[ *]$name\$" "$tmp/checksums.txt" | cut -d' ' -f1 | head -n1)"  # "hash  nombre" o "hash *nombre"
[ -n "$want" ] || { echo "checksums.txt no lista $name" >&2; exit 1; }
if command -v sha256sum >/dev/null 2>&1; then got="$(sha256sum "$tmp/$name" | cut -d' ' -f1)"; else got="$(shasum -a 256 "$tmp/$name" | cut -d' ' -f1)"; fi
[ "$got" = "$want" ] || { echo "el checksum no coincide: no se instala" >&2; exit 1; }
dest="${DESTINO:-$HOME/.local/bin}"
mkdir -p "$dest"
install -m 755 "$tmp/$name" "$dest/engram-cli"
echo "Instalado: $dest/engram-cli ($("$dest/engram-cli" version))"
case ":$PATH:" in *":$dest:"*) ;; *) echo "aviso: $dest no está en el PATH" >&2 ;; esac
