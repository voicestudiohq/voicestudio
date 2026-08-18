[![MseeP.ai Security Assessment Badge](https://mseep.net/pr/voicestudiohq-voicestudio-badge.png)](https://mseep.ai/app/voicestudiohq-voicestudio)

# Voice Studio - Agent Skills, MCP server & CLI

Open integrations for [Voice Studio](https://aiaudiogen.com) - AI text-to-speech, voice cloning, voice design, and transcription that run locally on your Mac. This repo holds three ways to drive Voice Studio from your tools, plus the shared source they're built on:

| Folder | What it is | Ships as |
|---|---|---|
| [`skills/`](skills/) | Portable [Agent Skills](https://github.com/vercel-labs/skills) - `voicestudio-mcp` and `voicestudio-cli` - that teach Claude Code, Cursor, Codex, and other agents how to use Voice Studio. | `SKILL.md` folders |
| [`integrations/mcp_server/`](integrations/mcp_server/) | The MCP server - Voice Studio's audio tools as native MCP tools for any MCP client. | [`voicestudio-mcp`](https://pypi.org/project/voicestudio-mcp/) on PyPI |
| [`integrations/cli/`](integrations/cli/) | The `voicestudio` command for shell scripts, batch jobs, and CI. | [`voicestudio-cli`](https://pypi.org/project/voicestudio-cli/) on PyPI |
| [`integrations/core/`](integrations/core/) | The shared HTTP client, launcher, and one-service-at-a-time manager both wrappers build on. | (bundled into each package) |

The skill carries the workflow; the MCP server and CLI carry the actions - so agents without skills still work from the package alone.

## Install the skills

With the [`skills`](https://github.com/vercel-labs/skills) CLI (recommended):

```bash
npx skills add https://github.com/voicestudiohq/voicestudio --skill voicestudio-mcp --skill voicestudio-cli
```

Add `-g` to install globally (`~/.claude/skills`), or `-a cursor` / `-a codex` to target another agent. Drop either `--skill` flag to install just one.

Or add it as a Claude Code plugin marketplace:

```bash
/plugin marketplace add voicestudiohq/voicestudio
/plugin install voicestudio@voicestudio-skills
```

Or copy a skill folder into your agent's skills directory by hand:

```bash
git clone https://github.com/voicestudiohq/voicestudio
cp -r voicestudio/skills/voicestudio-mcp ~/.claude/skills/
cp -r voicestudio/skills/voicestudio-cli ~/.claude/skills/
```

## Install the MCP server

```bash
uvx voicestudio-mcp          # zero-install, runs from cache
# or
pip install voicestudio-mcp
```

Wire it into Claude Code:

```bash
claude mcp add voicestudio -- uvx voicestudio-mcp
```

See [`skills/voicestudio-mcp/SKILL.md`](skills/voicestudio-mcp/SKILL.md) for Claude Desktop / Cursor config and the full tool list.

## Install the CLI

```bash
pipx install voicestudio-cli
voicestudio say "Hello from Voice Studio" --voice Storyteller
```

See [`skills/voicestudio-cli/SKILL.md`](skills/voicestudio-cli/SKILL.md) for every command and recipe.

## Build from source

The two packages share `integrations/core/`, pulled in at build time via Hatch `force-include`. Build the wheel from source (not from the sdist):

```bash
cd integrations/mcp_server && uv build --wheel   # or integrations/cli
```

## Requirements

macOS 12+ on Apple Silicon, [Voice Studio.app](https://aiaudiogen.com) installed, and an active subscription, trial, or unspent free-tier generations. Everything talks to the app's local sidecar on `127.0.0.1:58391`; without the desktop app installed, the tools do not work.

## Docs

Full developer docs live at **[aiaudiogen.com/developers](https://aiaudiogen.com/developers)**.

## License

MIT - see [LICENSE](LICENSE).
