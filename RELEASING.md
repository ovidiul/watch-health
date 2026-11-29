# Releasing

Releases go to PyPI through **Trusted Publishing** (OIDC): no API tokens are stored anywhere.
The workflow is [`.github/workflows/release.yml`](.github/workflows/release.yml).

## One-time setup (maintainer)

1. **PyPI account** at <https://pypi.org/account/register/>, with two-factor authentication on
   (PyPI requires 2FA to publish). Do the same on <https://test.pypi.org> if you want dry runs.
2. **Pending publisher** on PyPI (Account → Publishing → "Add a new pending publisher" → GitHub):
   - PyPI project name: `watch-health`
   - Owner: `ovidiul`
   - Repository name: `watch-health`
   - Workflow name: `release.yml`
   - Environment name: `pypi`

   Optionally the same on TestPyPI with environment `testpypi`.
3. **GitHub environments** (repository → Settings → Environments):
   - `pypi`: required reviewer = the maintainer; deployment branches and tags limited to `v*` tags.
   - `testpypi` (optional): same, or no reviewer.
4. **Allowed actions**: the repository allows GitHub-owned actions plus `astral-sh/setup-uv@*` and
   `pypa/gh-action-pypi-publish@*`, SHA-pinned.

## Each release

1. Bump `version` in `pyproject.toml`, update `CHANGELOG.md`, `uv lock`, merge to `main` with CI green.
2. Optional dry run: Actions → Release → "Run workflow" with target `testpypi`, then
   `uv tool install --index-url https://test.pypi.org/simple/ --extra-index-url https://pypi.org/simple/ watch-health`.
3. Tag and publish a GitHub release: `git tag -a vX.Y.Z -m "watch-health X.Y.Z" && git push origin vX.Y.Z`,
   then create the release from that tag. The workflow checks the tag matches the version, builds the
   sdist and wheel with `uv build`, runs `twine check --strict`, waits for the `pypi` environment
   approval and publishes with PEP 740 attestations.
4. Check <https://pypi.org/p/watch-health> and `uvx watch-health --version`.
