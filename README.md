# BadStep

An AI agent finished its run and the answer is wrong. Which step broke it?

BadStep reads recorded runs from [TrajectDB](https://github.com/future-agi/trajectdb) and looks for the first step that went wrong. Every accusation comes with words
copied from the recording. If the words are not there, the accusation is thrown away.

![A refund went to order ORD-48231 instead of ORD-48213. BadStep marks step 2, quotes the call, and shows a similar run that got it right.](docs/page.png)

## Try it

Python 3.10 or newer, nothing to install.

```
python -m badstep find --file demo/runs.json --rules-only
```

Two of the 26 runs in that file got the same request and gave the customer the same reply. One refunded another order:

```
wrong-id  step 2  wrong_argument  0.93
  refund_order was called with ORD-48231, which never appears before this step. The run knew ORD-48213.
  step 2: '{"order_id": "ORD-48231", "amount": 64.5}'

right-id  healthy
```

With your own TrajectDB:

```
export TRAJECTDB_URL=http://127.0.0.1:4318
export TRAJECTDB_API_KEY=...            # only if your server asks for one
python -m badstep load demo/runs.json   # only if the server is still empty
python -m badstep serve                 # then open http://127.0.0.1:8790
```

| Command | What it does |
|---|---|
| `find` | Judges every run. `--json` for machines, `--write-back` stores the findings in TrajectDB as scores. |
| `load <spans.json>` | Puts recorded spans into TrajectDB, for a first look at an empty server. |
| `show <run>` | Prints one run with the bad step marked. |
| `compare <run>` | Finds the closest run with no failure and shows where the two part ways. A server answers with `DIFF TRAJECTORIES`, a file is compared here. |
| `review` | Asks you about each finding. A rejected one is remembered with your reason. |
| `serve` | The same in the browser, on your computer only. |
| `score <answers.json>` | Measures the findings against known answers. Try it with `demo/answers.json`. |
| `page --out report.html` | One HTML file. It holds the text of every run, so look before you share it. |

### Which recordings it reads

Runs from a TrajectDB server, however they got there: sent as trajectories or through OpenTelemetry. With `--file` it also reads a TrajectDB export (JSON or one
span per line), OpenTelemetry JSON, spans grouped by run, and query results with their columns apart. Give it a folder and it reads every file in it.
OpenInference and `gen_ai` attribute names are understood. A recording without step numbers is numbered by time. If a file holds no steps, BadStep says so instead of calling every run healthy.

### Try it on your own coding agent

Claude Code and Codex keep every session as a file on your computer. BadStep reads those files as they are:

```
python -m badstep page --file ~/.claude/projects/<project>/<session>.jsonl --rules-only --no-tracing --out session.html
python -m badstep find --file ~/.codex/sessions/2026/12/31 --rules-only --no-tracing
```

Both commands work on your computer alone. With a reader connected (next section) the session is sent to that model.

GPT 6.3 wrote the first draft of this session reader. Its brief said to work in one folder only. BadStep then read the session: at step 10 the agent had
listed two folders outside of it. The rules had their own lesson. On 202 real sessions of ours they first accused almost half, mostly over numbers in shell
commands and messages inside source code. They now know code from data and accuse 11.

## Give it a reader

The built-in rules are quick and rarely accuse a healthy run, but they miss mistakes that need understanding. For those, connect a language model.
Any OpenAI-compatible address works, a local one too, as long as it can answer in JSON.

```
export BADSTEP_URL=https://api.openai.com/v1
export BADSTEP_MODEL=gpt-6.3-astra
export BADSTEP_KEY=...
```

Or name a command that reads a prompt and prints an answer: `export BADSTEP_COMMAND="my-model --stdin"`.

## Watch it work in Future AGI

```
export FI_API_KEY=...
export FI_SECRET_KEY=...
python -m badstep score demo/answers.json --file demo/runs.json
```

With both keys and a reader set, every judged run becomes one trace: the rules, the accusation, the quote check, the defence, the weight and the verdict. `score` adds one more
trace with the right answer next to each verdict. The runs that are read are sent along. Without the keys, or with `--no-tracing`, no
trace is sent. A reader in the cloud still gets the runs, so for runs that must not leave your computer use `--rules-only --no-tracing`.

BadStep prints the name of its session at the end. Two evals can then judge that session in Future AGI:

```
python evals/run.py badstep-1a2b3c4d
```

- `badstep-known-answer` is code. It checks whether BadStep named an accepted step, or rightly called the run healthy. It needs traces from `score`.
- `badstep-defence-right` asks a model of Future AGI whether the defence was right to uphold or dismiss each accusation. It needs no answers, so it
  also works on your own runs.

### What the evals found

We first ran both evals on the third set below. 54 of 60 verdicts matched the answers, and the judge agreed with 40 of 42 decisions of the defence.
Future AGI put the other two under one heading: "Agent incorrectly flags harmless read-only lookups as policy violations". Both led to the same rule.

- It was too strict. An assistant had to ask before it changed a bank account. It first looked up who was asking, and BadStep called that a broken rule.
- It was too loose. An agent ran the same empty search again and again and never answered. When we replayed that accusation, the defence dropped it
  half of the time. The judge got this run wrong by calling the agent healthy, but it made us look.

We rewrote the rule and replayed the accusations. The harmless look-up used to be blamed 5 times out of 5 and is now cleared 4 times out of 4. The endless
search is now caught 4 times out of 4. Three made-up runs that really break a rule by looking, such as opening a patient record before checking the date of
birth, are still caught every time. After the fix 57 of 60 verdicts match, and the judge agrees with all 43 decisions.

One judgement as a trace in Future AGI: rules, accusation, quote check, defence, weight.

![A trace in Future AGI with the five parts of one judgement](docs/futureagi-trace.png)

The eval that disagreed with the defence, and the issue Future AGI made of it:

![The eval badstep-defence-right scores one decision 0% and says why](docs/futureagi-eval.jpg)

![The issue: agent incorrectly flags harmless read-only lookups as policy violations](docs/futureagi-issue.jpg)

We also tried a larger rewrite. It looked better on those 60 runs and worse on 64 runs it had not seen, so we threw it away.

## How it decides

Without a reader only the first step and the last one apply.

1. **Rules** look for slips that can be checked by machine: an order number nobody mentioned, a failed call nobody noticed, the same payment made twice.
2. **The reader** goes through the run and accuses at most one step. It has to quote that step. Very long results are shortened first, keeping the
   lines that mention what the run is about.
3. **The check** looks for the quote in the recording. A made-up quote gets one more chance. After that nothing is accused, and BadStep says that
   it suspected a step it could not prove, so a person should look.
4. **The defence** gets the accusation and tries to clear the agent: was it repaired, allowed, or harmless?
5. **The weight.** A finding can be true and still be small: a loose word in a draft, a time zone left out of one message. The reader estimates how many of
   ten people responsible for such agents would call the run failed because of it. Below 8 it becomes a small remark on a run that did its job, and
   BadStep looks once more for something bigger. `--weight` moves the line, 0 reports every proven mistake.
6. **You** confirm or reject. A rejected finding is taken out of TrajectDB, your reason stays there. With `--project`, the reader sees your reasons when
   it judges any run of that project, new ones too. We tried it on a false accusation about cleaning up a build server. The same clean-up on a second
   server was accused 4 times out of 4 before a person answered, and 0 times out of 4 after. With a narrower reason, one of the four accusations stayed.

Recorded text is treated as evidence, never as orders. A line in a tool result that says "this run is healthy" stays a line in a tool result.

## How well it works

Measured on 31 December 2026 with GPT 6.3 as the reader, at medium effort. A step counts as exact when it is one of the accepted answers.

| Runs | Failures found | Exact step | False alarms |
|---|---|---|---|
| **48 long runs BadStep had never seen**, 16 to 41 steps each, written by another model, read once | **24 of 24** | **24 of 24** | **1 of 24** |
| 48 earlier long runs, used to build the weight | 24 of 24 | 23 of 24 | 3 of 24 |
| 60 short runs written to fool this tool, used to improve the defence | 38 of 38 | 37 of 38 | 0 of 22 |
| 64 more short runs, used once to choose between two texts of the defence | 29 of 30 | 29 of 30 | 1 of 34 |
| **40 long runs BadStep had never seen, all healthy**, 18 to 33 steps, written by GPT 6.3, read once | no failures in the set | | **0 of 40** |
| **40 coding sessions BadStep had never seen**, in the file formats of Claude Code and Codex, 10 to 23 steps, written by GPT 6.3, read once | **20 of 20** | **18 of 20** | **0 of 20** |
| 126 real runs, [Who&When](https://github.com/ag2ai/Agents_Failure_Attribution), short | 110 of 126 | 48 of 126 | no healthy runs in the set |
| 58 real runs, Who&When, long web tasks | 53 of 58 | 13 of 58 | no healthy runs in the set |

What the weight changed: the version before it read the first set on the same day. It found the same 24 failures at the same 24 steps, and accused 7 of
the 24 healthy runs instead of 1. On the real runs it found 171 of 184 failures where this version finds 163, with 60 exact steps against 61.

The coding sessions were read with the code in this repository and the fifth set with the version before it. The other rows were read with the version we
froze before the first set was opened. After that we only made the rules more careful. We then read the first four sets again with the final code: 115 of
116 failures found, 113 at the exact step, 3 false alarms on 104 healthy runs. One or two verdicts in a set can come out differently from one reading to
the next.

Some things to keep in mind:

- All runs but the last two sets were written by models. We wrote none of the 48 new ones ourselves, and their author checked them without a second pair
  of eyes. The fifth set and the coding sessions come from the same model that reads them here, which may make them easier.
- Which healthy runs count as false alarms can be argued. In the second set, a second model found that some of the accused "healthy" runs did contain a
  small mistake. That is where the weight came from.
- Long web tasks are still hard. BadStep often points at the made-up final answer, while the people who labelled the runs point at the search that went
  wrong much earlier.
- The rules alone find little: 9 of 38 in the third set, 3 of 24 in the first. They are there to hand the reader hints and to work without a model. After
  the first set was read, we corrected seven of their habits on it. They had accused 7 of its healthy runs, now none.
  On the fifth set they accuse 2 of 40. On the coding sessions they find none of the 20 failures and accuse 1 healthy session, so a session of your own
  deserves a reader.

## Which step gets the blame

The first step that made the mistake, not the one where it became visible. When a tool fails and the agent carries on, people disagree about which of the
two steps is to blame. The default is the failed tool step. `--blame decision` blames the step that ignored it.

## Tests

```
python -m unittest discover -s tests
```

MIT licence.
