# Publish BunnyUI container images

Publish a GitHub release from the repository to build and push the application image and the Tailscale publisher image to GitHub Container Registry. A published prerelease runs the same workflow. Keep the image tag identical to the release tag. For example, `v0.1.0` publishes these images for `linux/amd64`.

```text
ghcr.io/nearlcrews/bunny-ui:v0.1.0
ghcr.io/nearlcrews/bunny-ui-publisher:v0.1.0
```

Use a Docker-compatible release tag of up to 128 characters, such as `v0.1.0`. GitHub Actions builds from the release commit using the checked-in Dockerfiles and pinned dependencies. The workflow lists each image in its run summary after that push succeeds. If the run fails after publishing one image, rerun the same workflow to complete the release. A release does not restart an installation.

The workflow uses the repository's built-in token to write to the registry. GitHub creates new container packages as private. For the first public release, set both packages to **Public** in their package settings and verify that both version tags can be pulled without signing in. [GitHub package visibility](https://docs.github.com/en/packages/learn-github-packages/configuring-a-packages-access-control-and-visibility).

The publisher image is for installations that publish virtual nodes through Tailscale. The [deployment guide](README.md) explains local builds, setup, backups, and recovery. The [contributor guide](../CONTRIBUTING.md) lists the checks to run before publishing a release.
