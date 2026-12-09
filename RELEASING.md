# How to release a new Napdock version

Pushing a tag like `v0.4.2` makes GitHub build the image (amd64 + arm64)
and publish it to ghcr.io/janaffolter/napdock. Nothing to build by hand.

Replace 0.4.2 below with your new version number.

## 1. Start from an up-to-date main

    cd ~/GitHub/napdock
    git checkout main
    git pull

## 2. Change the version number (4 places)

    vi napdock/__init__.py        # __version__ = "0.4.2"
    vi docker-compose.yml         # line 6: napdock:0.4.2
    vi Dockerfile                 # line 3 (comment): napdock:0.4.2
    vi README.md                  # lines ~82-83: napdock:0.4.2

Only the first one is checked by the workflow: if it does not match the
tag, the release stops with a clear error. The others are for consistency.

Quick check that nothing was missed (should print nothing):

    grep -rn "0\.4\.1" --exclude-dir=.git --exclude-dir=tests .

vi reminder: `i` to edit, `Esc` then `:wq` to save, `:q!` to quit without saving.

## 3. Test locally (optional but quick)

    python3 -m venv .venv && . .venv/bin/activate
    pip install -r requirements-dev.txt
    python -m pytest

The workflow runs the tests again; a failure there stops the release.

## 4. Commit and push

    git add -A
    git commit -m "v0.4.2: short description"
    git push origin main

## 5. Tag and push the tag (this starts the release)

    git tag v0.4.2
    git push origin v0.4.2

The tag must be "v" + the exact version from step 2.

## 6. Check the result

- GitHub > Actions tab > "Publish image": wait for the green tick (a few minutes).
- Package page: https://github.com/users/janaffolter/packages/container/package/napdock
- Try it:

      docker pull ghcr.io/janaffolter/napdock:0.4.2

You get these tags: `0.4.2`, `0.4`, `latest`.
Pre-release tags (for example `v0.5.0-rc1`) never get `latest`.

## If something goes wrong

Tag pushed with a mistake (wrong commit, wrong version): fix it, then re-tag.

    git tag -d v0.4.2
    git push origin :refs/tags/v0.4.2
    # fix, commit, push main, then repeat step 5

| Error                              | Cause / fix                                                          |
|------------------------------------|----------------------------------------------------------------------|
| "Tag v... does not match version"  | `__version__` differs from the tag: redo step 2, then re-tag         |
| `permission_denied` on push        | Package settings > Manage Actions access > add napdock repo (Write)  |
| Git asks for a password            | Use `gh auth login && gh auth setup-git` (or SSH); passwords no longer work |
| Others cannot pull the image       | Package settings > Change visibility > Public                        |
