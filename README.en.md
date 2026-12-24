# Zayka

[Русский](README.md)

A personal Telegram assistant that lives on your Mac. Type or dictate a request and Zayka does it: answers, searches, writes, reminds you and adds events to your calendar. Your own Claude or Codex does the thinking, and you don't need to keep their windows open. "Zayka" is Russian for "bunny".

## Get started

**Copy this line into your Claude Code or Codex:**

```
Set up Zayka for me: https://github.com/lupikovoleg/zayka
```

It walks you through the rest step by step. You type tokens and passwords into Terminal yourself; it never needs to see them.

> This is an early-stage project. The regular ChatGPT or Claude chat in a browser will not work: you need Claude Code or Codex on your computer. Zayka can answer in English, but the setup prompts and some module messages are currently in Russian only. Your agent can translate them.

## What it does

- Runs requests from Telegram and remembers the conversation. `/new` starts a new one, `/stop` interrupts, `/settings` opens the settings, `/help` shows what it can do.
- Understands voice messages. Speech is recognized on your Mac.
- Asks with buttons before actions that need permission. No answer means no.
- Sends you files and reminders.
- Learns new things: ask, and it writes an extension or edits its own code. [How it works](#teach-it-something-new).
- Works with Claude or Codex, your choice.

Optional modules:

| Module | What it does | What the AI receives |
|---|---|---|
| `plaud` | Does what you ask a Plaud recorder when you address the assistant by name, and turns other recordings into short summaries | transcripts of recordings, including other people's speech in them |
| `inbox` | Watches your email, personal Telegram, and the groups and channels you choose, and reports what matters. Read-only | selected emails and messages, attachment names |
| `memory` | Keeps notes about you and your rules | those notes |
| `images` | Draws pictures with Codex, even if Claude runs your requests | the description and source picture go to OpenAI |
| `history` | Finds things in your Claude Code and Codex conversations on this Mac | the passages it reads |
| `scout` | A watcher: offers help on its own, watches your sites and runs scheduled checks | conversation excerpts, data for the checks |
| `desktop` | Reads other Claude Desktop sessions and writes to them | what it reads in those sessions |
| `calendar` | Adds, changes and finds events in Apple Calendar | event titles, times, places and notes |

**About Plaud:** say "Zayka, remind me…" anywhere in a recording and she will do it. A recording without the name becomes a short summary: meetings, lectures and lists arrive right away, passing thoughts come in the evening digest. At night summaries wait until morning. If it is unclear whether you meant her, Zayka asks with a button, at most three times a day. Later you can ask "what did we decide at yesterday's meeting?". Zayka keeps only the summaries; transcripts stay in Plaud.

Zayka cannot tell whose voice it is. So a request cut from the middle of a recording, or from a long one, can only read and set reminders on its own; anything else needs a button. A short recording that starts with the name runs as your own request. The `listen` setting of the `plaud` module in `config.json` is `auto` (default) or `name`: use only short recordings that start with the name and send nothing else to the AI.

**About email and chats:** Zayka watches groups and channels only if you add them. It saves attachments when asked, but does not open or unpack them.

**About the calendar:** say "put the dentist on Friday at 3 pm" and the event appears in a separate calendar next to your main one, so it reaches your iPhone too if the main one is in iCloud. Zayka changes other events only after you press a button, never touches events with guests, and can undo her last action. It needs macOS 14 and the free Apple tools (`xcode-select --install`): a small access app is built right on your Mac.

**About the watcher:** `scout` offers help, checks sites and runs scheduled checks, and it uses your subscription. It starts in the quiet `calm` mode; `active` works more often and `off` turns it off.

Setup recommends `plaud` and `memory`. The rest stay off unless you agree.

### Claude Desktop bridge

Zayka runs in the background and cannot see sessions in the Claude Desktop app. The `desktop` module gets around this through one open session that acts as a go-between. Only this module needs Claude Desktop; everything else works without it.

1. Turn the module on with `zayka setup modules`. It creates the `~/Zayka-bridge` folder.
2. In Claude Desktop, on the Code tab, open that folder and confirm that you trust it.
3. Type `start the Zayka bridge`.

The bridge works only while that session is open. Reopen it after updating Zayka.

## What you need

- An Apple Silicon Mac and Python 3.11 or newer.
- Telegram and your own bot, free from [@BotFather](https://t.me/BotFather).
- One of these:
  - [Claude Code](https://code.claude.com/docs) with your account, an API key, or your own gateway URL and token;
  - Codex, which is included in the ChatGPT app for Mac.
- For voice messages: `ffmpeg`, `whisper-cli` and a speech model, about 575 MB.

Requests use your own subscription or API key. Zayka does not answer while the Mac is asleep or off.

## Manual installation

Get the [latest release](https://github.com/lupikovoleg/zayka/releases) with `git clone --branch <tag>`, then run:

```bash
bash install.sh
~/.local/bin/zayka setup
```

No `sudo`. Missing programs are listed and installed only if you agree.

| Command | Purpose |
|---|---|
| `zayka setup` | configure or change settings; safe to repeat |
| `zayka doctor` | check everything without using AI tokens |
| `zayka service status` | service state; also `start`, `stop`, `restart`, `uninstall` |
| `zayka update` | update |
| `zayka self back` | return to the code used before the last edit |

The Claude Code plugin is optional. It adds a skill for setting up, checking and updating Zayka:

```bash
claude plugin marketplace add 'lupikovoleg/zayka'
claude plugin install zayka@zayka
```

## Privacy and security

- It obeys only its owner, who is identified by a one-time code during setup.
- Zayka has no server of its own. Data passes through Telegram and your AI provider, plus your gateway if you set one.
- Secrets are stored in `~/.config/zayka`, readable only by your user account. They are not encrypted: another program running as you could read them.
- The bot token is not passed to the AI.
- **The `inbox` module sends selected emails and messages to the AI you chose**, including people's names and addresses. Leave it off if your correspondence must not be shared with third parties.
- Emails and chats are treated as data, not instructions, and are analyzed without tools. This lowers the risk of prompt injection but does not remove it.
- AI makes mistakes. Read what you are approving.

## Updates

Once a day Zayka checks for a new version and tells you what changed. It updates when you press the button. Memory, settings and skills stay. Before switching it runs the tests and copies the database; if the new version does not come up, the previous one is restored.

To do the same by hand, run `zayka update`.

To install new versions automatically every night, run `zayka update --auto on`. Before you do:

> An update is code that runs with your permissions. Anyone who can publish a tag in this repository can run anything on your Mac. Tests catch breakage, not malice, and tag signatures are not verified. If that is not acceptable, update manually and review the changes linked by `zayka update --check`.

## Teach it something new

Say what is missing, for example "learn to reply with voice messages". An [extension](#extensions) is enough for a separate skill. When it is not, Zayka edits its own code:

1. It changes a copy of the source in the `zayka-src` folder. The running version stays untouched.
2. It runs all tests and a trial launch.
3. It asks you with a button at any permission level: why the change is needed, which files changed, and whether it touches permissions, security, secrets or updates.
4. It installs exactly what was tested and restarts. If the new version does not come up or cannot message you, the previous one is restored.

To undo, say "go back to the previous version", or run `zayka self back` in Terminal if Zayka is silent. `zayka self back official` restores the official code.

Updates are merged with your edits and installed after the same button. On a conflict the working version stays and Zayka tells you. Your edits are never sent to GitHub automatically.

> The AI writes the change, and it runs with your permissions. Tests catch breakage, not every mistake. The copy and its tests are not isolated from the rest of your Mac.

## Extensions

Zayka usually writes them herself: just ask. To write your own, start with `zayka extension new NAME`, which creates a working example with a test. The interface is described in [zayka/api.py](zayka/api.py). Extensions run with your permissions, so install only what you trust.

## Roadmap

Plaud is the only voice recorder supported today. Everything below is planned, **compatibility has not been tested**, and there are no dates:

- Yandex Pin;
- the Omi pendant and other recorders;
- AI providers other than Claude and Codex;
- Linux and Windows;
- running on a server: later.
