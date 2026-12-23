# Fork: carlos/skydive-grade

Additions on top of upstream `67d3757` (audited 21 Dec 2026). Code in `src/freefall/skydive/`,
`src/freefall/providers/claude_cli.py`, `src/freefall/decide/fast.py`; tests in `tests/test_skydive_*.py`;
benchmark in `scripts/bench_tasks.py`.

## Models (no API key, no local model)

| Slot | Spec | What runs |
|---|---|---|
| Planner on the Claude subscription | `provider = "claude-cli:sonnet"` | the official `claude` CLI, `-p` stream-json, no tools, no MCP, no settings, no API key in its environment; a spare process is kept warm for the next turn |
| Planner on the ChatGPT plan | `provider = "chatgpt:"` | upstream, the official Codex CLI |
| Safety check, fast slot | `decider = "fast:claude-cli:haiku@low||structured:claude-cli:sonnet@medium"` (recommended; `decide/fast.py` RECOMMENDED) | JSON answers from the CLI at low effort, cached per exact line and pixels; timeout or error goes to the fallback, an unusable answer makes the gate ask |

A spec may name its effort (`claude-cli:sonnet@medium`); otherwise `FREEFALL_CLAUDE_EFFORT`, else `low`. Keep `risk_threshold` at its default 0.6 and raise `risk_timeout_s` (e.g. 8) so the fallback can answer before the gate's offline check takes over. `claude_bin` (user config only) pins the CLI path.
Both CLIs are remote for the egress check: an MCP caller can pick them only if the user allows them.

## Speed switches (config, on by default in the app and server)

- `ax_first`: plan on the element table alone when it names the targets; a screenshot only when the table is
  missing, thin or truncated, the request is visual or deictic, the last turn had a problem, or every 4th turn.
  The safety decider still gets the frame for every risk question.
- `batch_predictable`: the planner is told to write every predictable line of a step in one reply.
- `learned_routines`: a finished request whose steps are all element actions is replayed next time with no
  model call. Every step goes through the gate, and the screen must change after each step, else the planner takes
  over. In memory per session; nothing is written to disk by the server.

## Reliability (from Opensky, MIT)

Pointer takeover stops the run (5 point threshold, measured from where Freefall left the pointer); the target of an
approved line is re-checked before it is sent; a line that changed nothing gets Opensky's "No visible change" hint;
the same line may run once more and is then refused, and the run hands back to the user.

## Running under the user's own account

- The Unix control socket accepts only the same uid (kernel peer credentials) and a per-session token
  (`~/.freefall/control-<port>.token`, 0600, new on each brain start). `freefall mcp` reads it.
- `freefall mcp` is stdio only (HTTP refused unless `FREEFALL_MCP_ALLOW_HTTP=1`).
- A task an MCP caller starts runs in Dry-run unless it names a mode; Drive needs the explicit mode and the app's
  consent, as upstream.
- `approval = "remote"`: every confirmation produces a one-time code delivered through the approval channel; only
  that code, returned through the same channel, approves. The built-in channel is a stub that delivers nowhere, so
  every confirmation is denied until the Hermes door plugs in a real channel (`session.approval_channel`).

## Hermes

```json
{"command": "<path to the app's brain python>", "args": ["-I", "-m", "freefall", "mcp"], "trust": "untrusted"}
```

## No prompts (`approval = "refuse"`, Carlos 21 Dec 2026)

Nothing asks. Ordinary actions run; whatever the gate would have confirmed (sending, deleting, paying, entering credentials,
quitting or closing) is refused quietly, with the reason in the task result, even if the app's confirmations switch is off.
The user interrupts by touching the mouse (takeover stop) or saying stop.

## Drive privacy, typing and UI tests (`carlos/drive-privacy-typing-uitest`, 22 Dec 2026)

