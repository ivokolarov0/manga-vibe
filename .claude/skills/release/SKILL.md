---
name: release
description: Publish a new MangaVibe version as a GitHub release. Finds the last release, looks at what was merged since, picks the next version (major, minor or patch), and publishes it after the user confirms. Use when the user asks to release, publish, ship or push out a new version, or asks what the next version number should be.
---

# Release a new version

A GitHub release is what running apps update to (`app/updater.py`), and publishing it builds the
Docker image (`.github/workflows/image.yml`), attaches the Android app as `MangaVibe.apk`
(`.github/workflows/android.yml`), the Windows installer as `MangaVibe-<version>-setup.exe` with
its `.sha256` (`.github/workflows/windows.yml`), the Mac app for Intel as
`MangaVibe-<version>-mac-intel.dmg` with its `.sha256` (`.github/workflows/mac.yml`), and the
Linux app as `MangaVibe-<version>-x86_64.AppImage`, `-aarch64.AppImage`,
`MangaVibe-<version>-linux-x86_64.tar.gz` and `-linux-aarch64.tar.gz` with their `.sha256`
(`.github/workflows/linux.yml`).

- The Android app is only rebuilt when `android/` changed since the last release with an APK;
  otherwise that release's APK is copied over in seconds. A build fails if the `ANDROID_KEYSTORE_*`
  secrets are missing.
- The Windows installer is built for every release, pre-releases too (about 3 minutes; it installs,
  starts and uninstalls the app once before attaching it).
- The Intel Mac .dmg is built for every release, pre-releases too (about 5 minutes; it is installed
  from its .dmg and tried, window and first-run page included, before it is attached). It is ad-hoc
  signed, not notarized.
- The Apple Silicon .dmg is not built by itself (#579: GitHub often has no free runner for it). To add
  `MangaVibe-<version>-mac-arm64.dmg` to a release, run the Mac workflow by hand with its tag (step 5).
  If it finds no runner, it fails after 15 minutes; the Intel one is still attached.
- The four Linux files are built for every release, pre-releases too, on Ubuntu 24.04 x86_64 and
  aarch64 runners (about 10 minutes; the AppImage is run and the tarball installed with its
  `install.sh`, window, tray and first-run page included, and the x86_64 ones are tried again on the
  newest Ubuntu before anything is attached). If any of those tries fails, the release gets no
  Linux files at all: look at the run (`gh run list --workflow linux.yml --limit 1`), and once it is
  fixed or was a fluke, redo it for the release (step 5).

The `releases` branch is no longer used: never push or merge into it.

## 1. Check where we are

```
git fetch origin --tags
gh release view --json tagName,publishedAt,targetCommitish
git log --first-parent --oneline <last tag>..origin/main
```

- `gh release view` with no tag shows the latest release (drafts and pre-releases are left out).
- No commits since the last tag: tell the user there is nothing to release, and stop.
- Release what is on `origin/main`, not the local checkout. If the local `main` has commits that
  aren't pushed, or there are open PRs the user may have meant to include, say so before going on.

## 2. Read what changed

For each merged PR since the last tag (merge commits name them: `Merge pull request #N`):

```
gh pr view N --json title,body,labels
```

Note whether `android/` changed (`git diff --stat <last tag> origin/main -- android/`): only then is
the app rebuilt.

Also check whether this version needs a new Docker image (the app then can't update by itself, and
users have to pull the image):

```
git diff --stat <last tag> origin/main -- Dockerfile docker/entrypoint.sh
```

The same for the desktop apps (`app/updater.py` `INSTALLER_FILES`): a changed `desktop/launcher.py`,
`desktop/shared.py` or `desktop/building.py` means none of them can update by itself (`desktop/trying.py`
is only for tests and counts for none); a changed `desktop/windows.py` or `windows/make-folder.py`
only the Windows app; `desktop/mac.py`, `mac/make-app.py` or `mac/stub.c` only the Mac app;
`desktop/linux.py`, `linux/make-app.py` or `linux/mangavibe.sh` only the Linux app. Its users
download the new installer, .dmg or AppImage, so say which apps in the release notes:

```
git diff --stat <last tag> origin/main -- desktop/ windows/make-folder.py mac/make-app.py mac/stub.c linux/make-app.py linux/mangavibe.sh
```

The first release with the Mac app is the first after #375, with the Linux app the first after
#376; existing users have nothing to do.

Note: going from 3.19.0 (the first Windows installer) to anything later always needs the new
installer, because the launcher moved from `windows/` to `desktop/` (#375). Say so in the release
notes of the first release after 3.19.0.

## 3. Pick the version

Versions are `vMAJOR.MINOR.PATCH`. Bump one part from the last release and reset the ones after it.
Take the biggest bump that any change needs:

- **Major**: users lose something or have to do more than tap Update / pull the image: a feature or
  setting removed, an environment variable, port or volume renamed or removed, data that doesn't
  carry over, a database change that older versions can't read when they go back.
- **Minor**: something new or changed that users can see: a feature, a setting, a UI change, a new
  metadata source, a supported file format.
- **Patch**: only fixes, speed, security updates of packages, and changes users don't see (tests,
  docs, CI, refactors).

A new Docker image, Windows installer, Mac or Linux app alone doesn't make it major (the app says so
and links the download), but it must be written in the release notes (step 5).

