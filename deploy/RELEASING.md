# Publish BunnyUI container images

Publish a GitHub release from the repository to build and push the application image and the Tailscale publisher image to GitHub Container Registry. Every published release, including a prerelease, builds images for Linux AMD64 and ARM64, and gives both the same release tag.

```text
ghcr.io/nearlcrews/bunny-ui:<release-tag>
ghcr.io/nearlcrews/bunny-ui-publisher:<release-tag>
```

Each processor has its own GitHub runner. It builds both images, pushes them with the suffix `-amd64` or `-arm64`, and starts them with the installer. The release tag appears only after both processors passed, and Docker then picks the right image for a computer. Keep the tags with a suffix, because the release tag refers to their images.

Use a Docker-compatible release tag of up to 122 characters, other than `latest`. GitHub Actions builds from the release commit using the checked-in Dockerfiles and pinned dependencies. The workflow lists each image in its run summary after its release tag is published. If a part fails, rerun the same workflow to complete the release. Once both versioned images are available, the workflow gives both the `latest` tag, if GitHub marks this release as the latest stable one. A run never moves `latest` to another release. Starting an installation with that tag pulls the current stable image.

The workflow uses the repository's built-in token to write to the registry. The public packages can be pulled without signing in. Check both package settings after the first publication in a new repository. [GitHub package visibility](https://docs.github.com/en/packages/learn-github-packages/configuring-a-packages-access-control-and-visibility).

The publisher image is for installations that publish virtual nodes through Tailscale. The [deployment guide](README.md) explains local builds, setup, backups, and recovery. The [contributor guide](../CONTRIBUTING.md) lists the checks to run before publishing a release. Before you publish, add the version to the [changelog](../CHANGELOG.md), and use the same text as the release notes.