- **Pictures.** In Drive the Mac app sends only the front window of the app in front, with its menus, sheets and
  system prompts; the rest of the display is black before the picture is encoded, and the frame keeps the display's size.
  Browsers are filtered per window. Freefall's own windows, the answer card included, are never in it. When the window
  is not known the picture is black; `open "App"` still works. Element tables and AX answers cover the same window
  only. Not visible in Drive: the desktop, the Dock, Spotlight, notifications, other apps' menu bar items.
  `freefall run --live` does the same from the terminal, by the window list alone.
- **Clicks and scrolls** outside the shown window post nothing (`hidden_window`) and the planner looks again.
- **A task that names an app** ("in TextEdit ...") starts by opening it; if it does not come up the task ends and
  the model has seen nothing.
- **The task's own apps.** A task works in the app it names, else the one in front when it started, and in apps it opens
  itself (for a web or mail address: the app the Mac app says took it); system prompts count as its own. Nothing is adopted
  on a guess: after a link or a Finder file opens another app, the planner writes `open "App"` when it needs that one.
  Names are compared whole. A picture of any other app reaches neither the model nor a file. If another app comes forward
  the task brings its own back once, within 3 s, then stops with a plain message. The user's own mouse or keys stop the
  task and nothing is pulled forward. A UI test starts when the page shows its own address (same host, "www." aside), and
  ends without a look when it does not within 15 s (it says so when a different address showed up): give it the address the site ends up on, not one that redirects to another host.
- **`freefall_observe` and `freefall_decide`** follow the same rule during a Drive task and after it: with another app in front there is
  a message and no picture. The next task replaces the rule; `freefall_observe` with `fresh=true` lifts it once no task runs.
- **Labels.** In Drive a press names its control: `press #11 "4"`. A bare number on a control with a name presses nothing, drops
  the rest of the reply and tells the planner the form; after two in a row the number alone will do for one press, except for
  controls that send, delete, order, sign in, publish, confirm and the like. When number and label disagree the one enabled control with exactly that label is pressed; with none
  or several, nothing is. "Send" is not "Send later". On a control without a name the label (from `press`, `click` or `focus`) is its
  name for every rule that refuses: one Send, paying, the refused list of a UI test, no typing into "Password". Every label given at that place counts (4 px
  either way) and any one of them is enough to refuse. An old one stops counting only when the planner writes a different label there and the app, address or title is another; a bare number, click or key keeps it. The safety gate reads a label only as the name of a control that has none.
- **Before a control is activated.** Every line that can (`press`, `click`, `double`, `drag` inside it, a held mouse, `focus #N`, Return, Space,
  a typed space or line break) is judged once, right before it is sent, on everything known: the label the planner wrote, every name of the control,
  the words written in it, and the control that has the focus now. Any of them that orders or pays stops it ("orders sheet", "my orders" and "open order 12" make no ordering job).
  Any name the app gives is one ("+", "2x", "iPhone"), except a code id ("btn-13", "SubmitBtn", "Button 3"). A control without a name needs a label that says what it does:
  `press #13 "Next"`, `click 362 326 "Menu icon"`, `focus #13 "Next"`. One that says only how it looks or where it is ("blue button", "shop page") is refused; outside ordering
  jobs the second one will do, unless the page speaks of paying. On a page that takes a payment (its title, address or a heading says so) or shows an order for review ("order summary", "total to pay" anywhere on it) a label that may be the last step ("Continue", "Submit", "OK") counts only when the task has it; "Close", "Menu" or "+" always do.
  These refusals explain and the run goes on; three turns in a row in which nothing ran end it, as always. Rows, cells, pictures and plain text need no label. After a Tab, in any
  job, Return and Space need to know what has the focus (`focus #N "what it says"` tells). A link called "Buy now, pay later" or "Subscribe and save" opens an article; a button of that name pays. A wrong label is believed.
- **What has the focus.** The Mac app reports a control by its own name only; for one without a name it adds what is around it (`around`), which is never its name: in Chrome that is the page's title. It reads the focus again 0.3 s after a line and reports it as `settled`; when it is what it was before the line, or after an `open`, 1.2 s after. Before, the one report after a Tab came too early to
  count and, as nothing changed, never again.
