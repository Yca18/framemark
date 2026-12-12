# Releasing framemark to PyPI

Creators install the CLI with `pipx install framemark`. Releases are published by
[`.github/workflows/release.yml`](../.github/workflows/release.yml) using PyPI
**trusted publishing**. GitHub Actions proves its identity to PyPI over OIDC, so no API
token is stored anywhere.

## One-time setup

Do this once, before the first release, in this repository (`Yca18/framemark`). Use the PyPI
account that should own the `framemark` project, with 2FA enabled.

### 1. Add a pending trusted publisher on PyPI

The project doesn't exist on PyPI yet, so register a *pending* publisher. The first
successful upload then creates the project and ties it to this repo.

1. Sign in at <https://pypi.org> and open
   **Your account → Publishing** (<https://pypi.org/manage/account/publishing/>).
2. Under **Add a new pending publisher**, choose **GitHub** and enter:

   | Field | Value |
   |---|---|
   | PyPI Project Name | `framemark` |
   | Owner | `Yca18` |
   | Repository name | `framemark` |
   | Workflow name | `release.yml` |
   | Environment name | `pypi` |

3. Click **Add**.

A pending publisher doesn't reserve the name. Until the first release is uploaded,
anyone else can still register `framemark`, so cut the first release soon after this.

### 2. (Optional) Do the same on TestPyPI

To try a dry run first, repeat step 1 at
<https://test.pypi.org/manage/account/publishing/>. TestPyPI uses a separate
account. Use the same values, except **Environment name** `testpypi`.

### 3. Create the GitHub environments

In the repo, open **Settings → Environments → New environment**:

- `pypi`: add yourself under **Required reviewers**, so every publish waits for
  your approval. Under **Deployment branches and tags**, choose **Selected branches
  and tags** and add a rule with **Ref type: Tag** and the pattern `v*`. A *branch* rule
  named `v*` never matches a tag: the first 0.1.0 run failed on exactly that, with "Tag
  "v0.1.0" is not allowed to deploy to pypi due to environment protection rules".
- `testpypi` (only if you did step 2): no protection rules needed.

## Cutting a release

1. Bump `version` in `pyproject.toml` (for example `0.1.0` → `0.2.0`) and merge it to
   `main`.
2. Tag the merge commit and push the tag:

   ```bash
   git checkout main && git pull
   git tag v0.2.0
   git push origin v0.2.0
   ```

3. The **release** workflow then:
   - checks that the tag matches the `pyproject.toml` version,
   - runs the test suite,
   - builds the sdist and wheel and runs `twine check`,
   - installs the wheel in a clean venv, then signs and verifies the sample video,
   - publishes to PyPI once the `pypi` environment is approved.
4. Check <https://pypi.org/project/framemark/>, then confirm the install works on a
   clean machine:

   ```bash
   pipx install framemark   # or: pipx upgrade framemark
   framemark --help
   ```

   After the first release, switch the install commands in `README.md` and
   `docs/getting-started.md` from the GitHub URL to `pipx install framemark`.

PyPI never lets you re-upload a version number. If a release is broken, fix it and
release a new version. You can *yank* the broken one on PyPI.

### Dry run on TestPyPI

Open **Actions → release → Run workflow**. This builds and tests the current branch
and uploads it to TestPyPI, not PyPI. TestPyPI also rejects a version it has already
seen, so bump the version (for example `0.2.0.dev1`) before each repeat run. Install
the test build with:

```bash
pipx install --index-url https://test.pypi.org/simple/ \
  --pip-args="--extra-index-url https://pypi.org/simple/" framemark
```

## What's in the package

The sdist and wheel contain only the `framemark/` package, plus `README.md` and
`LICENSE`. Tests, samples, scripts, docs and the C extension source are left out.
A default install includes everything the CLI and players need; the `c2pa` extra adds the
Content Credentials record.

ffmpeg is a system dependency and isn't installed by pip. `framemark sign` says how
to install it when it's missing.
