<!-- fleet corefile: CLAUDE-base.md
     Copy to a new repo's root as CLAUDE.md next to the instantiated
     AGENTS.md. This layer is main-session/orchestrator concerns only.
     Everything shared lives in AGENTS.md so delegated prompts can shrink
     to "read AGENTS.md, then do issue #N." The model roster is not here: fleet
     rules/model-roster.md loads in every session through ~/.claude/rules,
     and this file holds only this repo's overrides. Run the sync-corefiles
     skill to re-apply the shared sections.
     Synced from fleet corefiles @ db3c9b0, 2026-12-28 -->

@AGENTS.md

# Claude main-session guidance

Everything above (AGENTS.md) is the shared rulebook. It applies to every
agent, including subagents. What follows is for the orchestrating Claude
session only.

## Model roster overrides

These win over the default roster in `~/.claude/rules/fleet-model-roster.md`,
which loads in every session.

None.

## Session token hygiene

Per-task cost ≈ context size × wakeup count, whichever model leads,
because every background-task notification re-reads the whole
conversation. This section is spend policy (config); the measurement
behind it is fleet `docs/decisions.md` row 9.

- During big multi-stage rounds, builds beyond small surgical edits go
  to delegates picked from the default roster. Ordinary small tasks:
  author freely.
- A main session running a round by hand writes the specs, reviews
  targeted diffs, and merges. Under the `autopilot` skill, the autopilot
  launches a lead per issue and never builds, reviews or merges; each
  lead takes that work for its own issue and PR, up to the finish its
  launch message names. The autopilot's side lives in the `autopilot`
  skill, a lead's in its launch message and `delegate-issue`.
- In any session, a read that would pull 2,000-line files into the main
  context goes to a delegate that returns the 20 lines that matter.
- Batch verification into ONE delegated round with the complete
  checklist; every extra round-trip is a full-context wakeup.
- File follow-up work found mid-task as a `state/open` GitHub issue with
  enough context to start cold (`state/blocked` with `Blocked by: #N`
  when it waits on the current task), and stay on the current task; an
  idea goes to the repo's backlog. Subagents and delegates never comment
  on context hygiene (fleet `docs/decisions.md` row 61).

## Delegation mechanics

- Delegate prompt shape (the field-test exemplar `delegate-spec-task-67.md`,
  zero merge conflicts across 36 PRs): read AGENTS.md → issue #N is the spec → existing
  machinery to reuse → decisions already made → **Files you own / Do NOT
  touch** (mechanical lanes only; any other builder gets the issues in
  progress beside it and nothing off limits) → what it needs to verify its own work (config: Theo, https://youtu.be/DkNUoPbqdQ4 06:04-07:03) → gates → commit-but-don't-push.
- Check CLI availability before delegating (`command -v agent`,
  `command -v codex`, `command -v agy`); fall back to a Claude subagent if missing, with
  the same worktree isolation when it writes code.
- opus-5.6: the Agent tool with `model: 'opus'` and
  `isolation: 'worktree'`.
- grok: launch through the `cursor-agent` skill, which owns
  the command line; never a bare `agent`. codex: the `codex-review`
  skill for review, `codex-computer-use` for computer use. The skills
  are the one home for CLI flags, so a CLI change touches only them.
- **Two-deadline rule on any external wait** (field-test E3): arm an ack
  timeout and a completion timeout the moment the wait starts; silence is
  not success. Numbers, fallback, and BAD/GOOD live in the `babysit-pr`
  skill.
- **Every "done" from a delegate is a claim requiring one artifact
  produced by someone other than the builder.** The verifier runs the
  check itself, and the artifact must be one that would look different
  if the claim were false. Accepting the builder's own screenshot or
  log doesn't count (field-test E1/E4: the builder self-attested a
  design match nobody independently checked). Builders over-deliver
  against tight specs; verifiers under-verify unless forced to produce
  artifacts. Keep the verifier separate from the builder for anything
  user-visible.
- A fact outside the working tree (docs, a vendor API, pricing) goes to the `scout` agent, which has no shell or grep. Recon inside a codebase or corpus goes to an opus-5.6 subagent when the read is big enough to keep out of your context. One independent review outside a PR's review lane goes to the `reviewer` agent (scout and reviewer both live in fleet `agents/`, installed machine-level); a PR's own review follows the roster's review lanes. A multi-model panel goes to the `interrogate` skill.

## Repo-specific orchestration

- Delegates never run a real download or a real vision or speech call unless their issue is the spike (item 21) or the M1 acceptance run (item 18); everything else runs on fakes, the synthetic video, and recorded responses. When an issue does spend, read the `ai-usage` snapshot first, attach the before-and-after readings, and never pass `-m gpt-6-astra` or use Fable for frames.
- Read-only for every delegate and never in git: the output root under `FRAMEWEAVE_OUT` (Doug's analyzed videos), the kickoff recording folder on the Desktop (decision 45), and `~/Library/Caches/frameweave/`. Test inputs come from `tests/fixtures/` or are generated.
- Sibling repos are not read by delegates. The fleet repo and voice-lab were sources for the plan and are cited in `docs/`; every other checkout on this machine is off limits to delegate and lead alike.
- Verifier is never the builder's model family for anything that judges a vision lane: a sonnet subagent scores the Claude lane, gpt-6.3 Astra scores the codex lane, and the lead reads both tables.
- The lead owns `uv.lock`, `docs/decisions.md` accepted rows, and the tracking issue; delegates add `open` decision rows only.
