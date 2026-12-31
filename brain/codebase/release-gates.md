# Release gates

- Push, PR, merge, tag, GitHub Release, PyPI publish, and Marketplace
  listing changes each need explicit human approval in the current
  task. Agents prepare and present evidence; the human approves the
  external step.
- Before tagging a release that publishes to PyPI, confirm the PyPI
  trusted publisher exists and matches this repository, the publish
  workflow file, and its environment name exactly — and that it was
  created on pypi.org, not TestPyPI.
- Lesson (v0.3.1, 2026-12-31): the GitHub Release published cleanly,
  then the PyPI step failed because no matching pending publisher was
  configured. Recovery was to configure the publisher and re-run only
  the failed publish job — no new Release, no moved tag, no API token
  fallback. Checking the publisher first would have avoided the split
  release.
- After publishing, verify from a clean environment: install the exact
  version from PyPI, check `--version`, and run a README example to a
  PASS. Verify release assets against their published SHA-256 sums.
- If a step fails mid-release, stop at the gate and report the exact
  state (what is merged, tagged, released, published) before retrying
  anything. Never silently re-run a whole release pipeline.
