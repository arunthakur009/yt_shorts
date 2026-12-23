# Creative workflow

The creative package is five linked files in `projects/<project-id>/creative/`:

| Artifact | What it holds |
|---|---|
| `brief.json` | Topic, audience, tone, duration, visual direction |
| `research.json` | Sources, claims, and open questions |
| `script.json` | Narration segments with timing and the claims they rely on |
| `storyboard.json` | Scenes, their timing, and what they show |
| `production_plan.json` | Render and audio plan, calculated by the Studio |

Working samples of the first four are in [`examples/mary-celeste`](../examples/mary-celeste).

## Working with a coding agent, or by hand

No LLM API key is needed. The agent, or you, writes the files and the Studio checks them.

```bash
# 1. Start
studio create "Unexplained radio signals from deep space" --duration 30 --json

# 2. Gather sources (optional; needs TAVILY_API_KEY or BRAVE_API_KEY)
studio creative research <project-id> --query "fast radio bursts origin" --json

# 3. Find out how many words fit
studio creative budget <project-id> --duration 30 --voice en-US-AndrewNeural --json

# 4. Validate and save
studio creative commit <project-id> \
  --brief-file brief.json --script-file script.json --storyboard-file storyboard.json \
  --research-file research.json --json

# 5. Review
studio inspect-creative <project-id>
```

`commit` fills in the project ID and original prompt, checks timing and scene layout, builds the production plan, and stops so you can review. Nothing is rendered yet.

`--research-file` is optional. Without it, the package records that no research was done and that facts need checking.

Agent instructions are in `.agents/skills/`. They are plain Markdown and work with any agent that can read files and run commands.

## Standalone mode

With `OPENROUTER_API_KEY` set, one command writes the whole package:

```bash
studio create-from-prompt "Unexplained radio signals from deep space" \
  --duration 45 --style documentary --renderer code_driven
```

Add `--no-research` if you have no search key. It also stops for review.

## How claims are verified

Each claim has a status (`verified`, `partially_supported`, `unverified`, `conflicting`, or `speculation`) and lists its sources.

- When sources were gathered with `studio creative research`, URLs that were not retrieved are removed.
- A claim with no valid source is downgraded to `unverified`.

The Studio checks that citations exist. It does not read the source to confirm it supports the claim, so do that yourself.

## Revising

A change affects only what depends on it:

| Change | Becomes out of date |
|---|---|
| Brief: renderer | Production plan |
| Brief: visual direction or style | Storyboard, production plan |
| Research | Script, storyboard, production plan |
| Script | Storyboard, production plan |
| Storyboard | Production plan |

```bash
studio revise <project-id> --artifact brief --visual-direction "Candle-lit, sepia, slow"
studio creative plan <project-id>                     # what needs redoing
studio creative contract <project-id> storyboard      # what the new file must contain
studio creative regenerate <project-id> --draft storyboard=storyboard.json --auto-plan
studio creative regenerate <project-id> --check-only  # confirm everything is current
```

Earlier versions are kept in `creative/history/`.

### Exit codes for `regenerate`

| Code | Meaning |
|---|---|
| 0 | Everything is current, or changes were saved |
| 1 | Missing creative files or an internal error |
| 2 | A file failed validation |
| 3 | Required drafts are missing, or work is pending with `--check-only` |
| 4 | An upstream file changed while you were working |
| 5 | Project not found |
