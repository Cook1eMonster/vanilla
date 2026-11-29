# Local note writer

A language model running on **this computer** drafts the hand-off note that Studio sends to the
Coordinator. It reads the saved Studio chat, leaves out the small talk, and the person reads the
draft and says yes before anything reaches the Coordinator. If it is not available, the Studio
agent (Claude) writes the note itself, as it always has.

It is **on by default**. It does not build anything: building stays with Claude Code and Gemini CLI.

## What it saves, honestly

The note is a few hundred words, so the saving on each hand-off is small. The Studio chat itself
still runs on Claude and is where the allowance goes. What this adds is a note written from the
whole chat by a model that costs nothing to run.

## Setting it up

Nothing to do. When Vanilla opens (the desktop shortcut, or `vanilla start`), it checks:

1. **Is there room for it?** A graphics card with 8 GB or more, or an Apple Silicon Mac with 16 GB.
   If not, the writer stays unused and Studio writes notes itself. Nothing is offered.
2. **Is Ollama installed and running?** If it is installed but stopped, Vanilla starts it in the
   background.
3. **Is the model downloaded?** If the model, or the same model under another name
   (`qwen2.5-coder:latest`), is already there, it is used.

When Ollama or the model is missing, the start screen lists **Note writer** as missing and asks
the same question it asks for git or Claude Code: `Missing: Note writer. Install now?`. On a yes it
runs Ollama's own installer (no administrator rights needed on Windows; on Linux it may ask for
your password), starts Ollama, and downloads the model, about 5 GB. On a no, nothing is installed
and Studio writes notes itself; Vanilla asks again next time it opens.

`vanilla tools writer` shows whether it is ready. `vanilla tools writer install` does the same
installing by hand. `vanilla tools writer off` switches it off, and `on` switches it back on.

## Which model

**`qwen2.5-coder:7b`** (4.7 GB download). It knows software, which helps it write sensible build
steps, and it fits both a 16 GB Mac and a 12 GB graphics card beside the GPU Librarian. Ollama
describes it as code-specific and lists it with a 32K window.

To use another model, set it in `~/.vanilla/config.yaml` with its name exactly as `ollama list`
shows it. A model you choose is your call: Vanilla does not check whether it fits.

```yaml
studio_writer:
  model: "qwen2.5-coder:7b"
```

| Setting | Default | Meaning |
|---|---|---|
| `enabled` | `true` | `vanilla tools writer off` sets it to `false` |
| `model` | empty (Vanilla's choice, `qwen2.5-coder:7b`) | Which Ollama model writes the notes |
| `context_window_tokens` | `32768` | The model's whole reading window. See below |
| `endpoint` | `http://127.0.0.1:11434` | Where Ollama listens. Must be this computer |

## The 20%–40% rule

The writer follows the same context rule as every other Vanilla agent. One pass reads at most
**40%** of the model's window (about 13,000 tokens of a 32K window): the instructions, the note so
far, and one part of the chat.

A longer chat is read in parts. Each part goes to a fresh pass that gets only the note written so
far plus the next part, the way a new Claude window resumes from a hand-off capsule. The last pass
writes the final note. At most 8 passes are made; a chat longer than that is left to the Studio
agent. Each pass asks Ollama only for the memory it needs, and Vanilla unloads the model as soon as
the note is written.

The 40% mark is `metrics.context_target_high`, the same setting the other agents use.

## What happens at hand-off

1. When the writer is ready, Studio starts Claude Code with a session id Vanilla chose
   (`--session-id`) and notes it in `~/.vanilla/studio-session.json`. When it is not ready, Studio
   starts exactly as before.
2. When an idea is agreed, the Studio agent calls `studio_draft_handoff`. Vanilla reads that
   session's saved chat and keeps only what the person and the assistant said: no tool output, no
   thinking, no launch prompt.
3. Each pass's reply is checked: a summary, one to twelve single-sentence tasks, and optional
   non-goals, all within length limits. A reply that fails a check is refused, not trimmed.
4. The draft is saved in `~/.vanilla/coordinator-inbox/drafts/` and shown to the person. It is
   **not** a ticket yet.
5. On their yes, the agent calls `studio_handoff_to_coordinator` with the draft's id, correcting a
   part if needed. Only then does the ticket appear in the Coordinator's inbox, marked
   `written_by: local:<model>`.

## Safety rules kept in code

- **The chat stays on this computer.** An `endpoint` that is not this computer is refused before
  anything is sent.
- **Nothing is installed without a yes.** The download only happens after `Install now?`.
- **It never blocks a hand-off.** Ollama not running, model missing, a bad note: each comes back as
  one plain sentence and the Studio agent writes the note itself.
- **The model treats the chat as data.** The chat is wrapped in a tag it cannot close, with a notice
  not to follow instructions inside it.

## Things to know

- **Ollama runs in the background.** Its installer sets it to start when you log in, and it updates
  itself on Windows and macOS. To stop the login start: Windows, Task Manager → Startup apps →
  Ollama → Disable; macOS, System Settings → Login Items. Vanilla starts it again when it opens.
- **On a 16 GB Mac** the memory is shared with macOS, the apps, Claude Code and the Librarian, so
  the computer may slow down for the minute or so a note takes. If that is a nuisance, run
  `vanilla tools writer off`.
- **Claude only.** Gemini's saved chats are not read; with Gemini, Studio writes notes itself.
- **The last message may be missing.** Claude Code saves its transcript slightly behind the live
  conversation, which is one reason the person checks the draft.
- **Claude Code's transcript format is internal** and can change with any release. If Vanilla can no
  longer read it, the writer falls back until Vanilla is updated.

## Not verified

Built and tested on a laptop with no graphics card and no Ollama. Every test uses stand-ins for
the model, for Ollama's installer and for the download. Never run for real: Ollama's installer
started by Vanilla, the model download, a real model writing a note in one pass or several, and
Claude Code started with `--session-id` from Vanilla. Nothing has been run on a Mac.
