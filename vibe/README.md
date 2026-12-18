# Vibe Code

A local AI coding assistant. Runs entirely on your machine — no API keys, no cloud.

Supports two backends: **ollama** (recommended, easy model management) and **llama-cpp** (direct GGUF, full CUDA control).

## On SynapseOS

`vibe` is the desktop assistant as well as the coding one. The bar has a speech
bubble on it (Assistant); pressing it opens the chat window, and pressing it
again closes it. `vibe gui` opens the same window from anywhere, `vibe` on its
own is still the terminal REPL, and both are the same assistant — one
conversation loop, one tool set, one set of confirmations.

**It can act on the desktop.** Alongside reading and writing files and running
commands, it can open a URL, a folder — including your own by their plain
names, "downloads", "pictures", "home" — an application or one of the desktop's
own panels (`desktop_open`), report what this machine actually is
(`system_info`), run any of the compositor's actions
(`desktop_action`), and change a desktop setting and apply it live —
`bar_edge`, `dock_edge`, the theme, the wallpaper (`desktop_setting`). Anything
that WRITES asks first, and anything that only opens something does not. In the chat window an ask says what it wants in a sentence ("Replace
~/notes/todo.md (42 lines)", "Run a command: …"), with the tool and its
arguments under it, and counts down: with no answer in 5 minutes it is
declined, and the chat says so. The bar under it drains, and turns red in the
last half minute.

**It can answer with a picture.** When numbers compare or change, it draws a
chart under its answer: bars, a line over time, or how one whole splits up
(`draw_chart`). It can also show an image file from this machine
(`show_image`). In the chat window the picture sits in the conversation, in the
window's theme. **Numbers** lists the chart's values as text, and **Open**
opens it full size. At the `vibe ❯` prompt the chart is printed as text, with
the path of its file. Neither tool asks first, since neither changes anything.
The newest 300 pictures are kept in `~/.local/share/vibe/pictures`, and `vibe
jobs show` lists a run's pictures.

**It can look at a picture you send.** Drop a picture on the chat window, or
type `/attach PATH`. It waits over the input until the next line is sent, and
✕ takes it off. Up to four go with one message, and a picture can go with no
words. At the `vibe ❯` prompt it is `/attach PATH` and `/detach`; for one task,
`vibe run --image PATH "…"`. A photo sent to the chat app's bot goes the same
way. PNG, JPEG, GIF and WebP are taken. A model that can see is sent the
picture itself, made smaller past 1568 pixels (with `python-pillow`, or
ImageMagick). The local model, llama.cpp and Claude Code cannot see pictures:
they are told one was sent, and where the file is, and the answer says so. The
same happens when a cloud model refuses a picture.

**Everyday requests never reach a model.** "what time is it", "open youtube",
"is firefox installed" are answered by `synsh`, which already answers them from
a table in milliseconds. synsh is asked whether it claims a line — the list
lives there, not here, so an intent added to synsh reaches this with nothing
here edited.

**Neither do plain desktop requests.** "open downloads", "what's in my
documents", "lock the screen", "move the bar to the bottom" — the assistant
resolves the folder, the panel or the verb and does it. No model is loaded, no
tokens are generated, and the answer is the tool's own words. The header says
`auto · direct` when that is what happened.

```bash
vibe intents                       # what it answers directly
vibe intents "open my downloads"   # what a line would do — and does nothing
```

**Nor do its own commands.** In the chat window and at the `vibe ❯` prompt,
`/crew add writer --preset writer` runs that command, and so does the shell
spelling, `vibe crew add writer --preset writer` — every command that has a `/`
there. Both show their hints in the `/` form. A command that runs only from a
shell, such as `vibe channel serve`, keeps the `vibe` form: run it in a shell.

It covers opening (a folder by its plain name, an app, a panel, a path, a URL),
reading a folder, the compositor's verbs by the phrases people use for them,
the bar and dock settings, and what this machine is. Anything that writes still
asks first: the line is *does it write*, and it does not move because a model
was not involved.

**And it never guesses at the hardware.** "pc stats", "what are my specs",
"how much ram do i have" are read off this machine — /proc, the DMI tables,
`lspci`, `nvidia-smi` — and a field that cannot be read is left out rather than
filled in (`system_info`). It is the same rule as the folder listing: a
question this machine can answer and a model cannot is not a question to put
to a model.

⚠ **It claims whole lines and nothing else.** `open`, `run`, `list` and `lock`
are all real programs and real English, so "how do I open my downloads from a
script" is not "open downloads" and goes to the model, where it belongs. A verb
that matches but names nothing real on this machine is handed on too — nothing
is answered on a guess.

⚠ **Ask and Plan do not act.** In Ask you asked for an answer; in Plan you asked
what *would* be done. Auto and Agent carry a request out.

**Ask, Agent, Plan — picked for you, or chosen by hand.**

| mode | what it does |
|---|---|
| **Ask** | answers, and touches nothing — no tools at all |
| **Agent** | answers and does it, asking before anything is written |
| **Plan** | looks around with read-only tools and writes out the steps instead of taking them |
| **Auto** | the default: picks one of the three per message |

Auto is not a fourth behaviour — it resolves to one of the three and then acts
exactly as if you had chosen it. The header shows which (`auto · plan`), so a
routed turn is reviewable. The picker is a router over evidence the process
already has, not a second call to the model: asking the model which mode to use
costs a whole round trip before the first token, and it is wrong in exactly the
cases that matter.

**It is also a shell.** Type `ls -la` and it runs it — no model in the path, no
guess at what the output might have been. Whether a line is a command is
`synsh`'s judgement (`synsh --classify`), not a second opinion grown here, and
synsh's own prefixes work: `!` forces a command, `?` forces a question.

⛔ It always asks first. synsh calls "make me a sandwich" a command, because
`make` is a real program — no classifier gets that right from the words alone.
The answer is not a better classifier; it is showing you the command and
waiting.

**It speaks and it listens.** The 🔊 button reads answers aloud; the 🎤 button
takes one spoken line, shows you what it heard, and answers it. On the command
line that is `vibe voice say …`, `vibe voice listen`, `vibe voice level`,
`vibe voice status`.

⛔ Neither half is implemented here. chibi already ships a working voice stack —
piper for speech, faster-whisper for hearing, both with their models — and it
carries a year of things only learned by using it. vibe imports chibi's rather
than growing a second one, so there is one voice on the machine; `syn-speak`,
the desktop's screen reader, speaks through the same door. Without chibi,
speech falls back to espeak-ng and dictation says what is missing.

**It can answer to its name.** Turn on *wake* and say "Synapse, what's the
weather" — or "computer", which whisper transcribes correctly every time where a
product name is a coin toss.

⛔ It ships off, and it is the most serious switch here: armed, it leaves a
microphone open. Every utterance is transcribed **locally** by the model already
on disk, and a line that does not name the assistant is dropped — it reaches no
model, no log and no disk. Only a line that wakes it becomes a request, and then
it goes wherever your backend goes. On a cloud backend it says so out loud when
you arm it.

It is a user service (`vibe wake on`, or **Control panel ▸ Sound ▸ Answer to
its name**) rather than something the chat window owns — a hands-free assistant
you have to be hands-on to start is not one.

While it is on **the bar says so**: the assistant button turns into a microphone
in the warning colour. That is deliberate — the chat window can be closed or on
another workspace, and a disclosure nobody is looking at is not one.

**It shows that it heard you.** When a line wakes it:

- a short chime plays;
- the assistant button stops showing the microphone: a blinking speech bubble
  while it works on the answer, a speaker while it says it, then the microphone
  again once it is listening;
- with the chat window closed, a notification shows the words it heard, and the
  answer replaces it.

The microphone is closed while it answers, so it never hears itself. Nothing
happening means it did not catch its name: say it again.

```
# ~/.config/synui/wake.state
chime = off            # no sound
chime = bell           # or any sound from the sound theme, or a file path
```

A follow-up inside 22 seconds of the answer needs no name, and the window closes
after four turns that never name it. That last part is the whole defence against
a room with a television in it: a person says the name again now and then; a
broadcast holding a conversation with itself never does. The design is chibi's.

Hands-free there is nobody at the screen to say yes, so anything that would ask
first (running a command, writing a file, changing a setting) is not done. A
notification names it; ask again in the chat window to allow it.

**Checking your microphone.** `vibe voice level` listens for 8 seconds (or
`vibe voice level 20`) through the same path the assistant uses, draws a live
meter, and ends with what to do:

| it says | meaning |
|---|---|
| good | your voice reads as speech, and the room between words as quiet |
| too quiet | your voice never reached the level it listens for: turn the microphone up |
| too loud | the signal clipped: turn the microphone down |
| the room never reads as quiet | background sound (music from speakers, a fan) is loud enough to count as speech, so it cannot tell when you stop |
| silent | nothing arrived: check the microphone is not muted and is the default input |

The bar's mixer (right-click the volume module) shows a live meter under each
input device while it is open, with the band a voice should reach marked.

**The backend is switchable, including to a paid one.**

```bash
vibe provider               # every backend: which is in use, its key, its model
vibe provider openrouter    # pick one (it applies to the next `vibe`)
vibe key openrouter         # prompts, and stores it 0600 in ~/.config/synui/ai/
vibe model groq <id>        # which model a provider is asked for
vibe models groq            # the provider's own list of models, asked live
```

| backend | what it is | key |
|---|---|---|
| `synapd` | the model already resident on the GPU — the default, no second model and no extra VRAM | none |
| `ollama`, `llama_cpp` | a local model of your own | none |
| `anthropic` | Claude, through the official SDK (`python-anthropic`, an optdepend), with adaptive thinking and the tool-use blocks | `ANTHROPIC_API_KEY` |
| `claude_code` | Claude Code's `claude -p`, on your own Claude Code sign-in | none — sign in with `claude` |
| `openai` | OpenAI | `OPENAI_API_KEY` |
| `openrouter` | most of the models below and more, through one key; reports each request's exact cost | `OPENROUTER_API_KEY` |
| `groq`, `deepseek`, `mistral`, `grok`, `kimi`, `gemini` | Groq, DeepSeek, Mistral, xAI's Grok, Moonshot's Kimi, Google's Gemini | `GROQ_API_KEY`, `DEEPSEEK_API_KEY`, `MISTRAL_API_KEY`, `XAI_API_KEY`, `MOONSHOT_API_KEY`, `GEMINI_API_KEY` |

Every paid backend except Claude and Claude Code speaks the OpenAI
chat-completions endpoint at the provider's own address;
`VIBE_<NAME>_HOST` in `~/.config/synui/vibe.env` points one elsewhere, and
`VIBE_<NAME>_MAX_TOKENS` caps its replies. `claude_code` runs with Claude
Code's own tools switched off and without your Claude Code settings, hooks,
plugins, MCP servers or `CLAUDE.md`: vibe's tools, confirmations and sandbox
apply exactly as with every other backend.

A key goes into the **system keyring** where a desktop has one, and into
`~/.config/synui/ai/<provider>.key` at 0600 where it does not. The variable in
the table beats both, for a single run. `vibe key <provider> --forget` removes
it from everywhere.

**What the paid backends cost, and the limits on it.**

```bash
vibe spend                         # today, by provider and model; the month; the limits
vibe spend log                     # the last 20 requests
vibe spend limit job 2             # per job: one turn, every tool round in it
vibe spend limit day 25            # per calendar day
vibe spend limit day off
vibe spend price groq openai/gpt-oss-120b 0.15 0.60   # USD per million tokens, in and out
```

Every request to a paid backend is recorded in `~/.local/share/vibe/spend.db`.
The limits default to **$2.00 a job** and **$25.00 a day**. A limit stops the
next request once it is reached, so a turn can go over by the one request it was
already receiving.

The cost of a request comes from the provider where it reports one (OpenRouter,
Claude Code), from Anthropic's published prices for `anthropic`, or from a price
you set with `vibe spend price`. Requests to any other provider are counted in
tokens and shown as **unpriced** until you set a price, and unpriced requests do
not count toward the limits. On a Claude plan, `claude_code` uses the plan's
allowance and is not billed; the spending limits still count it at the list
price Claude Code reports. `vibe provider` and `vibe spend limit` say so beside
it.

In the chat window, **☰ ▸ Backend** lists the backends, sets the model, and
shows what today has cost; the header shows today's figure beside the model
while a paid backend is in use. `/spend`, `/model` and `/models` do what the
commands do.

**What was used, day by day.**

```bash
vibe usage                         # jobs per day, the last 20 weeks
vibe usage spend                   # what the paid backends cost per day
vibe usage tokens --weeks 8        # their tokens, the last 8 weeks
vibe usage 2026-12-16              # one day (also: today, yesterday)
vibe usage --json
```

A calendar: a column a week, a row a weekday, darker for more, with the total
and the busiest day under it. A job is a task carried out with `vibe run`, by a
routine, a webhook or the chat app; a crew member's or a workflow step's part
of a job is not counted again. Spend and tokens are the paid backends': the
local model is not metered, and a conversation on it does not show. The week
starts on the day your locale starts it on.

In the chat window, **☰ ▸ Backend ▸ Usage calendar…** draws it: **Jobs**,
**Spend** or **Tokens** above it, and pointing at a day says what it was.
Today is ringed; on **Spend**, a day over the daily limit is ringed in amber.
The spending limits are a card under it, with **Change limits…**. `/usage` in
the terminal and in the chat app prints the text calendar.

**It can carry out a task on a schedule, with nobody there.**

```bash
vibe run "what is on my todo list today, and what is overdue?"
vibe run --provider claude_code --budget 0.50 "summarise the files in ~/notes"
echo "what changed in ~/projects this week?" | vibe run --unattended
vibe run --image ~/Pictures/receipt.jpg "what did this cost, and where?"

vibe routine add morning "Mon..Fri 07:30" "what is on my list today, and what is overdue?"
vibe routine add tidy "Sun 21:00" "list what is in ~/Downloads, oldest first" \
    --provider openrouter --budget 0.25
vibe routine                 # each routine, its next run and its last
vibe routine show morning    # its settings and its last five runs
vibe routine run morning     # now
vibe routine off morning     # stop its timer; `on` starts it again
vibe routine rm morning
vibe jobs                    # the last 20 runs, routines and `vibe run` alike
vibe jobs show 3f2a          # one run: the task, every tool, the cost, the answer
```

`vibe run` gives one task to the assistant in Agent mode and prints the answer.
A routine is a task with a schedule, and optionally its own `--provider`,
`--model`, `--mode` and `--budget`. The schedule is a systemd calendar: `daily`,
`hourly`, `07:30`, `Mon..Fri 08:00`, `*:0/30` (every half hour), `Sun 21:00`.
Each routine is kept in `~/.config/synui/ai/routines/<name>.json` and started
by a user timer, `vibe-routine-<name>.timer`; when it finishes, a notification
shows the answer. `vibe routine sync` rebuilds every timer from the routines.

A routine runs with nobody at the desk. Anything that asks first in the window —
writing or moving a file, running a command, changing a setting, and here also
opening an app, a folder or music — is asked over the chat app when one is
paired (below). With no chat app, or no answer in time, it is declined and
written to the run's log, and the answer says what it would have done. `vibe
run` at a terminal asks you instead, unless you give it `--unattended`. A run that
finished with actions declined says which ones, in words ("Run a command: rm
-rf ~/old", "Create ~/notes/today.md"): at the end of its output, in the
desktop notification and the chat app's report ("done, but 2 actions not
allowed"), as `[2 actions not allowed]` in `vibe jobs`, and under **not
allowed** in `vibe jobs show`.

A routine's **allow list** says what it may do without asking anyone. Each rule
names a tool, and can narrow it to one command or one folder:

```bash
vibe routine add notes daily "write today's summary to ~/notes/today.md" \
    --allow write_file:~/notes
vibe routine allow notes "bash:git -C ~/notes pull"   # exactly this command
vibe routine allow notes "bash:ls *"                  # this command, any arguments
vibe routine allow notes desktop_open                 # a whole tool
vibe routine allow notes mcp:github                   # every tool of an MCP server
vibe routine disallow notes "bash:ls *"               # or --all
vibe run --allow write_file:~/notes "…"               # one run
```

`write_file:`, `edit_file:` and `move_file:` (both ends) take a folder or a
file; `desktop_action:NAME` and `desktop_setting:KEY` take one action or one
setting; `mcp__SERVER__TOOL` names one MCP tool. An allowed action runs without
a question — in the chat app too — and is logged as `allowed` with the rule
that let it. A command rule never matches a line containing `;` `&` `|` `` ` ``
`$` `(` `)` `<` `>` or a line break, and a folder rule compares real paths, so a
symlink out of the folder is outside it. `bash:CMD *` allows any arguments,
including ones that change what the command does; prefer the exact form.

Each run is one job for the spending limits. A routine's `--budget` replaces the
per-job limit for that routine, and the day limit applies as always. While a
game is running, a routine on the local model is skipped, and one on a cloud
backend runs without a notification.

Routines run while you are logged in. A run missed while the computer was off
happens once at the next login. `vibe routine linger on` keeps them running
while you are logged out, and after a restart before anyone logs in; `vibe
routine linger off` turns that off again.

In the chat window, **☰ ▸ Routines** lists the routines and their recent runs,
starts an allow rule (**Allow a routine…**), and turns **Run while logged out**
on and off. `/routine` and `/jobs` do what the commands do, and `/routine run
<name>` starts a routine in the background.

**It can start a task when something calls it.**

```bash
vibe hook add issues --task "Summarise this GitHub event in two lines: {body}" \
    --provider openrouter --budget 0.10
vibe hook                     # the webhooks, where they listen, their last call
vibe hook show issues         # its address, a curl line, its last calls
vibe hook token issues        # its token (--new replaces it)
vibe hook test issues         # call it, as a sender would
vibe hook allow issues write_file:~/notes
vibe hook listen 192.168.1.10:8737   # reachable from the LAN; `default` puts it back
vibe hook off issues          # refuse calls (403); `on` takes them again
vibe hook rm issues
```

A webhook is a name, a token and what to do with what arrives: a task for the
assistant, `--agent` for a member of the crew, or `--flow` for a workflow, with
its own `--provider`, `--model`, `--mode`, `--budget` and `--allow` rules, as a
routine has. A call is a POST to `http://127.0.0.1:8737/hook/NAME` with up to
64 KB of anything in the body and the token as `Authorization: Bearer TOKEN` —
or `X-Vibe-Token`, GitLab's `X-Gitlab-Token`, `?token=`, or a GitHub, Gitea or
Forgejo webhook whose secret is the token:

```bash
curl -H "Authorization: Bearer $(vibe hook token issues)" \
    --data-binary @event.json http://127.0.0.1:8737/hook/issues
```

The answer is `202` and the job's id. The result goes to `vibe jobs`, a
notification and the chat app, never back to the caller. The body reaches the
model inside a fence, as data from outside the machine: `{body}` in `--task`
places it, `{event}` is the sender's event name. Everything the confirmation
gate covers is asked over the chat app or declined, unless the hook's allow list
names it. A hook takes 12 calls an hour (`--per-hour`, up to 120) and three
webhook jobs run at once; past either the caller gets `429` or `503` with
`Retry-After`. The listener is `vibe-hooks.socket`, on the loopback unless
`vibe hook listen` moves it: `vibe hook add` turns it on, removing the last hook
turns it off, and its server runs only while it is being called.

**E-STOP stops everything.** `vibe estop` stops every run going — routines,
webhooks' runs, tasks from the chat app, `vibe run`, the crew and workflows —
and starts none until `vibe resume`. A routine turned on again is held too. A
turn in the chat window stops at its next step. "stop everything" typed in the
window, at the `vibe ❯` prompt or to the chat app's bot does the same, and
there **Resume**, `/resume` or "resume" ends it. While it holds, the window
says so in a band under its title, the chat app answers a task with how to
resume, a webhook is answered `503`, and `vibe jobs` says so first. Everyday
requests that never reach a model, such as "open downloads", still work.
`vibe estop status` says whether it holds.

**Quests are the next step toward one of your goals.** The steps of a goal
(`vibe goal milestone`) are its quests, so `vibe goal` and `vibe quest` show
the same steps. One is active, and a new conversation opens on it: a card in
the chat window with **▶ Play**, **✓ Done** and **Next**, a line at the
`vibe ❯` prompt, and the same buttons in the chat app after `/new`. **Play**
hands the quest's task to the assistant, and when the run ends asks whether the
quest is done; a quest with `--done-when PATH` says when that file is there.
**Done** ticks the step and makes the goal's next step active.

```bash
vibe goal add "Ship the photo site"
vibe quest add "Pick a generator" --task "Compare Hugo and Zola for a photo gallery"
vibe quest add "Write the index page" --done-when ~/site/index.html
vibe quest                      # the active quest, and the open ones
vibe quest play | done | next   # hand it over, finish it, or another
vibe quest suggest              # up to 3 next steps toward its goal, from one model call
vibe quest set ID --task "…" | --done-when PATH     # "-" clears either
vibe quest drop ID
```

`vibe quest suggest` is the only way quests are proposed: it asks the model
once, and marks what it adds ✦ suggested. Quests give no XP: `vibe xp` and
`/xp` show how many you have done and your daily quest streak, the days in a
row with one done. `/quest` does the same in the window, at the prompt and in
the chat app.

**It can hand work to a crew.**

```bash
vibe crew presets                       # researcher, coder, reviewer, writer
vibe crew add researcher --preset researcher --provider openrouter
vibe crew add coder --preset coder --provider claude_code --budget 0.50
vibe crew add ledger --role "keeps my budget spreadsheet in ~/money" \
    --instructions "Read ~/money/2026.csv before you answer." --mode plan
vibe crew                               # who is on it
vibe crew show coder                    # its settings and its last jobs
vibe crew set coder --model haiku
vibe crew rm ledger

vibe run --agent researcher "what is taking the space in ~/Videos?"
vibe routine add weekly "Sun 20:00" "what changed in ~/projects this week?" --agent researcher
```

A crew member has a name, a role, and optionally its own instructions,
provider, model, mode, tools and budget. Each one is kept in
`~/.config/synui/ai/crew/<name>.json`. Once there is a crew, the assistant can
hand a task to a member with its `dispatch` tool, in Agent and Plan mode. The
member works on its own backend with only the task it was given, and its
answer comes back to the assistant. Its tool calls show in the window as they
happen, under its name.

A member does no more than the conversation could. It works in its own mode or
the conversation's, whichever does less: a coder sent from a Plan turn reads
and plans. Anything that asks first in the window asks you, naming the member;
in a routine it is asked over the chat app like the routine's own. A member
cannot hand work on.

What a member spends counts toward the job that sent it, so the per-job limit
covers the whole crew. A member's `--budget` is a smaller limit on its own
share of each task. `vibe jobs` lists each dispatch as its own job
(`3f2a91c0.1`), and `vibe jobs show` on a run lists its crew. While a game is
running, a member on the local model is not started.

In the chat window, **☰ ▸ Crew** lists the crew and the presets, and `/crew`
does what the command does.

**It carries a task through a workflow.**

```bash
vibe flow presets                       # five ready-made workflows
vibe flow add review --preset draft-and-review
vibe flow add sorter "route(code: coder, research: researcher, else: writer)"
vibe flow add digest "researcher > writer > @publish" --budget 1.50
vibe flow                               # the workflows
vibe flow show review                   # its steps, drawn, and its last runs
vibe flow preview sorter "fix the bug in my script"   # the route; runs nothing
vibe flow run review "a note to the landlord about the boiler"
vibe flow set digest --steps "researcher > reviewer > writer"
vibe flow rm sorter

vibe run --flow review "a cover letter for the job in ~/jobs/ad.txt"
vibe routine add weekly "Sun 20:00" "what changed in ~/projects?" --flow digest
```

A workflow is a line of steps, each one a member of the crew or `assistant`.
Each step gets the task and the answer of the step before it; the last step's
answer is the result. A workflow is kept in
`~/.config/synui/ai/flows/<name>.json`.

| Steps | What happens |
|---|---|
| `researcher > writer` | the researcher's answer goes to the writer |
| `route(code: coder, research: researcher, else: writer)` | one lane, by the words in the work: `code`, `research`, or your own words — `"invoice, receipt": ledger`. `else` takes the rest |
| `each(researcher \| reviewer)` | both work on the same thing at once; their answers go on together, each under its name |
| `parts(coder \| coder)` | the work is split into numbered parts, a part to each. A numbered list from the step before is used as the parts; otherwise a planner writes them |
| `turns(alice \| bob)` | each run goes to the next one in turn |
| `loop(writer > reviewer, 3)` | draft and review, up to 3 passes (at most 5); it ends early when the reviewer answers `APPROVED` on a line of its own. `loop(writer, 2)` has the writer redo its own draft |
| `writer > @publish` | the result starts the `publish` workflow, as a run of its own |

Steps nest: `each(researcher > writer | reviewer) > writer`. A workflow has at
most 20 steps, and a chain of hand-offs at most 4 workflows. A hand-off happens
only when the run finished.

Each step works the way a crew member does when the assistant hands it work:
in its own mode or the run's, whichever does less, with anything that asks
first asking you and naming the member. Branches of `each` and `parts` run at
the same time when every member in them works on a cloud backend, and one at a
time otherwise. A branch that has not finished in 10 minutes (`--wait 1-120`)
is left out, and the result is marked partial.

A run is a job. Each step is a job under it (`3f2a91c0.1`), and `vibe jobs show`
on the run lists its steps. `--budget` is the limit for the whole run, every
step included; without one, the per-job limit applies. It is checked before
each step, and a run that reaches it stops and gives back what had finished.

In Agent and Plan mode the assistant can run a workflow with its `run_flow`
tool. In the chat app, `@name task` runs a workflow when no crew member has
that name. In the chat window, **☰ ▸ Workflows** lists them, and `/flow run
<name> <task>` runs one in the conversation.

**You can watch a workflow run, and draw one.** In the chat window, a workflow
run shows as a diagram of its steps. The step that is working glows, with the
work moving along the arrow into it. A finished step is ticked, and a failed
one is marked in red. A route shows the lane it took, with the others dimmed.
A loop shows which pass it is on, and the pass it was approved on. Branches
that run at once work side by side. A hand-off starts a new diagram for the
next workflow.

**☰ ▸ Workflows ▸ Edit workflows…** opens the editor. Open a workflow, or
start a new one blank or from a preset. Click a step or a box to choose it,
then use the buttons under the diagram:

| Chosen | What you can do |
|---|---|
| a step | change who does it, add a step after or before it, move it left or right, put it in a box, remove it |
| a box | move it left or right, put it in another box, add a branch or a lane, change a loop's passes, take its steps out of the box, remove it |
| a route's lane | change its words |
| nothing | add a step at the end, or hand the answer on to another workflow |

The boxes are **copy to each**, **split the job**, **take turns**, **sort by
its words** and **draft and review**: `each`, `parts`, `turns`, `route` and
`loop`. The line under the diagram is the same line `vibe flow add` takes; edit
it and press Enter to redraw. A change that `vibe flow` would refuse is refused
here, with the same reason. **Save** keeps the workflow, with its
description, budget and wait; **Run…** puts `/flow run <name>` in the input,
ready for a task. Each step shows the member's role and level, and a name
nobody on the crew has is marked in red. On a small window the description and
budget are hidden to leave room for the diagram; **Full size** brings them back.

**You rate the work, and the crew levels up.**

```bash
vibe rate                               # the last job to rate, and who worked on it
vibe rate up                            # nailed it
vibe rate down 3f2a91c0                 # missed
vibe xp                                 # every agent's level, and yours
vibe xp show researcher                 # its rated jobs
vibe station                            # who is working now, and on what
```

After a job that ran a tool or handed work to the crew, you can rate it:
**▲ Nailed it** or **▼ Missed**. The buttons are under the answer in the chat
window and under the reply in the chat app, and `vibe rate` and `/rate` do the
same. A job that only talked is not rated.

Nailed it gives 25 XP to every agent that worked on the job: the assistant or
member that ran it, and each crew member or workflow step that finished its
part. Each nailed-it in a row adds 5 more, up to 50 more. Missed gives no XP
and takes none away. Rating a job again changes the verdict. XP comes only
from ratings: what a job cost or how many tools it ran does not count.

| Level | 2 | 3 | 4 | 5 | 10 |
|---|---|---|---|---|---|
| XP | 50 | 150 | 300 | 500 | 2,250 |

A level unlocks nothing. Your own level is every agent's XP added up. `vibe
crew` shows each member's level. The ratings are kept in `jobs.db`.

`vibe station` lists who on the crew is working right now, on which tool, and
who is waiting for your answer; chibi draws the same around her. `vibe station
--json` prints it as JSON. In the chat window, **☰ ▸ Crew** has **Levels and
XP** and **Working now**.

**It learns from what you say about its work.**

```bash
vibe rate down --say "too long, three bullets at most"   # a rating, and what it should have done
vibe learn                              # everything it has learned, newest first
vibe learn add "always answer in metric"                 # a rule of your own
vibe learn show 12                      # one lesson, and how later work is told it
vibe learn undo 12                      # take back the last change to a lesson
vibe learn forget 12                    # remove one (forget --all: every one)
vibe learn off                          # learn nothing and use nothing; every lesson is kept
```

A lesson is kept when you:

- rate a job: **▲ Nailed it** keeps "do it this way", **▼ Missed** keeps "do
  it differently", with your own words when you give them;
- correct the last piece of work in your next line: "you forgot the footer",
  "too long, three bullets", "No, the other folder";
- answer after **▼ Missed**: the next line you send is kept with that rating;
- state a rule: a line that starts with "from now on", "always" or "never", or
  `vibe learn add`.

A line that teaches something is still answered, so a correction also gets the
work done again. A new task ("fix the broken login"), a question, a polite no
("No, thanks."), "that's wrong" on its own, and a line that says not to
remember it teach nothing.

Every turn after that is told your lessons: the newest two, every rule, then
the rest by age, and older ones that share words with what you asked. They are
told as a record of what you said, and never allow anything the confirmation
gate would not. Crew members, workflow steps, routines and tasks from the chat
app are told them too.

In the chat window a lesson shows as a card — green for keep doing, amber for
avoid, the accent colour for a rule — with **Undo**. A turn told different
lessons from the turn before shows **◈ Briefed with your feedback**, with
**Forget** beside each one. **☰ ▸ Learning ▸ What it has learned…** lists every
lesson with how often it has been used, **Forget**, and a box to add a rule;
**Learn from feedback** turns learning on and off. In the terminal, `/rate down
--say …` and `/learn` do the same. In the chat app a lesson comes back with an
**Undo** button, `/learned` lists them and `/forget ID` drops one. chibi shows
what was learned beside her. Lessons are kept in `jobs.db`.

**It uses the tools of MCP servers you add.**

```bash
vibe mcp add files -- npx -y @modelcontextprotocol/server-filesystem ~/Documents
vibe mcp add search --env API_KEY=… -- uvx some-mcp-server
vibe mcp add remote --url https://example.com/mcp --header "Authorization: Bearer …"
vibe mcp add older --url https://example.com/sse --sse   # the older SSE transport
vibe mcp add notes --url https://example.com/mcp --oauth # a server you sign in to
vibe mcp login notes                    # sign in, in the browser
vibe mcp logout notes                   # forget the sign-in
vibe mcp import ~/.config/Claude/claude_desktop_config.json
vibe mcp                                # the servers
vibe mcp tools files                    # connect, and list its tools
vibe mcp allow files read_file list_directory   # these run without asking
vibe mcp ask files --all                # every tool asks again
vibe mcp off search                     # keep it, offer none of its tools
vibe mcp log files                      # what the server printed
vibe mcp rm search
```

An MCP server either runs on this computer (a command) or at a URL
(Streamable HTTP, or the older SSE transport with `--sse`). The servers are kept in `~/.config/synui/ai/mcp.json`, in
the same `mcpServers` format Claude Desktop and Claude Code use, so
`vibe mcp import` takes their config files. MCP needs `python-mcp`
(`sudo pacman -S python-mcp`).

In Agent mode the assistant is offered every tool of every server that is on;
in Plan mode, only the tools the server marks read-only. Every MCP tool asks
you first, in the window or over the chat app, until you allow it with
`vibe mcp allow`. A server started here gets `HOME`, `PATH` and the `--env`
values you give it, and none of vibe's API keys. Put a server's key in
`--env` or `--header`; `vibe mcp` lists their names, never their values.

A server that signs in with OAuth is added with `--oauth`, and
`vibe mcp login NAME` opens the browser to sign in. vibe registers itself
with the server; for one that does not allow that, give the client you
registered with `--client-id ID`, and `--client-secret` if it has one (vibe
asks for the secret). The sign-in comes back to `http://127.0.0.1:8738/callback`,
or another port set as `"callback_port"` in the server's `"oauth"` settings.
The tokens are kept in a file only you can read, and renewed as they expire,
so routines and chat-app jobs keep using the server. When a server needs you
to sign in again, its tools are left out and `vibe mcp` says
`not signed in`; nothing opens a browser except `vibe mcp login`. A server
that answers 401 without `--oauth` is told the same way: sign in, or give a
key with `--header`.

On the local model, the tools of your servers share its context with the
conversation: they may take a quarter of it, and the answer says when some
were left out. Switch off the servers a task does not need, or use a cloud
backend.

**It loads skills when a task calls for one.**

```bash
vibe skill new release-notes "Write release notes from git log. Use when asked for a changelog."
vibe skill add ~/Downloads/pdf-skill    # copy in a skill folder
vibe skill                              # the skills, on or off
vibe skill show release-notes
vibe skill off release-notes
vibe skill rm release-notes
```

A skill is a folder with a `SKILL.md`: a `name` and a `description` in its
front matter, then instructions, and any scripts or reference files beside it.
It is the Agent Skills format, so a skill written for Claude Code or another
agent works here unchanged. Skills are read from `~/.config/synui/ai/skills/`
and `~/.agents/skills/`. In Agent and Plan mode the assistant sees each
skill's description, and when a task matches one it loads that skill's
instructions and follows them. A skill's scripts run through the `bash` tool,
which asks first; its sandbox can read and run the skill folders.

In the chat window, **☰ ▸ MCP servers** and **☰ ▸ Skills** list them, and
`/mcp` and `/skill` do what the commands do; `/mcp login NAME` shows the
sign-in address in the chat while the browser is open. A client secret is
typed in a terminal, not in the window. A crew member's `--tools` takes
`use_skill`, `mcp` (every server's tools) or `mcp:<server>`; a member with no
`--tools` gets them all.

**It takes tasks from your phone, and asks you there** — in Telegram, Discord
or Slack, one of them at a time.

```bash
vibe channel add telegram     # a Telegram bot's token; prints a pairing code
vibe channel add discord      # a Discord bot's token; prints a link and a pairing code
vibe channel add slack        # a Slack app's two tokens; prints a pairing code
vibe channel manifest slack   # the Slack app's manifest, to paste into Slack
vibe channel                  # the bot, who is paired, whether the listener is running
vibe channel pair             # a new code, to pair another account
vibe channel set --reports failures --wait 15
vibe channel test             # a message to every paired account
vibe channel unpair           # forget the paired accounts
vibe channel rm               # forget the bot and its tokens, and stop the listener
```

- **Telegram:** make a bot with @BotFather (`/newbot`) and give its token to
  `vibe channel add telegram`. Within 10 minutes, send `/pair <code>` to the
  bot from your phone, or open the link it prints.
- **Discord:** at discord.com/developers/applications, make a **New
  Application**, then **Bot ▸ Reset Token**, and give the token to `vibe
  channel add discord`. Open the link it prints to add the bot to a server you
  are in — Discord lets you message a bot only when you share a server with
  it. Then send the bot `/pair <code>` in a direct message. The commands are
  in Discord's command menu.
- **Slack:** at api.slack.com/apps, choose **Create New App ▸ From a
  manifest** and paste what `vibe channel manifest slack` prints. Install the
  app to the workspace and copy its **Bot User OAuth Token** (`xoxb-…`). Under
  **Basic Information ▸ App-Level Tokens**, generate a token with the
  `connections:write` scope (`xapp-…`). Give both to `vibe channel add slack`,
  then type `/vibe pair <code>` in Slack. In Slack every command is `/vibe`
  and a word: `/vibe status`, `/vibe stop`.

Discord and Slack need `python-websockets` (`sudo pacman -S
python-websockets`). Connecting an app replaces the one before, and forgets
its paired accounts.

`add` checks the token with the app, keeps it in the keyring (or in
`~/.config/synui/ai/<app>.key`, mode 0600, where there is no keyring), starts
`vibe-channel.service`, and prints a code that works for 10 minutes. The
account that sends the code becomes an owner. The bot answers its owners in a
private chat and nobody else, and ignores group chats and server channels.
Give each computer a bot of its own.

Send the bot a task in plain words; the answer comes back as a reply. A chart
or picture in the answer comes first, as a photo; a routine's report sends its
pictures after the report. A chart needs `librsvg` to become a photo, and is
sent as text without it. A photo sent to the bot is a task too: its caption
is the words, and an album is one task. In Slack, sending a picture needs the
`files:write` scope and receiving one needs `files:read`. Apps made from the
manifest before vibe 63 lack `files:write`, and before vibe 64 lack
`files:read`: add them under **OAuth & Permissions ▸ Scopes** and reinstall the
app. Until then, charts arrive as text, and a photo sent is answered as one
that could not be fetched. Each task
is a job of its own (`vibe jobs` lists it as `chat`), in Agent mode, under the
same spending limits. A task carries on from the last six in the chat; `/new`
starts afresh, and so do six hours without a message. `@researcher <task>`
gives a task to a member of the crew, or runs a workflow of that name. At most
three tasks run at once. A
message that reaches the computer more than 10 minutes after it was sent —
while the computer was off or asleep — is not run, and the bot says so.

When nobody is at the desk, anything that asks first in the window asks in the
chat: for a task from the phone, a routine, and `vibe run --unattended`. The
question names the tool and shows the command, or the file and the start of its
contents, with **Allow** and **Decline**; writing `yes` or `no` answers it too.
No answer within 10 minutes (`--wait`) is a no. With no chat app paired, or its
listener not running, the action is declined and logged. What a routine's allow
list names is never asked.

A routine's result is sent to the chat when it ends: every result (the
default), only the ones that did not finish or were not allowed something
(`--reports failures`), or none.

| In the chat | |
|---|---|
| `/status` | what is running, open questions, and today's spend |
| `/jobs`, `/job ID` | the last runs; one run in full |
| `/stop`, `/stop ID` | stop the tasks and routines that are running |
| `/estop`, `/resume` | E-STOP: stop every run and start none until `/resume` ("stop everything" works too) |
| `/quest`, `/quest play`, `/quest done`, `/quest next` | the active quest, with **▶ Play**, **✓ Done** and **Next**; `/quest add STEP`, `/quest suggest` |
| `/new` | start a fresh conversation |
| `/routines`, `/run NAME` | the routines; run one now |
| `/crew` | the crew |
| `/flows` | the workflows |
| `/rate up`, `/rate down` | nailed it or missed, for the last job that did work |
| `/usage`, `/usage spend`, `/usage tokens` | the usage calendar, a character a day |
| `/learned` | what your ratings and corrections taught it |
| `/forget ID` | forget one lesson, by its number from `/learned` |
| `/xp` | every agent's level |

In Slack these are `/vibe status`, `/vibe jobs` and so on.

The listener runs while you are logged in. The app's servers carry every
message, including the commands and file contents a question shows.

In the chat window, **☰ ▸ Chat app** shows the setup, connects a bot
(`/channel add telegram <token>`, `/channel add discord <token>` or `/channel
add slack <bot-token> <app-token>`), shows the Slack manifest and makes a
pairing code; `/channel` does what the command does.

**And synapd does not have to be on this machine.**

```bash
vibe host                 # where synapd queries go now
vibe host desktop.lan     # that box's synapd-bridge.socket, tcp/11435
vibe host desktop.lan 11500   # ... on a port other than the default
vibe host local           # back to /run/synapd/synapd.sock
```

A laptop with no GPU answers from its CPU in tens of seconds; a desktop whose
daemon already holds the model answers in one. The wire is the same binary
protocol either way — only the socket changes — so nothing about the
conversation, the tools or the confirmations differs. The window's header says
which machine is answering, because "synapd" alone read as *this* one on a box
that was asking another.

The choice is stored in `~/.config/synui/vibe.env` beside the backend, which is
what the **bar button** reads: a launch from the dock carries no environment of
its own, so a host exported in a shell reaches the terminal REPL and never the
window. `VIBE_SYNAPD_HOST=other.lan vibe` still wins for one run.

⚠ The far end needs `synapd-bridge.socket` running **and** this machine on its
`synapd-bridge.nft` allowlist. That guard **drops** rather than refuses, so a
box nobody added there hangs until the timeout instead of saying no — `vibe
host` pings the target as it writes it and says which of the two it got.

⛔ `secret-tool` **exits 0 when there is no keyring running** — it prints its
complaint to stderr and returns success. Every write is therefore verified by
reading it back, and only a value that comes back byte for byte counts as
stored. Believing the exit status would mean telling somebody their key was
saved and having no key at all.

⛔ **A local model will describe a tool instead of using it.** "I'll use the
`desktop_open` tool", "please confirm if you'd like me to proceed", and — the
one that reads as a lie — a `Tool result:` it wrote itself and then answered
from. None of them run anything, and all three end the turn looking like
success. Measured on "open downloads", with the folder already resolving
correctly: **2 runs in 8** reached the file manager.

That is why the ordinary desktop requests no longer go through a model at all
(above). For the ones that still do, vibe treats a turn that talks about a tool
as a turn that has not happened yet: it re-asks once, saying that only the block
runs and that the confirmation is not the model's to ask for. The rules are in
the prompt too, and a `<tool_call>` still counts when the model wraps it in a
JSON code fence or never closes the tag.

⚠ `/no_think` goes to a **Qwen and nothing else**. It is one model family's
control token; every other model reads it as the first two words of the
question.

## The companion — tasks, habits, goals, focus and markets

Folded in from **velle.ai**, whose personalities and productivity suite live
here rather than in a second assistant. There is one assistant on this desktop
and this is it.

```
vibe persona [list|<name>|show]     the voice — 7 of them, each with its own temperature
vibe todo [list|today|overdue]      tasks
vibe todo add <text> [--project P] [--prio 1-4] [--due YYYY-MM-DD] [--tags a,b]
vibe todo done|start|reopen|cancel|rm <id>
vibe habit [list] | add <name> | check|uncheck|rm <id>
vibe goal [list [done]] | add <title> | progress <id> <pct> | milestone <id> <t> | done <mid>
vibe quest [play|done|next] | add <step> [--task T] [--done-when PATH] | suggest   a goal's steps, one at a time
vibe pom [status] | start [task] [--min N] | stop | stats
vibe quant <ticker> …               price and indicators (the one that uses the network)
```

Every one of them is also a slash command in the chat window (`/todo add …`),
and the model has read tools for all of them plus gated write tools — the same
line as everywhere else in vibe: **does it write** asks first, reading does not.
`market_quote` asks too, for a different reason: it is the only tool that
**leaves the machine**.

**A persona is a voice, not a system prompt.** velle.ai's profiles replace the
whole prompt; here they are appended to it, so the tool rules, this machine's
facts and the rule about when *not* to reach for a tool all survive the
costume. The temperature comes with the voice, and the default persona changes
nothing at all.

**The focus timer is on the bar.** The running session is a row in the
companion database plus a deadline published to
`~/.config/synui/pomodoro.state`; the bar, the chat window and the CLI are three
readers of that one fact. It survives the chat window being closed — which a
timer owned by `vibe serve` could not — and the first reader to notice the
deadline pass closes the session and sends the notification, so it announces
exactly once. Stopping early does **not** count as a completed pomodoro, so the
day's total is what finished rather than what was started.

Data lives in `~/.local/share/vibe/companion.db` — velle.ai's schemas, column
for column, so an existing `companion.db` opens here.

**And they are on screen, not only in the typing.** The chat window opens as a
small box — a quick question and its answer — with a **Full size** button in the
header for the sessions that want the room. The ☰ menu names every one of the
companion's lists (tasks, habits, goals, the focus timer, markets), the persona
and the backend, so nothing depends on knowing that a leading slash means
anything; typing one lists what it can do. At full size a **companion panel**
opens down the right: the focus countdown, today's tasks with a checkbox that
ticks both ways, each habit's week and streak, and each goal's progress. It
draws `P` records from the engine — the rows themselves, not the lines the CLI
prints — so the window, the CLI and the bar cannot come to disagree about what
is written down.

## Features

- Agentic tool-call loop: reads files, writes files, edits files, runs bash commands, globs, greps
- Reports what this machine actually is — CPU, memory, GPUs, drives — read off the machine, never guessed
- Answers with a chart or a picture: drawn in the chat window, as text in the terminal, a photo in the chat app
- Looks at a picture you send: dropped on the chat window, `/attach PATH`, `vibe run --image`, or a photo to the chat app's bot
- E-STOP: `vibe estop`, "stop everything" or the window's menu stops every run and starts none until resumed
- Quests: a goal's steps, one active at a time — a new conversation opens on it with Play, Done and Next; `vibe quest suggest` proposes up to three; the count and a daily streak show on `vibe xp`
- System control: GPU stats, process management, systemd services, network info
- Qwen3/Qwen3.5 thinking mode (chain-of-thought reasoning, toggleable at runtime)
- Streaming output with Rich UI
- Session memory via `/save` → `.vibe/memory.md`
- Context usage tracking with visual bar
- Opens GUI apps and file managers directly

## Requirements

- Arch Linux (setup script uses pacman)
- NVIDIA GPU with CUDA support
- Python 3.12+
- [ollama](https://ollama.com) (recommended) or llama-cpp-python with CUDA

## Setup

### Ollama (recommended)

```bash
./setup.sh            # installs ollama, pulls qwen3:14b, creates venv
./vibe.sh
```

Other models you can pull:
```bash
ollama pull qwen3.5:9b         # smaller, faster
ollama pull qwen3:30b-a3b      # larger MoE, needs /offload for <16GB VRAM
ollama pull qwen2.5-coder:14b  # code-specialized
```

Switch models in `vibe/config.py`:
```python
OLLAMA_MODEL = "qwen3:14b"     # change to any pulled model
```

### llama-cpp (direct GGUF)

```bash
./setup.sh llama_cpp  # installs CUDA, builds llama-cpp-python, downloads GGUF
./vibe.sh
```

Set in `vibe/config.py`:
```python
BACKEND = "llama_cpp"
MODEL_PATH = ROOT_DIR / "models" / "Qwen3-8B-Q8_0.gguf"
```

### GPU offload

If a model doesn't fit entirely in VRAM, use `/offload` at runtime to split layers between GPU and CPU/RAM:

```
/offload 35    # 35 layers on GPU, rest on CPU/RAM
/offload 0     # CPU only (no VRAM used)
/offload -1    # all layers on GPU (default)
```

## Usage

```bash
# Launch
./vibe.sh

# Point at a project directory
./vibe.sh ~/my-project

# Verbose mode (shows tracebacks)
./vibe.sh --verbose
```

## Slash Commands

**Conversation**

| Command    | Description                                       |
|------------|---------------------------------------------------|
| `/reset`   | Clear conversation history                        |
| `/think`   | Enable chain-of-thought reasoning                 |
| `/nothink` | Disable chain-of-thought (faster)                 |
| `/tokens`  | Show context usage with a visual bar              |
| `/model`   | Show current backend and model info               |
| `/host`    | Which synapd answers — a hostname, or `local`      |
| `/spend`   | What paid backends cost today, and the limits     |
| `/routine` | Tasks carried out on a schedule — add, run, on, off, rm |
| `/jobs`    | The last runs, and what each one did              |
| `/crew`    | Members the assistant can hand work to — add, set, show, rm |
| `/flow`    | Workflows: a task carried through the crew — add, run, show, preview, rm |
| `/rate`    | `up` or `down`: nailed it or missed, for the last job that did work |
| `/xp`      | Every agent's level and XP, and yours                 |
| `/station` | Who on the crew is working now, and on what           |
| `/mcp`     | MCP servers whose tools it may use — add, import, login, tools, allow, rm |
| `/skill`   | Skills it loads for a kind of task — new, add, show, on, off, rm |
| `/channel` | The chat app — add telegram, discord or slack, pair, set, test |
| `/save`    | Summarize session to `.vibe/memory.md`            |
| `/memory`  | Print current `.vibe/memory.md`                   |
| `/exit`    | Quit                                              |
| `/help`    | Show all commands                                 |

**System Info**

| Command           | Description                                     |
|-------------------|-------------------------------------------------|
| `/sys`            | CPU, RAM, disk usage, uptime                    |
| `/gpu`            | GPU utilization, VRAM usage, temperature        |
| `/net`            | Network interfaces and listening ports          |
| `/ps [filter]`    | Top processes by CPU (optional name filter)     |
| `/files [path]`   | Open file manager (default: cwd)                |

**Process & Service Control**

| Command                        | Description                                    |
|--------------------------------|------------------------------------------------|
| `/kill <pid\|name>`            | Send SIGTERM to a PID or matching processes    |
| `/service <name> [action]`     | systemctl control (default: status). Actions: `start` `stop` `restart` `reload` `enable` `disable` |
| `/services [filter]`           | List running services                          |

**Runtime Config**

| Command                    | Description                              |
|----------------------------|------------------------------------------|
| `/offload <n>`             | GPU layers (-1=all, 0=CPU only, N=partial) |
| `/set temp <0.0-2.0>`      | Generation temperature                   |
| `/set tokens <n>`          | Max output tokens                        |
| `/set top_p <0.0-1.0>`     | Nucleus sampling probability             |
| `/set top_k <n>`           | Top-k sampling                           |
| `/set repeat_penalty <n>`  | Repetition penalty                       |

## Configuration

`vibe/config.py`:

```python
# Backend
BACKEND      = "ollama"      # "ollama" or "llama_cpp"

# Ollama
OLLAMA_HOST  = "http://localhost:11434"
OLLAMA_MODEL = "qwen3:14b"
OLLAMA_NUM_GPU = -1          # GPU layers (-1 = all, 0 = CPU only)

# llama-cpp
MODEL_PATH   = ROOT_DIR / "models" / "Qwen3-8B-Q8_0.gguf"
N_CTX        = 32768         # context window (tokens)
N_GPU_LAYERS = -1            # GPU layers (-1 = all, 0 = CPU only)

# Generation (both backends)
TEMPERATURE  = 0.6
MAX_TOKENS   = 16384
THINKING     = False         # /think to enable
```

## Project Structure

```
vibe-code/
├── main.py          # REPL entry point, slash command handling
├── vibe/
│   ├── config.py    # Backend selection, model paths, generation params
│   ├── intents.py   # Desktop requests answered directly — no model in the path
│   ├── modes.py     # Ask / Agent / Plan, and the routing between them
│   ├── desktop.py   # desktop_open / desktop_action / desktop_setting
│   ├── llm.py       # VibeModel — agentic loop, ollama + llama-cpp backends
│   ├── tools.py     # Tool schemas + implementations (read, write, edit, bash, glob, grep, ls)
│   ├── system.py    # What this machine is — CPU, memory, GPUs, drives, uptime
│   └── ui.py        # Rich console UI, prompt_toolkit session, streaming renderer
├── setup.sh         # llama-cpp setup script
├── vibe.sh          # Launch wrapper
└── requirements.txt
```
