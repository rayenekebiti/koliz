# Where these skills come from

Copied from other projects under the MIT licence; each folder holds its `LICENSE`.

| Folder | Source | Commit |
| --- | --- | --- |
| `install-anti-slop` | https://github.com/dmmulroy/anti-slop, `skills/install-anti-slop` | `63dbb09f73438e550a6991dc6d778f979ffbf183` |
| all others, and `docs/harness/claude-code.md` | https://github.com/cursor/plugins, `harness/pstack/claude-code` | `0e62c9820c8b4a4b755e5fd3d7942635298fdd4d` |

`interrogate` is the skill that was asked for. `arena`, `in-your-own-words` and the two `principle-*` skills are
here because it uses them. `arena` on its own, and
`docs/harness/claude-code.md`, also refer to pstack skills and agents that are not here.

Changes from upstream:

- Each folder has a copy of its project's `LICENSE`.
- `interrogate/SKILL.md`: it removes its worktrees when done. One left inside a project that uses anti-slop makes Oxlint fail.
- `arena/SKILL.md`: the pointer to `poteto-mode`, which is not included, is replaced by the rule it leads to.
- `docs/harness/claude-code.md`: skills are typed as `/<name>`, because they are not installed as a plugin.
