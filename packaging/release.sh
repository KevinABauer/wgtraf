#!/usr/bin/env bash
# packaging/release.sh: the signed tag and the release files for the version in ./wgtraf.
# For the maintainer, run in a clone of the repository on the machine that holds the key.
#
#   packaging/release.sh check    # all that can be checked without a key; changes nothing
#   packaging/release.sh sign     # check, then the signed tag, dist/ and its signatures
#   packaging/release.sh srpm     # a source package from the tag's tarball, for COPR
#
# Nothing here pushes, publishes or uploads: 'sign' ends by saying what does.
# The key is the one git would use (git config user.signingkey, else gpg's
# default); KEY=<id or fingerprint> names another. gpg asks for the
# passphrase on this terminal.
set -euo pipefail
cd "$(dirname "$0")/.."
say()  { echo "release: $*"; }
die()  { echo "release: $*" >&2; exit 1; }
want() { [ "$2" = "$3" ] || die "$1 is at '$2', and wgtraf at '$3'"; }

V=$(sed -n 's/^VERSION = "\(.*\)"/\1/p' wgtraf)
D=$(sed -n 's/^RELEASED = "\(.*\)"/\1/p' wgtraf)
TAG=v$V
KEY=${KEY:-$(git config user.signingkey || true)}

check() {
  [ -n "$V" ] && [ -n "$D" ] || die "no VERSION or RELEASED in wgtraf"
  git rev-parse --is-inside-work-tree >/dev/null 2>&1 || die "not a git repository: the tag is made from one"
  [ -z "$(git status --porcelain)" ] || die "the tree has changes that are not committed"
  [ "$(git rev-parse --abbrev-ref HEAD)" = master ] || die "not on master"
  # Every place that says the version says the same one.
  want "CHANGELOG.md" "$(sed -n 's/^## \[\([0-9][^]]*\)\] - \(.*\)/\1 \2/p' CHANGELOG.md | head -1)" "$V $D"
  want "docs/wgtraf.1" "$(sed -n '1s/^\.TH WGTRAF 1 "\(.*\)" "wgtraf \(.*\)" .*/\2 \1/p' docs/wgtraf.1)" "$V $D"
  want "packaging/rpm/wgtraf.spec" "$(sed -n 's/^Version: *//p' packaging/rpm/wgtraf.spec)" "$V"
  want "the spec's %changelog" "$(sed -n '/^%changelog/{n;s/.* - \(.*\)-[0-9]*$/\1/p}' packaging/rpm/wgtraf.spec)" "$V"
  want "packaging/arch/PKGBUILD" "$(sed -n 's/^pkgver=//p' packaging/arch/PKGBUILD)" "$V"
  want "debian/changelog" "$(sed -n '1s/^wgtraf (\(.*\)-[0-9]*).*/\1/p' debian/changelog)" "$V"
  want "README.md's screen" "$(sed -n 's/^ wgtraf \([0-9.]*\)  WireGuard.*/\1/p' README.md | head -1)" "$V"
  say "wgtraf $V of $D, the same in every file that says it"
  say "running the tests: about two minutes, and nothing is shown meanwhile"
  # '|| true': a suite that fails must get as far as saying so, not end the script without a word.
  out=$(${PYTHON:-python3} -I tests/wgtraf-test.py 2>&1 < /dev/null | tail -1) || true
  case $out in *" 0 failed") say "tests: $out";; *) die "tests: $out";; esac
  if git rev-parse -q --verify "refs/tags/$TAG" >/dev/null; then
    say "$TAG exists already: $(git tag -v "$TAG" >/dev/null 2>&1 && echo "signed, and the signature is good" || echo "NOT signed by a key known here")"
  else
    say "$TAG does not exist yet"
  fi
  if gpg --list-secret-keys ${KEY:+"$KEY"} >/dev/null 2>&1 && [ -n "$(gpg --list-secret-keys --with-colons ${KEY:+"$KEY"} 2>/dev/null | grep '^sec')" ]; then
    say "key: $(gpg --list-secret-keys --with-colons ${KEY:+"$KEY"} | awk -F: '$1 == "uid" {print $10; exit}')"
  else
    say "key: none here yet${KEY:+ that answers to $KEY}; 'sign' needs one"
    return 1
  fi
}

sign() {
  check || die "no key to sign with"
  git rev-parse -q --verify "refs/tags/$TAG" >/dev/null && die "$TAG exists already: a tag is not moved. Sign the files of it with 'release.sh files'"
  GPG_TTY=$(tty 2>/dev/null || true); export GPG_TTY
  say "signing $TAG: gpg asks for the key's passphrase now"
  git tag -s ${KEY:+-u "$KEY"} "$TAG" -m "wgtraf $V"
  git tag -v "$TAG" 2>&1 | grep -E "Good signature|gpg: Signature made" || die "the tag's signature does not verify"
  files
}

files() {
  git rev-parse -q --verify "refs/tags/$TAG" >/dev/null || die "$TAG does not exist: 'release.sh sign' makes it"
  GPG_TTY=$(tty 2>/dev/null || true); export GPG_TTY
  make -s dist
  make -s notes > dist/notes.md
  [ -s dist/notes.md ] || die "CHANGELOG.md has nothing under [$V] for the release notes"
  for f in "wgtraf-$V.tar.gz" SHA256SUMS; do
    gpg --batch --yes --armor ${KEY:+--local-user "$KEY"} --detach-sign "dist/$f"
    gpg --verify "dist/$f.asc" "dist/$f" 2>&1 | grep -q "Good signature" || die "dist/$f.asc does not verify"
  done
  (cd dist && sha256sum -c --quiet SHA256SUMS) || die "dist/SHA256SUMS does not match its files"
  say "made, in dist/:"
  (cd dist && ls -1 | sed 's/^/release:   /')
  cat <<EOF
release: what is left, none of it done here:
release:   the tag to GitHub        git push origin $TAG
release:   the release              gh release create $TAG dist/wgtraf-$V.tar.gz dist/wgtraf-$V.tar.gz.asc \\
release:                                dist/wgtraf dist/SHA256SUMS dist/SHA256SUMS.asc --title "wgtraf $V" --notes-file dist/notes.md
release:   a source package         packaging/release.sh srpm
release:   the PKGBUILD's checksum  $(grep " wgtraf-$V.tar.gz" dist/SHA256SUMS | cut -d' ' -f1)
EOF
}

srpm() {
  [ -f "dist/wgtraf-$V.tar.gz" ] || die "no dist/wgtraf-$V.tar.gz: 'release.sh sign' makes it"
  packaging/test-build.sh "dist/wgtraf-$V.tar.gz" fedora | tail -3
  ls packaging-out/wgtraf-"$V"-*.src.rpm >/dev/null 2>&1 || die "no source package came out: see packaging-out/"
  say "for COPR: copr-cli build wgtraf $(ls packaging-out/wgtraf-"$V"-*.src.rpm)"
}

case ${1:-} in
  check) check ;;
  sign)  sign ;;
  files) files ;;
  srpm)  srpm ;;
  *)     sed -n '2,12s/^# \{0,1\}//p' "$0"; exit 2 ;;
esac
