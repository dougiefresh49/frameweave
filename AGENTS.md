# frameweave

A Python CLI plus agent skill that turns a video (YouTube, X, a media URL, a local file) into a folder an agent can read: transcript, frames, cost and a README. For my research and for paid client recordings.

- uv only. Gate: `uv run ruff check` and `uv run pytest`. `docs/PLAN.md` is the design, `docs/format.md` the output format, `docs/decisions.md` my calls.
- Costs money or quota: any real `frameweave run`, any vision or Gemini call. `inspect`, tests and fakes are free. Do a real run only when the issue is about one, `inspect` first, and never from a subagent unless its brief says so.
- Every run prints its cost estimate before it spends. Keep that true. Frames never go to Fable or Astra.
- **Client audio never leaves this Mac:** speech-to-text stays local. Frames go only to the vision lane the run names, and `--vision none` sends nothing.
- Never commit or change what's under `FRAMEWEAVE_OUT` or the client recordings. Test with `tests/fixtures/` or generated video.
- Public repo with client work behind it: `scripts/scrub.sh` runs before a push, and a client name never lands in a commit. A fresh clone needs `git config core.hooksPath .githooks` or that check doesn't run.
