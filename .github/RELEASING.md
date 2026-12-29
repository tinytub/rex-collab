# Releasing Rex Collab

Push a new stable tag on a commit already on `main`. For example, after pushing the commit:

```sh
git tag -a v0.14.0 -m "rex-collab v0.14.0"
git push origin refs/tags/v0.14.0
```

The workflow publishes the latest GitHub Release and requests a dotfiles sync. Push one version at a time. Prerelease tags are ignored. The commit must descend from the previous stable release and exclude all `.planning` paths.

For migration instructions, commit `.github/releases/v0.14.0.md` before tagging, using the actual version in the filename. Otherwise GitHub generates the notes.

## One-time setup and recovery

Set the repository Actions secret `DOTFILES_DISPATCH_TOKEN` to a fine-grained token limited to the dotfiles repository with Actions read and write access. Only the dispatch step uses it.

If dispatch fails, fix the secret or downstream workflow and rerun the failed job while this tag is still latest. The existing release and its notes are preserved. A successful dispatch means the request was accepted. Verify the downstream run separately. Its daily schedule remains a fallback.
