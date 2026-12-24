# Security policy

## Report a vulnerability

Please report it privately, not in a public issue or pull request:

**[Report a vulnerability](https://github.com/flc-design/pmlens/security/advisories/new)**
(GitHub's private vulnerability reporting; you need a GitHub account)

English or Japanese is fine. 日本語でも報告できます。

It helps to include:

- the pmlens version, how you installed it, your OS and the AI host (Claude Code, Codex CLI, Cursor, Grok Build or Claude Desktop)
- the steps that show the problem, and what someone could do with it
- a small example, with real tokens, paths and private notes removed

## What happens next

- We aim to send a first reply within 7 days. This is a goal, not a guarantee.
- If we confirm the problem, we aim to fix it in a new release and describe it in [CHANGELOG.md](CHANGELOG.md). When users need to act, we plan to publish a GitHub security advisory as well.
- Please keep the details private until the fix is released. Tell us if you want to be named when we describe it.

There is no bug bounty.

## Supported versions

Only the latest release on [PyPI](https://pypi.org/project/pmlens/) gets security fixes; older versions do not get backports. Please check that the problem still happens on the latest release before you report it.

## What we want to hear about

pmlens runs on your machine with your permissions. It reads repositories you did not necessarily write, and it edits the configuration of your AI hosts. These are examples of what counts as a vulnerability:

- Opening a repository makes pmlens run code from it, or reach files outside the project in a way the documentation does not describe.
- pmlens damages or loosens your host configuration, such as `~/.claude/settings.json` or `~/.codex/config.toml`.
- pmlens exposes a secret that it is documented to protect, for example one that matches its redaction patterns.
- The read-only mode (`PM_LENS=1`) writes something it should not.

These belong elsewhere:

- **What an AI assistant does with the permissions you gave it**: report that to its vendor. If text that pmlens supplies causes the behaviour, tell us.
- **A vulnerability in a dependency**: report that upstream. If the way pmlens uses the dependency makes it exploitable, tell us as well.
