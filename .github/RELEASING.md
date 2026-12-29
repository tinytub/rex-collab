# Releasing Rex Collab

Push a new stable tag on a commit already on `main`. For example, after pushing the commit:

```sh
git tag -a v0.14.0 -m "rex-collab v0.14.0"
git push origin refs/tags/v0.14.0
```

The workflow publishes the latest GitHub Release using the repository's built-in token. Push one version at a time. Prerelease tags are ignored. The commit must descend from the previous stable release and exclude all `.planning` paths.

For migration instructions, commit `.github/releases/v0.14.0.md` before tagging, using the actual version in the filename. Otherwise GitHub generates the notes.

## Downstream updates

Dotfiles checks the latest stable release independently at minute 17 of each hour. Publication requires no cross-repository token. Rerunning the release job for the current latest tag leaves the release and its notes unchanged.