- **Passwords.** The Mac app decides, because only it knows where the focus is. Right before every piece of text, character
  key or paste it reads the focused element and secure input again (`TextTarget.swift`; after a click, Tab, Return or the
  like it first waits 0.25 s, and a "no" is asked again for about half a second). It posts nothing and answers `password_field` when a password field has the focus,
  when secure input is on (also when another app holds it: `password_field: other_app`), and when the focus cannot be told and
  the page or window has a password field, or cannot be checked (`: unchecked`; the planner then presses the field first, at most three times). A long text that
  meets a password field half-way stops there (`: partly`). The app announces this as `type.checked`. The task ends with "type the password
  yourself, then tell me to continue"; a UI test lists the field under check by hand and goes on. The brain only refuses `type #N` at a control named,
  or labelled by the planner, as a password. A field whose title, description, placeholder or linked label is a password, code or card word
  counts as one too (`: named`), in the Mac app and, from the reported focus, in the brain; both have the same word list. After "Forgot password?" or "Show password" typing goes ahead. With an older Mac app the brain keeps its own rule: no
  text after such a control until an ordinary, named field is reported with the focus. Text the task gives as a credential is refused in every field: a
  credential's name (password, passcode, PIN, OTP, CVV, verification or security code, kata sandi) with a value next to it, before or after ("password hunter2", "PIN is 4821", "use X as the password").
  A value has a digit or a symbol in it or stands in quotes; for a password also the word that ends its clause after "is", ":", "=" or "dengan", unless it says what state it is in, and anything in "use X as the password" and "type X into the password field". So "best password manager" and "the password is required" are typed; card numbers count with or without spaces. The check of the field is the main guard. Not covered: a password shown as plain
  text in a field without such a name, Edit > Paste from the menu, Background mode. The Mac app never gets the label. `run.json`
  (`written`, `label`) and `summary.md` show the line as written and whether its label was missing, matched, re-resolved or refused; nothing of that for password fields.
- **macOS prompts** ("X" would like to access ...) are answered, Allow or Don't Allow, only when the job drives the program that asks, the task names it
  in the same capitals, or the task asks for a macOS, Mac, system or permission prompt, dialog or pop-up to be answered. A negative that governs the program's name in its own clause leaves it ("do not use Zoom", "Teams
  instead of Zoom", "Zoom stays shut"); one about something else does not ("join the Zoom call, no video"). Who asks is read only from the
  sentences macOS writes with the quoted name as the subject; any other text, and every keychain prompt, is left alone. The Mac app checks right before a click, a press, Return,
  Escape, Space or any key a prompt would take (`SystemPrompt.swift`, capability `prompts.checked`) and answers `system_prompt: <its text>`. Return, Escape and Space
  go through while accessibility says the app in front has the keyboard. A prompt the planner has not seen yet is looked at first; then
  the brain (`skydive/prompts.py`) sends the line again with that text when the prompt is the task's, and the app lets it answer that prompt only. Another
  program's prompt stays: the task's app is brought back in front, the run goes on, a third try in a row (it blocks the work) ends it with "a macOS prompt from X is waiting for you",
  and the summary always names it. A prompt that is in front when a job starts is not its app: that is the one of the top ordinary window, which is brought to the front. A control partly under a prompt is clicked where it shows; one that is all covered is not pressed, and the planner and the summary say so (`prompt_covers`).
- **Which password fields are blacked out.** The scan covers every window of the app the picture shows, also when a macOS prompt is in front of it, and that prompt; until the first scan of an app under a prompt is back no picture goes out. A field is left out of the mask only when its window is certainly not in
  the picture (it matches, by place and title, a window behind that the capture filter does not hold, no shown one by title, and no shown window changed its title since the scan), or a macOS prompt the filter holds covers it whole. Unknown means masked.
- **A job that did nothing** of what it was told to type or press ends as `unverified`, whatever the planner wrote. An `answer` is what a reading job asks for.
- **Login pages with nothing focused** are shown with every password field blacked out, once a complete check of the page found
  them all and each says where it is. Otherwise the picture is held as before, and the job ends after about 5 s with a plain message.
