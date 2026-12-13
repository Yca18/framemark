# framemark (public package)

@CONTRIBUTING.md

## For Claude

- Follow CONTRIBUTING.md above: test first, formats are forever, no web dependencies, the trust
  table.
- Branch, then open a PR against `main`. **The user reviews and merges: never merge, enable
  auto-merge, push to `main`, push tags or publish to PyPI.**
- Never print secrets (keys, tokens) in output, tests, PRs or chat. No test may reach the
  production registry (`registry.framemark.io`); use the injectable fakes.
- The browser extension is in `extension/` (docs/extension.md). The registry server lives in a
  separate private repo that installs this package, and copies `extension/`, at a pinned commit. Don't reference private paths or plans here. Planned work is
  in `ROADMAP.md` and cited as "roadmap #N"; keep its numbers, and never publish an
  unfixed weakness of the live registry there.
