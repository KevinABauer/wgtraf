# Security policy

wgtraf runs as root and writes the files wg-quick reads, so a mistake in it
matters: a file it should not have written, a key left where it should not
be, a command run that the user did not ask for, or an escape sequence
reaching the terminal from a peer's name or another host's answer are all
security issues.

## Supported versions

Only the latest release gets fixes.

## Reporting a vulnerability

Report it privately, by e-mail to kevin@bauer.jp; the key below can encrypt
it. Please do not open a public issue. Include the wgtraf version
(`wgtraf --version`), the system, and what reproduces it, with every key
taken out (`--dry-run` hides them).

You can expect an acknowledgement within a week. After the fix is released
you are credited in the changelog unless you would rather not be.

## Verifying a release

Releases are signed: the tag, the tarball and `SHA256SUMS`. The key is

    8730 C721 CCDE 11DE B523  9B0D 9860 2E44 BE60 6DF2

and its public half is in this repository as
[docs/wgtraf-release-key.asc](docs/wgtraf-release-key.asc):

```sh
gpg --import docs/wgtraf-release-key.asc
gpg --verify wgtraf-X.Y.Z.tar.gz.asc wgtraf-X.Y.Z.tar.gz
gpg --verify SHA256SUMS.asc SHA256SUMS && sha256sum -c SHA256SUMS
git tag -v vX.Y.Z
```

Compare the fingerprint gpg prints with the one above, and with the one in
the README of a copy you got some other way.

## What is already in place

The README's [Security](README.md#security) section says what wgtraf does
about root, imported files, keys, other hosts, the rate-limit hook, events
and saved files. `docs/design.md` has the reasons.