- **Click targets are no apps**: "click on News", "scroll to Home".
- **Typing in web pages** uses real keys after the focus is confirmed, then reads the field back (0.8 s). Not
  confirmed is `type_unverified`: never typed again by itself.
- **One Send per message.** A click, press, Return or Space on a Send control, cmd+return, and Return in a chat app count as a Send
  (not Return in a search or address field). A second one needs text that was not typed before, in a field that is no
  search or address field (one changed word is enough), or, in a chat app, somebody not written to yet: the conversation
  opened (its row in the list) has a name that stands in the task and is nobody a message went to. After a search the name of the chat that
  really opened decides: it is read above the message field and compared with those already written to. A name and its number ("ana on 0811...") are one person, and so are two chats the task calls by the same word. Phone numbers are compared by their last six digits. A name that is only on a button is none. The same chat gets no second Send, nor does one whose name cannot be read.
  A row's whole name may hold a group word ("Budi Office"). Groups, "You" and names in the message do not count. Known limit:
  a person the task only mentions counts too, when the planner opens that chat. A run in which such a second message was refused ends as `unverified` and names who did not get it. When it is not clear who was chosen, the Send is
  refused. After a Send that may have failed only text typed after a newer picture counts.
- **Stop** ends the read-back, the caret step and a long text at once; an app that hangs delays it by about a second at most.
- **Ordering and paying controls** (Submit order, Book now, Pesan sekarang, Bestellen, ...) are stopped by the name of the button or
  link, also when the click lands on the text inside it. "Order history" and plain text are not.
- **Message bodies.** Text for a body that holds only a signature (a `--` line first, no quoted message) starts at the top,
  above it; replies, drafts with text and selections are left alone. Text stuck to other text is `type_joined`. After any
  unconfirmed text a Send is refused until the planner has seen a newer picture.
- **UI tests.** `freefall ui-test --text "Test https://..."`, or MCP `freefall_run_task` with `job: "ui-test"`; retest with
  `--retest feedback.json`. Findings carry the page, a screenshot path and a suggested fix.
- **A UI test stays in its app and on its site.** `open` of an app the task does not name is refused; a browser may be opened until the first page was seen. A run that wrote done but saw
  no page at all, or was on a site the task does not name, ends as `incomplete` (`unverified` to the caller).
- **How much a UI test saw** is a fact, not a guess at what the task meant. The report always says "opened 4 of 5 pages; not opened: Hours" (`coverage`, `pages_missed`, `summary.md`, the outcome text). Pages are all of the
  site that an opened page links to, counted up to 30 ("more than 30"). A planner that writes done with pages left is told once; then the run is `done` when every known page was opened, else `done_some_pages`: no failure, no plain `done`
  (`freefall ui-test` exits 0). Findings, and what a retest found fixed or still present, are counted from its notes, not from the planner's sentence. Black areas and macOS prompts are not part of the page and no faults. localhost and 127.0.0.1 are one site.
- **Two copies of one browser** (a second `--user-data-dir`). macOS opens an address in any of them, so Drive opens it itself in the process the task
  used, else the one in front; when neither is known it is not opened: new tab, address, Return, each key only while that process is in front and the address bar has the focus and shows that address, with or without `http://` and a last slash (`OpenInInstance.swift`). When that does not work the address is not opened (`open_failed`).
  An address is always loaded anew, also when it is shown already. From a task's start to its end the picture, the element table and the keys stay in the process the task used of each app: another copy in front shows black.
- **Refused controls in a UI test.** A payment, order or sign-in control the gate refuses is listed under "Check by hand"
  (`check_by_hand` in `feedback.json`) and the test goes on. Any later line that would reach it, by click, key,
  number or address, is refused before the gate, and so is Return or a typed line break in a field of that page (search fields and the
  address bar excepted); more than 3 such tries in a row or 8 in all stop the test. Outside a UI test a hard stop
  still ends the task.