## 4. Ask the user

Show, short:
- last version and date, and the proposed version
- one line per change (the PR title in plain words), and which change decided the bump
- whether it needs a new Docker image, a new Windows installer, a new Mac app or a new Linux app
- whether the Android app gets rebuilt (`android/` changed) or the last APK is reused

Then ask with AskUserQuestion: the proposed version first, marked (Recommended), and the other two
bumps as options. The user can also type a version, ask for a pre-release, or ask to rebuild the app
(step 5). Don't publish before the user answers.

## 5. Publish

Release the exact commit that was reviewed, not whatever `main` is by then:

```
gh release create vX.Y.Z --target <origin/main sha> --title "vX.Y.Z" --generate-notes [--notes "<notes>"]
```

- `--title`: the version, exactly the tag (e.g. `v1.2.0`). Don't make up a name or summary for it.
- `--notes` is added above the generated list of PRs. Use it when the version needs a new Docker
  image: "This version needs a new Docker image: pull `ivokolarov/mangavibe:latest` and recreate the
  container. Your library, progress and settings are kept." Leave it out otherwise.
  Likewise when it needs a new Windows installer: "On Windows, this version needs the new
  installer: download `MangaVibe-X.Y.Z-setup.exe` below and run it. Your library, progress and
  settings are kept." And for the Mac app: "On a Mac, this version needs the new app: download
  `MangaVibe-X.Y.Z-mac-arm64.dmg` (Apple Silicon) or `-mac-intel.dmg` (Intel) below and drag
  MangaVibe to Applications again. Your library, progress and settings are kept." (Name the arm64
  file only if it gets built by hand for this release, see above.) And for the Linux
  app: "On Linux (the AppImage or the tarball, not Docker), this version needs the new app: download
  `MangaVibe-X.Y.Z-x86_64.AppImage` (or `-aarch64` for a Raspberry Pi) below and use it instead of
  the old one, or unpack the `.tar.gz` and run its `install.sh` again. Your library, progress and
  settings are kept."
- The Windows installer, the Mac .dmg files and the Linux files are attached by their own
  workflows; to redo one for a release (a failed run): `gh workflow run windows.yml --ref main -f
  tag=vX.Y.Z`, `gh workflow run mac.yml --ref main -f tag=vX.Y.Z` or `gh workflow run linux.yml
  --ref main -f tag=vX.Y.Z`.
- Pre-release (to test it first, e.g. "release it as a test"): add `--prerelease` and use a version
  like `v1.2.0-rc.1`. It builds an image tagged `1.2.0-rc.1` but not `latest`, and running apps
  don't get it. Later the real release is `v1.2.0`.
- Rebuild the app although `android/` didn't change (the user says "with the app", "rebuild the
  app", "build the APK"): first let the release's own Android run finish (it copies the old APK,
  in seconds: `gh run list --workflow android.yml --limit 1`, then `gh run watch <id>`), then
  `gh workflow run android.yml --ref vX.Y.Z -f tag=vX.Y.Z`. That build replaces the copied APK.
  Watch it like the image build (step 6).

## 6. Watch the image build

```
gh run list --workflow image.yml --limit 1
gh run watch <id> --exit-status
```

Run `gh run watch` with `run_in_background: true` (it takes a few minutes). Then tell the user: the
version and its link, whether the image build passed, and that running apps pick it up at their next
daily check (or right away with Settings → Updates → Check now). If the build failed, show the
failing step from `gh run view <id> --log-failed`; the release itself still stands, and running apps
can still update to it unless it needs a new image.
