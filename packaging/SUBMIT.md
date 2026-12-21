# Releasing and submitting

For the maintainer. What is needed to get from the tree to a signed release
and a first build in COPR. Every step here needs the maintainer's own key or
account; nothing in the repository does them by itself.

The version below is 0.18.2; put the one being released in its place.

## 1. Before the tag

- `VERSION` and `RELEASED` in `wgtraf`, the top of `CHANGELOG.md`, the date
  and version in `docs/wgtraf.1`.
- `Version` and the `%changelog` entry in `packaging/rpm/wgtraf.spec`,
  `pkgver` in `packaging/arch/PKGBUILD`, the top of `debian/changelog`.
- The tests, on Linux as root for the second:
  ```sh
  make test
  sudo tests/wgtraf-live.sh
  ```
- The packages, from a tarball of the commit that will be tagged:
  ```sh
  git archive --format=tar.gz --prefix=wgtraf-0.18.2/ -o /tmp/wgtraf-0.18.2.tar.gz HEAD
  packaging/test-build.sh /tmp/wgtraf-0.18.2.tar.gz fedora el9 el10 debian arch
  ```
  `el9` and `el10` build the same spec on AlmaLinux, which is what COPR's
  `epel-9` and `epel-10` chroots will do.

## 2. The signed tag and the release

`packaging/release.sh` does the part that needs the key, and nothing that
leaves the machine:

```sh
packaging/release.sh check      # the versions agree, the tree is clean, the tests pass, which key
packaging/release.sh sign       # the same, then the signed tag, dist/ and its signatures
```

`sign` asks for the key's passphrase on the terminal (over SSH: `ssh -t`),
makes and verifies the tag `v0.18.2`, and leaves in `dist/` the tarball, the
single file, `SHA256SUMS`, a detached signature of the tarball and of the
checksums, and `notes.md`, this version's section of the CHANGELOG. It ends
by printing the commands that publish, which it does not run:

```sh
git push origin v0.18.2
gh release create v0.18.2 dist/wgtraf-0.18.2.tar.gz dist/wgtraf-0.18.2.tar.gz.asc \
    dist/wgtraf dist/SHA256SUMS dist/SHA256SUMS.asc --title "wgtraf 0.18.2" --notes-file dist/notes.md
```

The key is the one git would use (`git config user.signingkey`), or
`KEY=<fingerprint> packaging/release.sh sign`. A tag that exists is never
made again: `packaging/release.sh files` signs the files of one that is
there.

`make dist` takes the tarball from the tag with `git archive`, so anybody
with the repository can make the same bytes and compare the checksum.

### Where the key is not where the pushing is done

The key may live on one machine (SIGNBOX below) and the login to GitHub on
another. Neither needs what the other has: the commits go to a bare
repository on the signing machine over SSH, the tag is made in a clone of
that, and the tag and the files come back the same way.

```sh
# once, on the signing machine
git init --bare -b master ~/wgtraf.git
git clone ~/wgtraf.git ~/wgtraf-release
git -C ~/wgtraf-release config user.signingkey <fingerprint>

# once, where the repository is worked on
git remote add signbox ssh://root@SIGNBOX/root/wgtraf.git

# each release
git push signbox master
ssh -t root@SIGNBOX 'cd ~/wgtraf-release && git pull -q && packaging/release.sh sign'
ssh root@SIGNBOX 'git -C ~/wgtraf-release push -q origin v0.18.2'    # from the clone to the bare repository beside it
git fetch signbox tag v0.18.2
scp -r root@SIGNBOX:wgtraf-release/dist .
git push origin v0.18.2         # and gh release create, as above
```

For GitHub to show the tag as verified, the public key must be among the
account's GPG keys (Settings, SSH and GPG keys), and the tagger's e-mail
address one of the key's.

Then, in a commit after the tag (a tarball cannot hold its own checksum), put
the tarball's line from `dist/SHA256SUMS` into `sha256sums` in
`packaging/arch/PKGBUILD`.

v0.13.1 was tagged without a signature. It can be left as it is: a tag that
has been pushed should not be moved.

## 3. COPR

One time:

1. Log in at https://copr.fedorainfracloud.org with the Fedora account, and
   save the API token from https://copr.fedorainfracloud.org/api/ as
   `~/.config/copr`. The token expires after 180 days.
2. Install the client: `dnf install copr-cli`, or `pipx install copr-cli`
   where there is no package (Debian: `apt install pipx` first).
3. Create the project. It is noarch, so one architecture is enough:
   ```sh
   copr-cli create wgtraf \
       --chroot fedora-rawhide-x86_64 --chroot fedora-45-x86_64 --chroot fedora-44-x86_64 \
       --chroot epel-9-x86_64 --chroot epel-10-x86_64 \
       --description "wgtraf — Cross-platform WireGuard operations and multi-host management. FreeBSD and OpenBSD cross support with monitoring." \
       --instructions "dnf copr enable kevinabauer/wgtraf && dnf install wgtraf"
   ```
   `copr-cli list-chroots` shows the Fedora releases current on the day.

The project exists since 0.18.0. For each release, one of the two:

- **A source package**, which is what was sent for 0.18.0 and what a
  private repository needs, since COPR cannot fetch its tarball.
  `packaging/release.sh srpm` builds one from
  the tag's tarball in a Fedora container (`test-build.sh`, so the suite runs
  once more) and leaves it in `packaging-out/`; or make it where rpmbuild is
  installed:
  ```sh
  rpmbuild -bs packaging/rpm/wgtraf.spec --define "_sourcedir $PWD/dist" --define "_srcrpmdir $PWD/dist"
  copr-cli build wgtraf dist/wgtraf-0.18.2-1.*.src.rpm
  ```
  Whatever is built in COPR is public, the source package included.
- **The spec alone**, now that the repository is public: once the release
  is published (not a draft), COPR fetches the tarball named in the spec by
  itself:
  ```sh
  copr-cli build wgtraf packaging/rpm/wgtraf.spec
  ```

`copr-cli build` waits and prints the result for each chroot. The packages
are then at https://copr.fedorainfracloud.org/coprs/kevinabauer/wgtraf/ and
installed with:

```sh
dnf copr enable kevinabauer/wgtraf
dnf install wgtraf
```

On RHEL, AlmaLinux and Rocky, `qrencode` (QR codes for new peers) comes from
EPEL; everything else the package needs is in the distribution.

## 4. Later, if wanted

- **Fedora and EPEL proper**: a package review request with the spec and the
  source package from COPR, and a sponsor for a first package.
- **AUR**: `packaging/arch/PKGBUILD` with the checksum in place, pushed to
  `ssh://aur@aur.archlinux.org/wgtraf.git` with a generated `.SRCINFO`
  (`makepkg --printsrcinfo > .SRCINFO`). It needs the repository public.
- **Debian**: `debian/` is at the top of the repository and left out of the
  tarball. `packaging/test-build.sh ... debian` builds the source package on
  unstable and holds it to pedantic lintian, uscan, `wrap-and-sort -bast` and
  autopkgtest.
