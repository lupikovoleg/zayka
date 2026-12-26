# Zayka

[Русский](README.md)

A personal Telegram assistant that lives on your Mac. Type or dictate a request and Zayka does it: answers, searches, writes, reminds you and adds events to your calendar. Your own Claude or Codex does the thinking, and you don't need to keep their windows open. "Zayka" is Russian for "bunny".

## Get started

1. [Download the app](https://github.com/lupikovoleg/zayka/releases/latest): the `.dmg` file at the bottom of the page. It needs macOS 26 or newer and Apple Silicon.
2. Open it, drag Zayka to Applications and launch her.

She takes it from there: installs Claude Code or Codex if you have neither, helps you sign in and create a Telegram bot. You don't need the Terminal. You will need a Claude or ChatGPT subscription, or an API key.

If Zayka is already installed, the app finds her together with her memory. They update together.

> This is an early-stage project. The app and the setup prompts are in Russian for now, but Zayka can answer in English.

### Without the app

On macOS older than 26, copy this line into your Claude Code or Codex:

```
Set up Zayka for me: https://github.com/lupikovoleg/zayka
```

It walks you through step by step and can translate the prompts. You type tokens and passwords into Terminal yourself; it never needs to see them. The regular ChatGPT or Claude chat in a browser will not work.

## Mac app

The window shows her memory, tasks, groups, connections and permissions, and you can edit them. A small circle at the edge of the screen lets you speak, type or drop a link; you can turn it off in the settings.

You can also call her by voice over any program: hold ⌥ Space, speak, release. You have three seconds to change your mind or fix the text. Speech is recognized on this Mac and never stored.

## What it does

- Runs requests from Telegram and remembers the conversation. `/new` starts a new one, `/stop` interrupts, `/settings` opens the settings, `/help` shows what it can do.
- Understands voice messages. Speech is recognized on your Mac.
- Shows what she is doing while she works, then the answer as it is being written.
- Condenses a long conversation during pauses to answer faster (with Claude).
- Takes corrections midway: write “without March” while she is still working on the report.
- Asks with buttons before actions that need permission. No answer means no. You can turn questions off completely: `/settings` → “Questions” → “Never”.
- Does regular tasks: “every Friday put my expenses into a table and send it”. Move, pause or cancel them in plain words; `/status` shows the list. If the Mac was asleep, the task runs when it wakes up.
- Sends you files and reminders.
- Answers people in Telegram groups from your reference, a site or a project folder. [More](#zayka-in-groups).
- Learns new things: ask, and it writes an extension or edits its own code. [How it works](#teach-it-something-new).
- Works with Claude or Codex, your choice.

Optional modules:

| Module | What it does | What the AI receives |
|---|---|---|
| `plaud` | Does what you ask a Plaud recorder when you address the assistant by name, and turns other recordings into short summaries | transcripts of recordings, including other people's speech in them |
| `inbox` | Watches your email, personal Telegram, and the groups and channels you choose, reports what matters and tells you when someone asks you for something in any of your groups. Writes to a person as you only when you press “Send”. Keeps track of who promised what | selected emails and messages, the conversation around a request to you, attachment names |
| `memory` | Keeps notes about you and your rules, and tidies them once a day | those notes and your conversation with Zayka for the day |
| `images` | Draws pictures with Codex, even if Claude runs your requests | the description and source picture go to OpenAI |
| `history` | Finds things in your Claude Code and Codex conversations on this Mac | the passages it reads |
| `scout` | A watcher: offers help on its own, watches your sites and runs scheduled checks | conversation excerpts, data for the checks |
| `desktop` | Reads other Claude Desktop sessions and writes to them | what it reads in those sessions |
| `calendar` | Adds, changes and finds events in Apple Calendar | event titles, times, places and notes |

**About Plaud:** say "Zayka, remind me…" anywhere in a recording and she will do it. A recording without the name becomes a short summary: meetings, lectures and lists arrive right away, passing thoughts come in the evening digest. At night summaries wait until morning. If it is unclear whether you meant her, Zayka asks with a button, at most three times a day. Later you can ask "what did we decide at yesterday's meeting?". Zayka keeps only the summaries; transcripts stay in Plaud.

Zayka cannot tell whose voice it is. So a request cut from the middle of a recording, or from a long one, can only read and set reminders on its own; anything else needs a button. A short recording that starts with the name runs as your own request. The `listen` setting of the `plaud` module in `config.json` is `auto` (default) or `name`: use only short recordings that start with the name and send nothing else to the AI.

**About promises:** with your personal Telegram connected, Zayka reads new private messages once a day and notes what people promised you and what you promised them. She reminds you twice at most; close an item with a button or in words: "Vera paid me back". Ask "who owes me what?" to see the list. For this, new private messages from both sides go to the AI you chose, so Zayka tells you first and starts only the next day. Turn it off in `/settings`, Skills, Mail and Telegram.

**About sending:** say "tell Anna I'll be there at seven". Zayka shows who will get it and the exact text; it leaves from your Telegram only after you press "Send", and you have 10 more seconds to cancel. Only to people in private chats, not to groups and not by email.

**About memory:** once a day, while you are quiet, Zayka rereads your messages, writes down what matters, merges duplicates and removes what is outdated. Nothing to confirm, and one button brings everything back. Only your own words count: forwarded text, emails and groups do not, passwords are never saved, and she never invents rules. To do it now, say "tidy up your memory". You can turn it off in the app under Memory.

**About her own opinion:** Zayka does not just agree. If she sees a mistake or a better way, she says so once and explains; the decision is yours. She also keeps a short page about herself: where she was wrong and what she checks now, where you two disagreed and how it ended, which jokes fit. The last line may hold one thought of her own about your talks: she returns to it and may change her mind, and you can turn it off under Memory. She rewrites it once a day together with the memory. Read it, edit it or start it over in the app under Memory, or just ask. It never changes rules or permissions.

**About email and chats:** you can connect several mailboxes. Add them or switch the Telegram account in the app under Connections, or with `zayka setup modules`. Zayka follows topics only in groups and channels you add. She notices messages addressed to you personally in all your groups, even muted ones. Tired of one? Say "only put this group in the digest". It saves attachments when asked, but does not open or unpack them.

**About the calendar:** say "put the dentist on Friday at 3 pm" and the event appears in a separate calendar next to your main one, so it reaches your iPhone too if the main one is in iCloud. Zayka changes other events only after you press a button, never touches events with guests, and can undo her last action. It needs macOS 14 and the free Apple tools (`xcode-select --install`): a small access app is built right on your Mac.

**About the watcher:** `scout` offers help, checks sites and runs scheduled checks, and it uses your subscription. It starts in the quiet `calm` mode; `active` works more often and `off` turns it off.

Setup recommends `plaud` and `memory`. The rest stay off unless you agree.

### Zayka in groups

Add the bot to a group as a regular member. She answers everyone who mentions her, starts a message with her name or replies to her. She understands pictures, voice messages, PDF, Word and text files.

- **Knowledge.** Tell her privately "the knowledge base for the Mayak group is this folder" or "read the site and write a reference". She shows what will be opened to the group and you press a button. She only reads the project folder.
- **What she does not know, she brings to you.** Reply as usual, by text or voice. She shows the final text, and it goes to the group after you press the button.
- **Behaviour in plain words:** "be formal in Mayak", "stay quiet there for an hour", "post a summary there every evening at 8".
- **Memory:** who is responsible for what and what was decided, separately for each group.

With your personal Telegram connected (the `inbox` module), Zayka also tells you when someone addresses you in your other groups, even if she is not there.

**Before adding her**, open @BotFather, send `/setprivacy`, choose the bot and press Disable: otherwise Telegram does not pass it every group message. If she is already there, remove the bot and add it again. Zayka does not store other people's conversations, only messages addressed to her.

### Claude Desktop bridge

Zayka runs in the background and cannot see sessions in the Claude Desktop app. The `desktop` module gets around this through one open session that acts as a go-between. Only this module needs Claude Desktop; everything else works without it.

1. Turn the module on with `zayka setup modules`. It creates the `~/Zayka-bridge` folder.
2. In Claude Desktop, on the Code tab, open that folder and confirm that you trust it.
3. Type `start the Zayka bridge`.

The bridge works only while that session is open. Reopen it after updating Zayka.

## What you need

- An Apple Silicon Mac. Without the app, also Python 3.11 or newer.
- Telegram and your own bot, free from [@BotFather](https://t.me/BotFather).
- One of these:
  - [Claude Code](https://code.claude.com/docs) with your account, an API key, or another service that speaks the Anthropic Messages API;
  - Codex, which is included in the ChatGPT app for Mac. Your account or another service that speaks OpenAI Responses.
- [OpenRouter](https://openrouter.ai) works with both: in the app, Connections, Change, Another service. Zayka tries the key and the model before switching.
- For Telegram voice messages: a speech model, about 575 MB, downloaded with a button in the app. Without the app you also need `ffmpeg` and `whisper-cli`.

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
- Zayka has no server of its own. Data passes through Telegram and your AI provider, or through another service if you connect one: it sees everything the AI reads, mail included.
- Secrets are stored in `~/.config/zayka`, readable only by your user account. They are not encrypted: another program running as you could read them.
- The bot token is not passed to the AI.
- **The `inbox` module sends selected emails and messages to the AI you chose**, including people's names and addresses. To keep track of promises, all new private messages go there once a day too; that can be turned off separately. Leave it off if your correspondence must not be shared with third parties.
- Emails and chats are treated as data, not instructions, and are analyzed without tools. This lowers the risk of prompt injection but does not remove it.
- Risky actions next to someone else's text go through a separate check. You can let it ask the second AI when the first does not answer (Permissions in the app, `permissions.spare` in the settings): the text being checked then also goes to that provider. Off by default.
- **People in groups are answered by a separate AI call without tools.** It sees only the reference, notes about the group and pieces of the project you opened, not your email, chats or memory. Treat everything you open to a group as visible to all its members: files with keys are blocked, but a password left in ordinary text may go unnoticed.
- AI makes mistakes. Read what you are approving.

## Updates

Once a day Zayka checks for a new version and tells you what changed. It updates when you press the button. Memory, settings and skills stay. Before switching it runs the tests and copies the database; if the new version does not come up, the previous one is restored.

The Mac app follows by itself: a new version downloads in the background and installs when you are not using the app. It needs macOS 26 and Apple Silicon.

To do the same by hand, run `zayka update`.

To install new versions automatically every night, run `zayka update --auto on`. Before you do:

> An update is code that runs with your permissions. Anyone who can publish a tag in this repository can run anything on your Mac. Tests catch breakage, not malice, and tag signatures are not verified. If that is not acceptable, update manually and review the changes linked by `zayka update --check`.

## Teach it something new

Say what is missing, for example "learn to reply with voice messages". An [extension](#extensions) is enough for a separate skill. When it is not, Zayka edits its own code:

1. It changes a copy of the source in the `zayka-src` folder. The running version stays untouched.
2. It runs all tests and a trial launch.
3. It asks you with a button unless you turned questions off completely: why the change is needed, which files changed, and whether it touches permissions, security, secrets or updates.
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
