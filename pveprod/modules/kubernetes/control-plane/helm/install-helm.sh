#!/usr/bin/env bash
set -euo pipefail
umask 077

version=v4.3.2
fingerprint=208DD36ED5BB3745A16743A4C7C6FBB5B91C1155
bin_dir="$HOME/.local/bin"
upgrade=false

while (($#)); do
    case "$1" in
        --bin-dir)
            (($# >= 2)) || { echo "--bin-dir requires a directory" >&2; exit 2; }
            bin_dir="$2"
            shift 2
            ;;
        --upgrade) upgrade=true; shift ;;
        *) echo "Usage: $0 [--upgrade] [--bin-dir DIR]" >&2; exit 2 ;;
    esac
done

case "$(uname -s)/$(uname -m)" in
    Linux/x86_64) platform=linux-amd64; sha=d1c0278d46beab79582d7e50f5b3dc206944ba8e577cde618513fd07daa53983 ;;
    Darwin/arm64) platform=darwin-arm64; sha=6f3421de3a8cc2ac578c8cfb33b8edde290dde2871bc1bab12e24f2e5caeaa90 ;;
    Darwin/x86_64) platform=darwin-amd64; sha=9e0068e9ae18c441d27388190ee7f53ae65eba44bfe910b40bdac44c4b51fa71 ;;
    *) echo "Unsupported Helm management platform" >&2; exit 1 ;;
esac

mkdir -p "$bin_dir"
if [[ -x "$bin_dir/helm" ]]; then
    installed=$("$bin_dir/helm" version --template '{{.Version}}')
    if [[ "$installed" == "$version" ]]; then
        printf 'Helm %s already present in %s\n' "$version" "$bin_dir"
        exit 0
    fi
    if [[ "$upgrade" != true ]]; then
        printf 'Helm %s is installed. Review the selected release before using --upgrade.\n' "$installed" >&2
        exit 1
    fi
fi

work=$(mktemp -d)
staged_binary=
cleanup() {
    rm -rf "$work"
    if [[ -n "$staged_binary" ]]; then rm -f "$staged_binary"; fi
}
trap cleanup EXIT
archive="helm-${version}-${platform}.tar.gz"
download() {
    curl --proto '=https' --tlsv1.2 --fail --silent --show-error --location --retry 2 --max-time 180 "$1" -o "$2"
}
download "https://get.helm.sh/$archive" "$work/$archive"
download "https://github.com/helm/helm/releases/download/$version/$archive.asc" "$work/$archive.asc"
download "https://raw.githubusercontent.com/helm/helm/$version/KEYS" "$work/KEYS"
if command -v sha256sum >/dev/null; then
    (cd "$work" && printf '%s  %s\n' "$sha" "$archive" | sha256sum -c -)
else
    (cd "$work" && printf '%s  %s\n' "$sha" "$archive" | shasum -a 256 -c -)
fi
mkdir -m 0700 "$work/gnupg"
gpg --batch --homedir "$work/gnupg" --import "$work/KEYS"
gpg --batch --homedir "$work/gnupg" --status-fd 1 --verify "$work/$archive.asc" "$work/$archive" > "$work/verify"
awk -v fingerprint="$fingerprint" '$1 == "[GNUPG:]" && $2 == "VALIDSIG" && $3 == fingerprint { verified=1 } END { exit !verified }' "$work/verify"
tar -xzf "$work/$archive" -C "$work" "$platform/helm"
[[ "$("$work/$platform/helm" version --template '{{.Version}}')" == "$version" ]]
staged_binary=$(mktemp "$bin_dir/.helm.XXXXXX")
install -m 0755 "$work/$platform/helm" "$staged_binary"
mv -f "$staged_binary" "$bin_dir/helm"
"$bin_dir/helm" version