- **Not tried in a UI test.** `pages[].not_tried` lists every link and button the pages showed and nobody pressed, read from the element
  tables. Paying, sign-in, sign-out and deleting ones are "not pressed: check by hand" and are in `check_by_hand` too; the rest is
  just listed. Freefall itself never requests a link; the planner is told to press every ordinary one of the same site.
- **Return in a UI test** is refused in form fields while the page shows an ordering or paying button, refused before or not. Links do
  not count, unless the test was already refused one on that page.
- **Results.** A number of two or more digits, a time or a date in the answer must have been in the text of the task's own apps at some
  time in the run. Compared by value: 12.50 and 12.5, 3:16 PM and 15:16, 24 Dec 2026 and 2026-12-24 (05/06 is read both ways). What the planner
  typed itself does not count while only a text field holds it; a list without an app name waits until its picture says whose it is.
  If a number is missing, the planner gets one more turn that names it, then the run ends as `unverified` ("the app never showed 8,712").
  Accepted as worded, and never learned: "12 files (counted)" when the task asks how many or for a total, "350 (worked out from 100 and 250)" when the
  app showed both (one number is not enough), and
  "(read in the picture)" when that turn had a picture; whether it counted or read right is not checked. When some of the task's own numbers were
  seen and others never were, the planner is asked once to look, without repeating anything. Not checked: one-digit results, the parts of a
  task without numbers, the counts in a UI test's answer, and other modes than Drive.
- **Learned routines** that ask for an answer replay their steps, then the planner answers from the screen as it is now. No answer
  is stored, and a repeated request is not shown its own earlier result. UI tests are never replayed. A run is learned only when
  it was clean: no refused or failed line, no delete, clear, undo, back or cancel after its first step, no `inspect` between steps,
  no unverified answer and no part of the task left out. A replay whose answer was not on screen drops its routine.
- **`read page`.** The Elements list and the picture hold what is on screen, so a question about a page of three screens
  meant scrolling (23 Dec 2026: 38 s, 20 steps for "the cheapest blue mug"). The planner writes `read page`; the next turn starts with
  the text of the front window's page or document in reading order, a table row or list item on one line, controls and headings marked.
  Only for that turn, never in the run log. At most 12,000 characters, 4,000 elements, 0.7 s, 6 times a run; a cut is
  said. Same app and window as the Elements list; in a browser only the page of the tab in front. No password field, no value of a field
  named after a credential, nothing the picture masks; addresses without user name and query, also those without a scheme. While a password field cannot be hidden
  nothing is read. Every page line starts with `| ` and is quoted, so a page cannot write a line of Freefall's own.
  A number read this way counts as shown. It ends the job without the completion check only when every clause of the task asks or
  looks something up, and the page in front was read to its end; "add the cheapest and tell me its price" is always checked. Off-screen text makes a page count as a payment page; it
  never names, allows or excuses a control, a password field, a macOS prompt or a second Send (`skydive/page_text.py` says why for each).
  An older app has no `page.read` capability: the planner is not told of it and scrolls as before.
  **A task that needs the whole page** (the cheapest, how many, all, is there ..., in English, Portuguese and Indonesian;
  `skydive/whole_page.py`) gets the text with its first turn, unasked, and again on the next page, at most three times. The first
  live run answered $11.90 in 2.7 s from the part on screen; $9.75 stood further down. An answer given while the page goes on unseen
  is held once, and the next turn has the text. A page that cannot be read or was cut has to be scrolled to its end; if not, the answer
  says that only a part was looked at. A lowest or highest price is held against the lines of the page. A window outside a browser that
  shows all it has is not read. Cost otherwise: none. Not read: what a page loads only on scrolling,
  text in pictures and canvases, other tabs.
- **Two instances of one app** (a second Chrome with its own `--user-data-dir`): `open "Google Chrome"` brings back the one the
  task works in, or fails. A web address still goes to whichever instance macOS picks.
- **Known limits.** Drive works on one display: a window on another one is not in the picture. Controls without a name are listed as "(no name)".
- **Run folders** Freefall made are removed after 7 days; nothing else is touched.
