# Local note writer (optional)

Normally the Studio agent (Claude or Gemini) writes the hand-off note that goes to the Coordinator.
With this switched on, a language model running on **this computer** drafts the note from the saved
Studio chat instead. The person reads the draft and says yes before anything reaches the Coordinator.

It is **off by default** and meant for a computer with its own graphics card and spare memory.
Do not switch it on for a laptop that already shares its memory with the GPU Librarian.

## What it saves, honestly

The note is a few hundred words, so the saving on each hand-off is small. The Studio chat itself
still runs on Claude and is where the allowance goes. What this adds is a note written from the
whole chat by a model that costs nothing to run, with the small talk left out.

## Switching it on

1. Install [Ollama](https://ollama.com) and download a model: `ollama pull <model>`.
2. Add this to `~/.vanilla/config.yaml`, using the model name exactly as `ollama list` shows it:

   ```yaml
   studio_writer:
     model: "<model>"
   ```

3. Open Studio with Claude (`vanilla home`). `vanilla maintain` shows a "Local Note Writer" line
   saying whether Ollama is answering and has the model.

To switch it off, set `model: ""` or delete the block.

## Which model

Pick a general model, not a coding one: the job is summarising a conversation. Prefer one without a
"thinking" mode, which is untested here.

| Computer | Model | Download | Note |
|---|---|---|---|
| Graphics card with 12 GB | `gemma3:12b` | 8.2 GB | First choice |
| Same card, if notes are slow or often fall back | `gemma3:4b` | 3.4 GB | Fits easily; weaker, so check drafts more carefully |
| Mac with 16 GB shared memory | leave it off | | See below |

Download sizes are from Ollama's library pages (checked 2026-11-29). Ollama does not publish how
much graphics memory a model needs, so "fits" is an estimate: the download size plus room for the
chat. The GPU Librarian's models use the same card, and Ollama cannot move them out of the way.

After the first hand-off, run `ollama ps`. Its Processor column says `100% GPU` when the model fit
on the card. A split such as `48%/52% CPU/GPU` means part of it is in ordinary memory: it still
works, only slower. If a note takes more than five minutes, Vanilla stops waiting and the Studio
agent writes it.

**On a 16 GB Mac:** the memory is shared between macOS, the apps, Claude Code and the Librarian's
models. Only the small `gemma3:4b` would fit beside them, it writes weaker notes, and the saving per
note is small. Leaving it off costs nothing: Studio writes the note as it always has.

Two more settings exist; leave them alone unless you need them:

| Setting | Default | Meaning |
|---|---|---|
| `endpoint` | `http://127.0.0.1:11434` | Where Ollama listens. Must be this computer. |
| `context_tokens` | `16384` | How much chat the model reads at once. Higher needs more graphics memory. |

## What happens at hand-off

1. Opening Studio gives the Claude Code session an id Vanilla chose (`--session-id`) and notes it in
   `~/.vanilla/studio-session.json`.
2. When an idea is agreed, the Studio agent calls `studio_draft_handoff`. Vanilla reads that
   session's saved chat, keeps only what the person and the assistant said (no tool output, no
   thinking, no launch prompt), and sends it to the local model.
3. The model's reply is checked: it must be a summary, one to twelve single-sentence tasks, and
   optional non-goals, all within length limits. A reply that fails a check is refused, not trimmed.
4. The draft is saved in `~/.vanilla/coordinator-inbox/drafts/` and shown to the person. It is
   **not** a ticket yet.
5. On their yes, the agent calls `studio_handoff_to_coordinator` with the draft's id (correcting a
   part if needed). Only then does the ticket appear in the Coordinator's inbox, marked
   `written_by: local:<model>`.

## Safety rules kept in code

- **The chat stays on this computer.** An `endpoint` that is not this computer is refused before
  anything is sent.
- **It never blocks a hand-off.** Ollama not running, model missing, chat too long, a bad note:
  each comes back as one plain sentence and the Studio agent writes the note itself, as before.
- **Nothing is installed or downloaded by Vanilla.** Installing Ollama and pulling a model are the
  owner's own steps.
- **The model treats the chat as data.** The chat is wrapped in a tag it cannot close, with a notice
  not to follow instructions inside it.

## Limits

- **Claude only.** Gemini's saved chats are not read; with Gemini, Studio works as before.
- **One window's chat.** After `vanilla home --resume`, the model gets the new window's chat plus the
  hand-off capsule from the earlier one, not the earlier chat itself.
- **Long chats fall back.** A chat longer than the model is set to read is not cut down; the Studio
  agent writes that note.
- **The last message may be missing.** Claude Code saves its transcript slightly behind the live
  conversation, which is one reason the person checks the draft.
- **Claude Code's transcript format is internal** and can change with any release. If Vanilla can no
  longer read it, the writer falls back until Vanilla is updated.
- **Thinking models are untested.** Vanilla does not send Ollama's `think` option; a model that
  thinks before answering will spend part of `context_tokens` on that.

## Not verified

This was built and tested on a laptop with no graphics card and no Ollama. Every test uses a
stand-in for the model. Never run for real: a real Ollama, a real model writing a note, and Claude
Code started with `--session-id` from Vanilla. The first hand-off on the workstation is the first
real run.
