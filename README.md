# Synology Toolbox

A collection of community utilities and agent skills for Synology NAS and DSM.

## Available tools

- [Synology Photos Preview Generator](skills/codex/synology-generate-previews/SKILL.md) is a Codex skill that browses an existing photo library in Chrome so Synology Image Assistant can generate missing previews. It checks folder coverage and reports preview failures while leaving originals intact.

## Run the preview skill

1. Open this repository in Codex and ask it to use the linked `SKILL.md`.
2. Open Synology Photos in your connected Chrome profile. Sign in and make sure Synology Image Assistant is installed and enabled.
3. Tell Codex which year or month to start with. Keep your Mac awake while it runs.

Example prompt: “Use `skills/codex/synology-generate-previews/SKILL.md` to generate missing previews in Synology Photos. Start with January 2025.”

## Repository layout

- `skills/codex/` holds Codex skills.
- `skills/claude/` is reserved for future Claude skills.
- `scripts/` is reserved for future standalone utilities, including Bash and Python scripts.

Issues and pull requests are welcome. When contributing a utility, include its prerequisites, a usage example, and what it changes on the NAS. Use sanitized examples and omit credentials, session tokens, private NAS addresses, and personal filenames.

This is an independent project. See [LICENSE](LICENSE) for the MIT license.
