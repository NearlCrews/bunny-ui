# Publish BunnyUI container images

Publish a GitHub release from the repository to build and push the application image and the Tailscale publisher image to GitHub Container Registry. Every published release, including a prerelease, builds Linux AMD64 images tagged with its release tag.

```text
ghcr.io/nearlcrews/bunny-ui:<release-tag>
ghcr.io/nearlcrews/bunny-ui-publisher:<release-tag>
```

Use a Docker-compatible release tag of up to 128 characters, other than `latest`. GitHub Actions builds from the release commit using the checked-in Dockerfiles and pinned dependencies. The workflow lists each image in its run summary after that push succeeds. If the run fails after publishing one image, rerun the same workflow to complete the release. Once both versioned images are available, the workflow gives both the `latest` tag for the stable release GitHub marks as latest. Starting an installation with that tag pulls the current stable image.

The workflow uses the repository's built-in token to write to the registry. The public packages can be pulled without signing in. Check both package settings after the first publication in a new repository. [GitHub package visibility](https://docs.github.com/en/packages/learn-github-packages/configuring-a-packages-access-control-and-visibility).

The publisher image is for installations that publish virtual nodes through Tailscale. The [deployment guide](README.md) explains local builds, setup, backups, and recovery. The [contributor guide](../CONTRIBUTING.md) lists the checks to run before publishing a release. Before you publish, add the version to the [changelog](../CHANGELOG.md), and use the same text as the release notes.
