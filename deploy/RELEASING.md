# Publish BunnyUI container images

A GitHub release builds the application image and the Tailscale publisher image, and pushes them to GitHub Container Registry. Installations get a release only after it passed every check.

```text
ghcr.io/nearlcrews/bunny-ui:<release-tag>
ghcr.io/nearlcrews/bunny-ui-publisher:<release-tag>
```

## Publish a release

1. Set the version in `pyproject.toml`, `package.json`, and [version.py](../backend/src/bunnyui/domain/version.py), and run `npm install --package-lock-only --ignore-scripts`, `uv lock`, and `npm run contracts:generate`. A unit test compares them, and the workflow stops if the tag does not match.
2. Add the version to the [changelog](../CHANGELOG.md), and run the checks in the [contributor guide](../CONTRIBUTING.md).
3. Publish the GitHub release with an exact version as its tag, such as `v1.2.3`, and the changelog text as its notes. Select **Set as a pre-release**. The workflow stops if you forget this, because people would see the release before it is ready.
4. Wait for the workflow. It makes the release the stable one. Do not do that by hand.

Every installation shows the notes under **Settings → Updates** when the release is stable. The page knows headings, lists, bold text, code, and links. It shows anything else as plain text.

The [workflow](../.github/workflows/publish-images.yml) has these steps:

1. **Build.** Linux AMD64 and ARM64 each have their own GitHub runner. It builds both images from the release commit, pushes them with the suffix `-amd64` or `-arm64`, and starts them with the installer.
2. **Join.** After both passed, the release tag gets the images for both processors. Docker picks the right one for a computer. Keep the tags with a suffix, because the release tag refers to their images.
3. **Update.** A real installation of the present release updates to this one. Updates that fail or are killed must return with all data.
4. **Promote.** Both images get the `latest` tag, and the release is marked as stable. This happens only for an exact `vX.Y.Z` tag that is not older than what `latest` has now.

Any other tag, such as `v1.2.3-rc1`, stays a prerelease, and only people who choose it get it. A tag can have up to 122 characters, and it cannot be `latest`.

If a step fails, `latest` stays at the previous release. Select **Re-run failed jobs** to continue. [release.py](release.py) has the rules for versions. It compares with the version label of the present `latest` images, so a new repository needs a first `latest` tag by hand.

## Call a release back

Replace `v1.2.3` with the bad release and `v1.2.2` with the one before it. The commands need the [GitHub CLI](https://cli.github.com/), and a token that can write packages:

```sh
gh release edit v1.2.3 --repo NearlCrews/bunny-ui --prerelease
gh auth refresh --scopes write:packages
gh auth token | docker login ghcr.io --username YOUR_ACCOUNT --password-stdin
for image in ghcr.io/nearlcrews/bunny-ui ghcr.io/nearlcrews/bunny-ui-publisher; do
    docker buildx imagetools create --prefer-index=false --tag "${image}:latest" "${image}:v1.2.2"
done
gh release edit v1.2.2 --repo NearlCrews/bunny-ui --latest
docker logout ghcr.io
```

The first command comes first, because it ends the offer. **Settings → Updates** stops naming the release within 6 hours. New installations then get `v1.2.2`. An installation that already has `v1.2.3` keeps it, and does not go back by itself. Do not run the workflow of `v1.2.3` again, and do not use its tag for something else. Publish the repair as a higher version.

## Access

The workflow uses the repository's built-in token to write to the registry. The public packages can be pulled without signing in. Check both package settings after the first publication in a new repository. [GitHub package visibility](https://docs.github.com/en/packages/learn-github-packages/configuring-a-packages-access-control-and-visibility).

The publisher image is for installations that publish virtual nodes through Tailscale. The [deployment guide](README.md) explains local builds, setup, backups, and recovery.
